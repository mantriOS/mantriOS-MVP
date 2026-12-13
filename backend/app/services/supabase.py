import os
from typing import Any, Dict, Optional
import asyncio
from pathlib import Path
import httpx
from dotenv import load_dotenv

backend_dir = Path(__file__).resolve().parent.parent.parent
env_file = backend_dir / ".env"
load_dotenv(dotenv_path=env_file)
load_dotenv()


SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY")


def _api_url(table: str) -> str:
    if not SUPABASE_URL:
        raise ValueError("SUPABASE_URL must be set in your .env file.")
    return f"{SUPABASE_URL}/rest/v1/{table}"


def _get_headers() -> Dict[str, str]:
    """Build Supabase PostgREST headers using the service role key."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise ValueError(
            "SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in your .env file."
        )
    return {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


async def insert_petition(subject: str, body: str, status: str = "pending") -> int:
    """
    Inserts a new row into the `petitions` table.
    Returns the auto-generated petition ID.
    """
    url = _api_url("petitions")
    payload = {"subject": subject, "body": body, "status": status}

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(url, json=payload, headers=_get_headers())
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

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(url, json=payload, headers=_get_headers())
        response.raise_for_status()
        data = response.json()
        if not data:
            raise RuntimeError("Supabase returned empty response when inserting analysis.")
        return data[0]["id"]


async def update_petition_status(petition_id: int, status: str) -> None:
    """Updates the status of a petition row."""
    url = f"{_api_url('petitions')}?id=eq.{petition_id}"
    payload = {"status": status}

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.patch(url, json=payload, headers=_get_headers())
        response.raise_for_status()


def _to_petition(row: Dict[str, Any], analyses: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    analysis = analyses.get(row["id"])
    return {
        "id": row["id"],
        "subject": row["subject"],
        "body": row["body"],
        "status": row["status"],
        "analysis": ({
            "summary": analysis["summary"],
            "department_code": analysis["department_code"],
            "priority": analysis["priority"],
            "confidence": float(analysis["confidence"]),
            "reason": analysis["reason"],
        } if analysis else None),
    }


async def _fetch_all(table: str, params: Optional[Dict[str, str]] = None) -> list[Dict[str, Any]]:
    headers = _get_headers()
    request_params = {"select": "*", "order": "id.desc", **(params or {})}
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(_api_url(table), params=request_params, headers=headers)
        response.raise_for_status()
        return response.json()


async def list_petitions(
    status: Optional[str] = None,
    priority: Optional[str] = None,
    department: Optional[str] = None,
    search: Optional[str] = None,
) -> list[Dict[str, Any]]:
    """Read only documented petition and analysis columns, then apply cross-table filters."""
    petitions, analysis_rows = await _fetch_all("petitions"), await _fetch_all("analysis")
    analyses = {row["petition_id"]: row for row in analysis_rows}
    rows = [_to_petition(row, analyses) for row in petitions]

    if status:
        rows = [row for row in rows if row["status"].lower() == status.lower()]
    if priority:
        rows = [
            row for row in rows
            if row["analysis"] and row["analysis"]["priority"].lower() == priority.lower()
        ]
    if department:
        rows = [
            row for row in rows
            if row["analysis"] and row["analysis"]["department_code"].lower() == department.lower()
        ]
    if search:
        term = search.lower()
        rows = [
            row for row in rows
            if term in " ".join([
                str(row["id"]), row["subject"], row["body"], row["status"],
                row["analysis"]["department_code"] if row["analysis"] else "",
                row["analysis"]["summary"] if row["analysis"] else "",
            ]).lower()
        ]
    return rows


async def get_petition(petition_id: int) -> Optional[Dict[str, Any]]:
    rows = await list_petitions()
    return next((row for row in rows if row["id"] == petition_id), None)



import logging

logger = logging.getLogger(__name__)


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

    headers = {
        **_get_headers(),
        "Prefer": "resolution=merge-duplicates,return=representation",
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            url,
            params={"on_conflict": "petition_id"},
            json=payload,
            headers=headers,
        )
        response.raise_for_status()

    logger.info("Stored embedding for petition %s", petition_id)


async def search_similar_petitions(
    embedding: list[float],
    top_k: int = 5,
) -> list[Dict[str, Any]]:
    """Retrieve the most similar historical petitions."""

    url = f"{SUPABASE_URL}/rest/v1/rpc/match_petition_embeddings"

    payload = {
        "p_query_embedding": embedding,
        "p_match_count": min(max(top_k, 1), 5),
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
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

    async with httpx.AsyncClient(timeout=30.0) as client:

        analysis_response, override_response = await asyncio.gather(
            client.get(
                _api_url("analysis"),
                params=analysis_params,
                headers=_get_headers(),
            ),
            client.get(
                _api_url("petition_overrides"),
                params=override_params,
                headers=_get_headers(),
            ),
        )

        analysis_response.raise_for_status()
        override_response.raise_for_status()

        analysis_rows = analysis_response.json()
        override_rows = override_response.json()

    # Faster Dictionary Lookup using petition id.
    analyses = {}

    for row in analysis_rows:
        petition_id = row["petition_id"]

        if petition_id not in analyses:
            analyses[petition_id] = row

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

        officer_override = None

        if override:
            officer_override = {
                "department_code": override.get(
                    "overridden_department_code"
                ),
                "priority": override.get("overridden_priority"),
                "reason": override.get("override_reason"),
                "officer_id": override.get("officer_id"),
            }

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

    async with httpx.AsyncClient(timeout=15.0) as client:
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
    headers = {
        **_get_headers(),
        "Prefer": "resolution=merge-duplicates,return=representation",
    }

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            _api_url("petition_overrides"),
            params={"on_conflict": "petition_id"},
            json=payload,
            headers=headers,
        )
        response.raise_for_status()
        rows = response.json()

    if not rows:
        raise RuntimeError("Supabase returned no row when saving officer override.")
    return rows[0]


async def delete_petition_override(petition_id: int) -> None:
    """Remove an override when the officer restores all AI suggestions."""

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.delete(
            _api_url("petition_overrides"),
            params={"petition_id": f"eq.{petition_id}"},
            headers=_get_headers(),
        )
        response.raise_for_status()



# ── Global Email Branding (Header & Footer) ───────────────────────────────────

async def get_email_branding() -> Dict[str, Any]:
    """Retrieves the global email branding configuration (header and footer)."""
    url = f"{_api_url('email_branding')}?id=eq.global_default"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url, headers=_get_headers())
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

    headers = {
        **_get_headers(),
        "Prefer": "resolution=merge-duplicates,return=representation",
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(_api_url("email_branding"), json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
        return data[0] if data else payload




# ── Shared Signatures Library ─────────────────────────────────────────────────

async def list_signatures() -> list[Dict[str, Any]]:
    """Lists all shared email signatures ordered by most recent."""
    try:
        return await _fetch_all("email_signatures", params={"order": "created_at.desc"})
    except Exception:
        return []


async def get_signature(sig_id: int) -> Optional[Dict[str, Any]]:
    url = f"{_api_url('email_signatures')}?id=eq.{sig_id}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url, headers=_get_headers())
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
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(_api_url("email_signatures"), json=payload, headers=_get_headers())
        response.raise_for_status()
        data = response.json()
        return data[0]


async def update_signature(sig_id: int, name: Optional[str] = None, image_url: Optional[str] = None, filename: Optional[str] = None) -> Dict[str, Any]:
    """Updates an existing shared signature image or name."""
    url = f"{_api_url('email_signatures')}?id=eq.{sig_id}"
    payload: Dict[str, Any] = {"updated_at": "now()"}
    if name is not None:
        payload["name"] = name
    if image_url is not None:
        payload["image_url"] = image_url
    if filename is not None:
        payload["filename"] = filename

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.patch(url, json=payload, headers=_get_headers())
        response.raise_for_status()
        data = response.json()
        return data[0] if data else payload


async def delete_signature(sig_id: int) -> bool:
    """Deletes a shared signature."""
    url = f"{_api_url('email_signatures')}?id=eq.{sig_id}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.delete(url, headers=_get_headers())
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

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            url,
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

    async with httpx.AsyncClient(timeout=15.0) as client:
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

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(url, params=params, headers=_get_headers())
        response.raise_for_status()
        return response.json()
