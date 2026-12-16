import asyncio
from collections import Counter
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, Optional

import httpx
from dotenv import load_dotenv

backend_dir = Path(__file__).resolve().parent.parent.parent
env_file = backend_dir / ".env"
load_dotenv(dotenv_path=env_file)
load_dotenv()

logger = logging.getLogger(__name__)

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY")

_RPC_MISSING = object()
_RPC_RETRY_INTERVAL_SECONDS = 60.0
_rpc_unavailable_until: Dict[str, float] = {}
_SAFE_FILTER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_http_client: Optional[httpx.AsyncClient] = None
_http_client_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_http_client() -> httpx.AsyncClient:
    """Return a shared, loop-aware keep-alive HTTP client to eliminate per-query TLS handshakes."""
    global _http_client, _http_client_loop
    loop = asyncio.get_running_loop()
    if (
        _http_client is None
        or _http_client.is_closed
        or _http_client_loop is not loop
    ):
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=20,
                keepalive_expiry=60.0,
            ),
        )
        _http_client_loop = loop
    return _http_client


async def close_http_client() -> None:
    """Close the shared Supabase HTTP client during application shutdown."""
    global _http_client, _http_client_loop
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
    _http_client = None
    _http_client_loop = None


def _api_url(table: str) -> str:
    if not SUPABASE_URL:
        raise ValueError("SUPABASE_URL must be set in your .env file.")
    return f"{SUPABASE_URL}/rest/v1/{table}"


def _rpc_url(fn_name: str) -> str:
    if not SUPABASE_URL:
        raise ValueError("SUPABASE_URL must be set in your .env file.")
    return f"{SUPABASE_URL}/rest/v1/rpc/{fn_name}"


def _get_headers(prefer: str = "return=representation") -> Dict[str, str]:
    """Build Supabase PostgREST headers using the service role key."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise ValueError(
            "SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in your .env file."
        )
    return {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


async def _call_rpc(fn_name: str, payload: Optional[Dict[str, Any]] = None) -> Any:
    """Call a PostgREST RPC function; returns _RPC_MISSING if not deployed yet."""
    unavailable_until = _rpc_unavailable_until.get(fn_name, 0.0)
    if time.monotonic() < unavailable_until:
        return _RPC_MISSING

    client = _get_http_client()
    response = await client.post(
        _rpc_url(fn_name),
        json=payload or {},
        headers=_get_headers(prefer="return=representation"),
    )
    if response.status_code == 404:
        _rpc_unavailable_until[fn_name] = time.monotonic() + _RPC_RETRY_INTERVAL_SECONDS
        logger.debug("Supabase RPC %s unavailable (404); using fallback query.", fn_name)
        return _RPC_MISSING

    response.raise_for_status()
    _rpc_unavailable_until.pop(fn_name, None)
    return response.json()


async def insert_petition(subject: str, body: str, status: str = "pending") -> int:
    """
    Inserts a new row into the `petitions` table.
    Returns the auto-generated petition ID.
    """
    url = _api_url("petitions")
    payload = {"subject": subject, "body": body, "status": status}

    client = _get_http_client()
    response = await client.post(
        url,
        params={"select": "id"},
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()
    if not data:
        raise RuntimeError("Supabase returned empty response when inserting petition.")
    return data[0]["id"]


async def insert_analysis(
    petition_id: int,
    summary: str,
    department_code: str,
    priority: str,
    confidence: float,
    reason: str,
) -> int:
    """
    Inserts a new row into the `analysis` table linked to a petition.
    Returns the auto-generated analysis ID.
    """
    url = _api_url("analysis")
    payload = {
        "petition_id": petition_id,
        "summary": summary,
        "department_code": department_code,
        "priority": priority,
        "confidence": confidence,
        "reason": reason,
    }

    client = _get_http_client()
    response = await client.post(
        url,
        params={"select": "id"},
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()
    if not data:
        raise RuntimeError("Supabase returned empty response when inserting analysis.")
    return data[0]["id"]


async def update_petition_status(petition_id: int, status: str) -> None:
    """Updates the status of a petition row."""
    url = _api_url("petitions")
    payload = {"status": status}

    client = _get_http_client()
    response = await client.patch(
        url,
        params={"id": f"eq.{petition_id}"},
        json=payload,
        headers=_get_headers(prefer="return=minimal"),
    )
    response.raise_for_status()


def _latest_analyses_by_petition(analysis_rows: list[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Map petition_id -> latest analysis row (input assumed ordered by id.desc)."""
    analyses: Dict[int, Dict[str, Any]] = {}
    for row in analysis_rows:
        pid = row["petition_id"]
        if pid not in analyses:
            analyses[pid] = row
    return analyses


def _format_analysis(analysis: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not analysis:
        return None
    return {
        "summary": analysis["summary"],
        "department_code": analysis["department_code"],
        "priority": analysis["priority"],
        "confidence": float(analysis["confidence"]),
        "reason": analysis["reason"],
    }


def _to_petition(row: Dict[str, Any], analyses: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "subject": row["subject"],
        "body": row["body"],
        "status": row["status"],
        "analysis": _format_analysis(analyses.get(row["id"])),
    }


def _format_override(override: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not override:
        return None
    return {
        "department_code": override.get("overridden_department_code"),
        "priority": override.get("overridden_priority"),
        "reason": override.get("override_reason"),
        "officer_id": override.get("officer_id"),
    }


def _parse_total_from_content_range(content_range: Optional[str], fallback: int) -> int:
    if not content_range or "/" not in content_range:
        return fallback
    total_part = content_range.rsplit("/", 1)[-1].strip()
    return int(total_part) if total_part.isdigit() else fallback


async def _fetch_all(table: str, params: Optional[Dict[str, str]] = None) -> list[Dict[str, Any]]:
    headers = _get_headers()
    request_params = {"select": "*", "order": "id.desc", **(params or {})}
    client = _get_http_client()
    response = await client.get(_api_url(table), params=request_params, headers=headers)
    response.raise_for_status()
    return response.json()


def _filter_petition_rows(
    rows: list[Dict[str, Any]],
    status: Optional[str] = None,
    priority: Optional[str] = None,
    department: Optional[str] = None,
    search: Optional[str] = None,
) -> list[Dict[str, Any]]:
    if status:
        status_lower = status.lower()
        rows = [row for row in rows if row["status"].lower() == status_lower]
    if priority:
        priority_lower = priority.lower()
        rows = [
            row
            for row in rows
            if row["analysis"] and row["analysis"]["priority"].lower() == priority_lower
        ]
    if department:
        dept_lower = department.lower()
        rows = [
            row
            for row in rows
            if row["analysis"] and row["analysis"]["department_code"].lower() == dept_lower
        ]
    if search:
        term = search.lower()
        rows = [
            row
            for row in rows
            if term
            in " ".join(
                [
                    str(row["id"]),
                    row["subject"],
                    row["body"],
                    row["status"],
                    row["analysis"]["department_code"] if row["analysis"] else "",
                    row["analysis"]["summary"] if row["analysis"] else "",
                ]
            ).lower()
        ]
    return rows


async def list_petitions_page(
    page: int = 1,
    page_size: int = 20,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    department: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a single page of petitions + total count, pushed down to Postgres."""
    rpc_result = await _call_rpc(
        "list_petitions_page",
        {
            "p_page": page,
            "p_page_size": page_size,
            "p_status": status,
            "p_priority": priority,
            "p_department": department,
            "p_search": search,
        },
    )
    if rpc_result is not _RPC_MISSING and isinstance(rpc_result, dict):
        return {
            "items": rpc_result.get("items") or [],
            "total": int(rpc_result.get("total") or 0),
        }

    client = _get_http_client()
    headers = _get_headers()

    # Fast fallback when no cross-table analysis/search filters are present:
    # paginate & count directly in PostgREST, then fetch analysis only for page IDs.
    if not priority and not department and not search:
        offset = (page - 1) * page_size
        petition_params: Dict[str, str] = {
            "select": "id,subject,body,status",
            "order": "id.desc",
            "limit": str(page_size),
            "offset": str(offset),
        }
        if status and _SAFE_FILTER_TOKEN_RE.match(status):
            petition_params["status"] = f"ilike.{status}"

        resp = await client.get(
            _api_url("petitions"),
            params=petition_params,
            headers=_get_headers(prefer="count=exact"),
        )
        resp.raise_for_status()
        petitions = resp.json()
        total = _parse_total_from_content_range(resp.headers.get("content-range"), len(petitions))

        if status and "status" not in petition_params:
            # Non-token status couldn't be pushed safely via ilike; fall back to full filter.
            return await _list_petitions_page_python_fallback(
                page=page,
                page_size=page_size,
                status=status,
                priority=priority,
                department=department,
                search=search,
            )

        if not petitions:
            return {"items": [], "total": total}

        id_filter = f"in.({','.join(str(row['id']) for row in petitions)})"
        analysis_resp = await client.get(
            _api_url("analysis"),
            params={
                "select": "id,petition_id,summary,department_code,priority,confidence,reason",
                "petition_id": id_filter,
                "order": "id.desc",
            },
            headers=headers,
        )
        analysis_resp.raise_for_status()
        analyses = _latest_analyses_by_petition(analysis_resp.json())
        items = [_to_petition(row, analyses) for row in petitions]
        return {"items": items, "total": total}

    return await _list_petitions_page_python_fallback(
        page=page,
        page_size=page_size,
        status=status,
        priority=priority,
        department=department,
        search=search,
    )


async def _list_petitions_page_python_fallback(
    page: int,
    page_size: int,
    status: Optional[str],
    priority: Optional[str],
    department: Optional[str],
    search: Optional[str],
) -> Dict[str, Any]:
    rows = await list_petitions(
        status=status,
        priority=priority,
        department=department,
        search=search,
    )
    total = len(rows)
    start = (page - 1) * page_size
    return {"items": rows[start : start + page_size], "total": total}


async def list_petitions(
    status: Optional[str] = None,
    priority: Optional[str] = None,
    department: Optional[str] = None,
    search: Optional[str] = None,
) -> list[Dict[str, Any]]:
    """Fetch petitions and analyses concurrently with explicit columns and apply filters."""
    petition_params: Dict[str, str] = {"select": "id,subject,body,status"}
    if status and _SAFE_FILTER_TOKEN_RE.match(status):
        petition_params["status"] = f"ilike.{status}"

    petitions, analysis_rows = await asyncio.gather(
        _fetch_all("petitions", params=petition_params),
        _fetch_all(
            "analysis",
            params={"select": "id,petition_id,summary,department_code,priority,confidence,reason"},
        ),
    )
    analyses = _latest_analyses_by_petition(analysis_rows)
    rows = [_to_petition(row, analyses) for row in petitions]
    return _filter_petition_rows(
        rows,
        status=status,
        priority=priority,
        department=department,
        search=search,
    )


async def get_petition(petition_id: int) -> Optional[Dict[str, Any]]:
    """Fetch a single petition and its latest analysis via O(1) indexed lookups."""
    client = _get_http_client()
    headers = _get_headers()

    petition_resp, analysis_resp = await asyncio.gather(
        client.get(
            _api_url("petitions"),
            params={
                "select": "id,subject,body,status",
                "id": f"eq.{petition_id}",
                "limit": "1",
            },
            headers=headers,
        ),
        client.get(
            _api_url("analysis"),
            params={
                "select": "id,petition_id,summary,department_code,priority,confidence,reason",
                "petition_id": f"eq.{petition_id}",
                "order": "id.desc",
                "limit": "1",
            },
            headers=headers,
        ),
    )
    petition_resp.raise_for_status()
    analysis_resp.raise_for_status()

    petition_rows = petition_resp.json()
    if not petition_rows:
        return None

    analysis_rows = analysis_resp.json()
    analyses = _latest_analyses_by_petition(analysis_rows)
    return _to_petition(petition_rows[0], analyses)


async def get_petition_detail(petition_id: int) -> Optional[Dict[str, Any]]:
    """Fetch a single petition, its latest analysis, and any officer override in 1 parallel RTT."""
    client = _get_http_client()
    headers = _get_headers()

    petition_resp, analysis_resp, override_resp = await asyncio.gather(
        client.get(
            _api_url("petitions"),
            params={
                "select": "id,subject,body,status",
                "id": f"eq.{petition_id}",
                "limit": "1",
            },
            headers=headers,
        ),
        client.get(
            _api_url("analysis"),
            params={
                "select": "id,petition_id,summary,department_code,priority,confidence,reason",
                "petition_id": f"eq.{petition_id}",
                "order": "id.desc",
                "limit": "1",
            },
            headers=headers,
        ),
        client.get(
            _api_url("petition_overrides"),
            params={
                "select": (
                    "petition_id,officer_id,overridden_department_code,"
                    "overridden_priority,override_reason"
                ),
                "petition_id": f"eq.{petition_id}",
                "limit": "1",
            },
            headers=headers,
        ),
    )
    petition_resp.raise_for_status()
    analysis_resp.raise_for_status()
    override_resp.raise_for_status()

    petition_rows = petition_resp.json()
    if not petition_rows:
        return None

    analyses = _latest_analyses_by_petition(analysis_resp.json())
    override_rows = override_resp.json()
    petition = _to_petition(petition_rows[0], analyses)
    petition["officer_override"] = _format_override(override_rows[0] if override_rows else None)
    return petition


async def get_petition_analysis_targets(petition_id: int) -> Optional[Dict[str, Any]]:
    """Lightweight O(1) lookup of petition existence and AI department/priority for overrides."""
    client = _get_http_client()
    headers = _get_headers()

    petition_resp, analysis_resp = await asyncio.gather(
        client.get(
            _api_url("petitions"),
            params={"select": "id", "id": f"eq.{petition_id}", "limit": "1"},
            headers=headers,
        ),
        client.get(
            _api_url("analysis"),
            params={
                "select": "department_code,priority",
                "petition_id": f"eq.{petition_id}",
                "order": "id.desc",
                "limit": "1",
            },
            headers=headers,
        ),
    )
    petition_resp.raise_for_status()
    analysis_resp.raise_for_status()

    if not petition_resp.json():
        return None

    analysis_rows = analysis_resp.json()
    return {
        "id": petition_id,
        "analysis": analysis_rows[0] if analysis_rows else None,
    }


def _count_values(values: list[Optional[str]]) -> list[Dict[str, Any]]:
    counts = Counter(v for v in values if v)
    return [{"value": value, "count": count} for value, count in counts.most_common()]


async def get_dashboard_stats() -> Dict[str, Any]:
    """Fetch dashboard aggregates, recent 6, and urgent 4 via DB RPC (or minimal projection fallback)."""
    rpc_result = await _call_rpc("get_dashboard_stats")
    if rpc_result is not _RPC_MISSING and isinstance(rpc_result, dict):
        return rpc_result

    # Minimal-column parallel fallback when RPC isn't deployed yet:
    # avoids transferring full `body`, `subject`, `summary`, `reason` for every row.
    client = _get_http_client()
    headers = _get_headers()

    petition_meta, analysis_meta = await asyncio.gather(
        _fetch_all("petitions", params={"select": "id,status"}),
        _fetch_all("analysis", params={"select": "id,petition_id,department_code,priority"}),
    )

    latest_meta = _latest_analyses_by_petition(analysis_meta)
    status_counts = Counter(row["status"].lower() for row in petition_meta)

    recent_ids = [row["id"] for row in petition_meta[:6]]
    urgent_ids: list[int] = []
    for row in petition_meta:
        analysis = latest_meta.get(row["id"])
        if (
            analysis
            and analysis["priority"].upper() == "HIGH"
            and row["status"].lower() not in {"resolved", "rejected"}
        ):
            urgent_ids.append(row["id"])
            if len(urgent_ids) == 4:
                break

    detail_ids = list(dict.fromkeys(recent_ids + urgent_ids))
    detail_by_id: Dict[int, Dict[str, Any]] = {}
    if detail_ids:
        id_filter = f"in.({','.join(map(str, detail_ids))})"
        p_resp, a_resp = await asyncio.gather(
            client.get(
                _api_url("petitions"),
                params={
                    "select": "id,subject,body,status",
                    "id": id_filter,
                    "order": "id.desc",
                },
                headers=headers,
            ),
            client.get(
                _api_url("analysis"),
                params={
                    "select": "id,petition_id,summary,department_code,priority,confidence,reason",
                    "petition_id": id_filter,
                    "order": "id.desc",
                },
                headers=headers,
            ),
        )
        p_resp.raise_for_status()
        a_resp.raise_for_status()
        full_analyses = _latest_analyses_by_petition(a_resp.json())
        for row in p_resp.json():
            detail_by_id[row["id"]] = _to_petition(row, full_analyses)

    return {
        "total": len(petition_meta),
        "pending": status_counts["pending"],
        "analysed": sum(1 for row in petition_meta if row["id"] in latest_meta),
        "high_priority": sum(
            1
            for row in petition_meta
            if row["id"] in latest_meta and latest_meta[row["id"]]["priority"].upper() == "HIGH"
        ),
        "forwarded": status_counts["forwarded"],
        "recent": [detail_by_id[pid] for pid in recent_ids if pid in detail_by_id],
        "urgent": [detail_by_id[pid] for pid in urgent_ids if pid in detail_by_id],
        "by_department": _count_values(
            [
                latest_meta[row["id"]]["department_code"] if row["id"] in latest_meta else None
                for row in petition_meta
            ]
        ),
    }


async def get_analytics_stats() -> Dict[str, Any]:
    """Fetch analytics aggregates via DB RPC (or minimal-column parallel fallback)."""
    rpc_result = await _call_rpc("get_analytics_stats")
    if rpc_result is not _RPC_MISSING and isinstance(rpc_result, dict):
        return rpc_result

    petition_meta, analysis_meta = await asyncio.gather(
        _fetch_all("petitions", params={"select": "id,status"}),
        _fetch_all("analysis", params={"select": "id,petition_id,department_code,priority"}),
    )
    latest_meta = _latest_analyses_by_petition(analysis_meta)

    statuses = [row["status"] for row in petition_meta]
    resolved = sum(s.lower() == "resolved" for s in statuses)
    rejected = sum(s.lower() == "rejected" for s in statuses)
    total = len(petition_meta)

    return {
        "total": total,
        "resolved": resolved,
        "rejected": rejected,
        "open": total - resolved - rejected,
        "resolution_rate": round((resolved / total) * 100) if total else 0,
        "by_department": _count_values(
            [
                latest_meta[row["id"]]["department_code"] if row["id"] in latest_meta else None
                for row in petition_meta
            ]
        ),
        "by_priority": _count_values(
            [
                latest_meta[row["id"]]["priority"] if row["id"] in latest_meta else None
                for row in petition_meta
            ]
        ),
        "by_status": _count_values(statuses),
    }


async def upsert_petition_embedding(
    petition_id: int,
    canonical_text: str,
    embedding: list[float],
) -> None:
    """Insert or update a petition's canonical text and embedding."""

    url = _api_url("petition_embeddings")

    payload = {
        "petition_id": petition_id,
        "canonical_text": canonical_text,
        "embedding": embedding,
    }

    client = _get_http_client()
    response = await client.post(
        url,
        params={"on_conflict": "petition_id"},
        json=payload,
        headers=_get_headers(prefer="resolution=merge-duplicates,return=minimal"),
    )
    response.raise_for_status()

    logger.info("Stored embedding for petition %s", petition_id)


async def search_similar_petitions(
    embedding: list[float],
    top_k: int = 5,
) -> list[Dict[str, Any]]:
    """Retrieve the most similar historical petitions."""

    url = _rpc_url("match_petition_embeddings")

    payload = {
        "p_query_embedding": embedding,
        "p_match_count": min(max(top_k, 1), 5),
    }

    client = _get_http_client()
    response = await client.post(
        url,
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()
    return response.json()


async def get_historical_decisions(
    petition_ids: list[int],
) -> Dict[int, Dict[str, Any]]:
    """
    Fetch AI analysis and officer overrides for retrieved petitions.

    AI predictions and officer overrides are kept separate.
    Missing override records do not imply officer approval.
    """

    if not petition_ids:
        return {}

    # Remove duplicate IDs and ensure integer values.
    petition_ids = list(dict.fromkeys(int(pid) for pid in petition_ids))

    id_filter = f"in.({','.join(map(str, petition_ids))})"

    analysis_params = {
        "select": (
            "id,petition_id,summary,department_code,"
            "priority,confidence,reason"
        ),
        "petition_id": id_filter,
        "order": "id.desc",
    }

    override_params = {
        "select": (
            "petition_id,officer_id,overridden_department_code,"
            "overridden_priority,override_reason"
        ),
        "petition_id": id_filter,
    }

    client = _get_http_client()
    headers = _get_headers()
    analysis_response, override_response = await asyncio.gather(
        client.get(
            _api_url("analysis"),
            params=analysis_params,
            headers=headers,
        ),
        client.get(
            _api_url("petition_overrides"),
            params=override_params,
            headers=headers,
        ),
    )

    analysis_response.raise_for_status()
    override_response.raise_for_status()

    analysis_rows = analysis_response.json()
    override_rows = override_response.json()

    # Faster Dictionary Lookup using petition id.
    analyses = _latest_analyses_by_petition(analysis_rows)

    # Dictionary Comprehension
    overrides = {
        row["petition_id"]: row
        for row in override_rows
    }

    historical_decisions = {}

    for petition_id in petition_ids:

        analysis = analyses.get(petition_id)
        override = overrides.get(petition_id)

        ai_analysis = None

        if analysis:
            ai_analysis = {
                "summary": analysis.get("summary"),
                "department_code": analysis.get("department_code"),
                "priority": analysis.get("priority"),
                "confidence": analysis.get("confidence"),
                "reason": analysis.get("reason"),
            }

        officer_override = _format_override(override)

        # Use officer overrides where provided.
        # Otherwise retain the AI prediction.
        final_department = (
            officer_override["department_code"]
            if officer_override
            and officer_override["department_code"] is not None
            else ai_analysis["department_code"]
            if ai_analysis
            else None
        )

        final_priority = (
            officer_override["priority"]
            if officer_override
            and officer_override["priority"] is not None
            else ai_analysis["priority"]
            if ai_analysis
            else None
        )

        historical_decisions[petition_id] = {
            "petition_id": petition_id,
            "ai_analysis": ai_analysis,
            "officer_override": officer_override,
            "final_decision": {
                "department_code": final_department,
                "priority": final_priority,
            },
            "decision_source": (
                "officer_override"
                if officer_override
                else "ai_analysis_only"
                if ai_analysis
                else "no_decision_available"
            ),
        }

    logger.info(
        "Fetched historical decisions for %d petitions.",
        len(historical_decisions),
    )

    return historical_decisions


async def get_petition_override(petition_id: int) -> Dict[str, Any] | None:
    """Fetch the current officer override for a petition, if one exists."""

    client = _get_http_client()
    response = await client.get(
        _api_url("petition_overrides"),
        params={
            "select": (
                "petition_id,officer_id,overridden_department_code,"
                "overridden_priority,override_reason"
            ),
            "petition_id": f"eq.{petition_id}",
            "limit": "1",
        },
        headers=_get_headers(),
    )
    response.raise_for_status()
    rows = response.json()

    return rows[0] if rows else None


async def save_petition_override(
    petition_id: int,
    department_code: str | None,
    priority: str | None,
    reason: str | None,
) -> Dict[str, Any]:
    """Upsert changed officer decisions; officer identity is unavailable in this MVP."""

    payload = {
        "petition_id": petition_id,
        "officer_id": None,
        "overridden_department_code": department_code,
        "overridden_priority": priority,
        "override_reason": reason,
    }

    client = _get_http_client()
    response = await client.post(
        _api_url("petition_overrides"),
        params={"on_conflict": "petition_id"},
        json=payload,
        headers=_get_headers(prefer="resolution=merge-duplicates,return=representation"),
    )
    response.raise_for_status()
    rows = response.json()

    if not rows:
        raise RuntimeError("Supabase returned no row when saving officer override.")
    return rows[0]


async def delete_petition_override(petition_id: int) -> None:
    """Remove an override when the officer restores all AI suggestions."""

    client = _get_http_client()
    response = await client.delete(
        _api_url("petition_overrides"),
        params={"petition_id": f"eq.{petition_id}"},
        headers=_get_headers(prefer="return=minimal"),
    )
    response.raise_for_status()


# ── Global Email Branding (Header & Footer) ───────────────────────────────────

async def get_email_branding() -> Dict[str, Any]:
    """Retrieves the global email branding configuration (header and footer)."""
    url = _api_url("email_branding")
    try:
        client = _get_http_client()
        response = await client.get(
            url,
            params={
                "select": "id,header_url,header_filename,footer_url,footer_filename,updated_at,updated_by",
                "id": "eq.global_default",
                "limit": "1",
            },
            headers=_get_headers(),
        )
        if response.status_code == 200:
            data = response.json()
            if data:
                return data[0]
    except Exception:
        pass
    return {
        "id": "global_default",
        "header_url": None,
        "header_filename": None,
        "footer_url": None,
        "footer_filename": None,
    }


async def update_email_branding(
    header_url: Optional[str] = None,
    header_filename: Optional[str] = None,
    footer_url: Optional[str] = None,
    footer_filename: Optional[str] = None,
    updated_by: str = "admin",
) -> Dict[str, Any]:
    """Updates global email branding header or footer."""
    payload: Dict[str, Any] = {
        "id": "global_default",
        "updated_at": "now()",
        "updated_by": updated_by,
    }
    if header_url is not None:
        payload["header_url"] = header_url
    if header_filename is not None:
        payload["header_filename"] = header_filename
    if footer_url is not None:
        payload["footer_url"] = footer_url
    if footer_filename is not None:
        payload["footer_filename"] = footer_filename

    client = _get_http_client()
    response = await client.post(
        _api_url("email_branding"),
        json=payload,
        headers=_get_headers(prefer="resolution=merge-duplicates,return=representation"),
    )
    response.raise_for_status()
    data = response.json()
    return data[0] if data else payload


# ── Shared Signatures Library ─────────────────────────────────────────────────

async def list_signatures() -> list[Dict[str, Any]]:
    """Lists all shared email signatures ordered by most recent."""
    try:
        return await _fetch_all(
            "email_signatures",
            params={
                "select": "id,name,image_url,filename,created_at,updated_at,created_by",
                "order": "created_at.desc",
            },
        )
    except Exception:
        return []


async def get_signature(sig_id: int) -> Optional[Dict[str, Any]]:
    url = _api_url("email_signatures")
    try:
        client = _get_http_client()
        response = await client.get(
            url,
            params={
                "select": "id,name,image_url,filename,created_at,updated_at,created_by",
                "id": f"eq.{sig_id}",
                "limit": "1",
            },
            headers=_get_headers(),
        )
        if response.status_code == 200:
            data = response.json()
            return data[0] if data else None
    except Exception:
        pass
    return None


async def create_signature(name: str, image_url: str, filename: str, created_by: str = "officer") -> Dict[str, Any]:
    """Creates a new shared signature."""
    payload = {
        "name": name,
        "image_url": image_url,
        "filename": filename,
        "created_by": created_by,
    }
    client = _get_http_client()
    response = await client.post(
        _api_url("email_signatures"),
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()
    return data[0]


async def update_signature(sig_id: int, name: Optional[str] = None, image_url: Optional[str] = None, filename: Optional[str] = None) -> Dict[str, Any]:
    """Updates an existing shared signature image or name."""
    url = _api_url("email_signatures")
    payload: Dict[str, Any] = {"updated_at": "now()"}
    if name is not None:
        payload["name"] = name
    if image_url is not None:
        payload["image_url"] = image_url
    if filename is not None:
        payload["filename"] = filename

    client = _get_http_client()
    response = await client.patch(
        url,
        params={"id": f"eq.{sig_id}"},
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()
    return data[0] if data else payload


async def delete_signature(sig_id: int) -> bool:
    """Deletes a shared signature."""
    url = _api_url("email_signatures")
    client = _get_http_client()
    response = await client.delete(
        url,
        params={"id": f"eq.{sig_id}"},
        headers=_get_headers(prefer="return=minimal"),
    )
    return response.status_code in (200, 204)


async def insert_petition_document(
    petition_id: int,
    filename: str,
    document_type: str,
    document_summary: str,
    relevant_information: str,
    readability: str,
    s3_key: str | None = None,
    mime_type: str | None = None,
    file_size_bytes: int | None = None,
) -> int:
    """Insert attachment metadata linked to a petition."""

    url = _api_url("petition_documents")

    payload = {
        "petition_id": petition_id,
        "filename": filename,
        "document_type": document_type,
        "document_summary": document_summary,
        "relevant_information": relevant_information,
        "readability": readability,
        "s3_key": s3_key,
        "mime_type": mime_type,
        "file_size_bytes": file_size_bytes,
    }

    client = _get_http_client()
    response = await client.post(
        url,
        params={"select": "id"},
        json=payload,
        headers=_get_headers(),
    )
    response.raise_for_status()

    data = response.json()

    if not data:
        raise RuntimeError(
            "Supabase returned empty response when inserting document."
        )

    return data[0]["id"]


async def insert_petition_documents(rows: list[Dict[str, Any]]) -> list[int]:
    """Batch-insert attachment metadata rows in a single round-trip."""
    if not rows:
        return []

    client = _get_http_client()
    response = await client.post(
        _api_url("petition_documents"),
        params={"select": "id"},
        json=rows,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()
    return [row["id"] for row in data]


async def get_petition_document(
    petition_id: int,
    document_id: int,
) -> Dict[str, Any] | None:
    """Retrieve a document only if it belongs to the requested petition."""

    url = _api_url("petition_documents")

    params = {
        "select": "id,petition_id,filename,s3_key,mime_type,file_size_bytes",
        "id": f"eq.{document_id}",
        "petition_id": f"eq.{petition_id}",
        "limit": "1",
    }

    client = _get_http_client()
    response = await client.get(
        url,
        params=params,
        headers=_get_headers(),
    )
    response.raise_for_status()
    data = response.json()

    return data[0] if data else None


async def list_petition_documents(petition_id: int) -> list[Dict[str, Any]]:
    """List attachment metadata for one petition, newest document ID last."""

    url = _api_url("petition_documents")
    params = {
        "select": "id,petition_id,filename,mime_type,file_size_bytes,document_type,document_summary,readability",
        "petition_id": f"eq.{petition_id}",
        "order": "id.asc",
    }

    client = _get_http_client()
    response = await client.get(url, params=params, headers=_get_headers())
    response.raise_for_status()
    return response.json()
