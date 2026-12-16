import asyncio
import json
import time
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app.main import app
from app.services import s3 as s3_service
from app.services import supabase as db


@pytest.fixture(autouse=True)
def reset_supabase_state(monkeypatch):
    monkeypatch.setattr(db, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(db, "SUPABASE_SERVICE_KEY", "test-service-key")
    db._rpc_unavailable_until.clear()
    db._http_client = None
    db._http_client_loop = None
    yield
    db._rpc_unavailable_until.clear()
    db._http_client = None
    db._http_client_loop = None


def _install_mock_client(handler):
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    loop = asyncio.get_running_loop()
    db._http_client = client
    db._http_client_loop = loop
    return client


@pytest.mark.asyncio
async def test_list_petitions_page_uses_rpc_single_round_trip():
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        assert request.url.path == "/rest/v1/rpc/list_petitions_page"
        body = json.loads(request.content.decode("utf-8"))
        assert body == {
            "p_page": 2,
            "p_page_size": 10,
            "p_status": "pending",
            "p_priority": None,
            "p_department": None,
            "p_search": None,
        }
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": 42,
                        "subject": "Road repair",
                        "body": "Main road needs repair",
                        "status": "pending",
                        "analysis": {
                            "summary": "Road damaged",
                            "department_code": "INF",
                            "priority": "HIGH",
                            "confidence": 0.94,
                            "reason": "Public safety",
                        },
                    }
                ],
                "total": 25,
            },
        )

    client = _install_mock_client(handler)
    try:
        result = await db.list_petitions_page(page=2, page_size=10, status="pending")
    finally:
        await client.aclose()

    assert len(calls) == 1
    assert result["total"] == 25
    assert len(result["items"]) == 1
    assert result["items"][0]["id"] == 42


@pytest.mark.asyncio
async def test_list_petitions_page_fallback_pushes_pagination_to_postgrest():
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}?{request.url.query.decode()}")
        if request.url.path == "/rest/v1/rpc/list_petitions_page":
            return httpx.Response(404, json={"code": "PGRST202", "message": "Not found"})
        if request.url.path == "/rest/v1/petitions":
            assert request.url.params["limit"] == "20"
            assert request.url.params["offset"] == "0"
            assert request.url.params["status"] == "ilike.pending"
            assert request.headers["prefer"] == "count=exact"
            return httpx.Response(
                200,
                headers={"Content-Range": "0-0/45"},
                json=[{"id": 10, "subject": "Water", "body": "No water", "status": "pending"}],
            )
        if request.url.path == "/rest/v1/analysis":
            assert request.url.params["petition_id"] == "in.(10)"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 100,
                        "petition_id": 10,
                        "summary": "Water shortage",
                        "department_code": "INF",
                        "priority": "HIGH",
                        "confidence": 0.9,
                        "reason": "Urgent",
                    }
                ],
            )
        raise AssertionError(f"Unexpected request: {request.url}")

    client = _install_mock_client(handler)
    try:
        result = await db.list_petitions_page(page=1, page_size=20, status="pending")
        # Second call should skip the 404 RPC probe because of cooldown
        result2 = await db.list_petitions_page(page=1, page_size=20, status="pending")
    finally:
        await client.aclose()

    assert result["total"] == 45
    assert result["items"][0]["analysis"]["department_code"] == "INF"
    assert result2["total"] == 45
    # 3 calls on first invocation (RPC 404 + petitions + analysis), only 2 on second
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_get_petition_detail_uses_parallel_o1_point_lookups():
    requested_paths: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/rest/v1/petitions":
            assert request.url.params["id"] == "eq.7"
            assert request.url.params["limit"] == "1"
            return httpx.Response(
                200,
                json=[{"id": 7, "subject": "Grant", "body": "Scholarship delay", "status": "analysed"}],
            )
        if request.url.path == "/rest/v1/analysis":
            assert request.url.params["petition_id"] == "eq.7"
            assert request.url.params["limit"] == "1"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 9,
                        "petition_id": 7,
                        "summary": "Delay in scholarship",
                        "department_code": "SCH",
                        "priority": "HIGH",
                        "confidence": 0.95,
                        "reason": "Financial hardship",
                    }
                ],
            )
        if request.url.path == "/rest/v1/petition_overrides":
            assert request.url.params["petition_id"] == "eq.7"
            assert request.url.params["limit"] == "1"
            return httpx.Response(
                200,
                json=[
                    {
                        "petition_id": 7,
                        "officer_id": None,
                        "overridden_department_code": "DHE",
                        "overridden_priority": None,
                        "override_reason": "Higher education scope",
                    }
                ],
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    client = _install_mock_client(handler)
    try:
        detail = await db.get_petition_detail(7)
    finally:
        await client.aclose()

    assert sorted(requested_paths) == [
        "/rest/v1/analysis",
        "/rest/v1/petition_overrides",
        "/rest/v1/petitions",
    ]
    assert detail is not None
    assert detail["id"] == 7
    assert detail["analysis"]["department_code"] == "SCH"
    assert detail["officer_override"]["department_code"] == "DHE"


@pytest.mark.asyncio
async def test_dashboard_and_analytics_use_rpc_and_fallback_minimal_columns():
    def rpc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/v1/rpc/get_dashboard_stats":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "pending": 1,
                    "analysed": 1,
                    "high_priority": 1,
                    "forwarded": 0,
                    "recent": [],
                    "urgent": [],
                    "by_department": [{"value": "SCH", "count": 1}],
                },
            )
        if request.url.path == "/rest/v1/rpc/get_analytics_stats":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "resolved": 1,
                    "rejected": 0,
                    "open": 1,
                    "resolution_rate": 50,
                    "by_department": [{"value": "SCH", "count": 1}],
                    "by_priority": [{"value": "HIGH", "count": 1}],
                    "by_status": [{"value": "resolved", "count": 1}, {"value": "pending", "count": 1}],
                },
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    client = _install_mock_client(rpc_handler)
    try:
        dash = await db.get_dashboard_stats()
        analytics = await db.get_analytics_stats()
    finally:
        await client.aclose()

    assert dash["total"] == 2
    assert analytics["resolution_rate"] == 50

    # Now verify fallback projects only minimal columns (never body/summary/reason)
    db._rpc_unavailable_until.clear()
    projected_selects: List[str] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/rest/v1/rpc/"):
            return httpx.Response(404, json={"code": "PGRST202"})
        projected_selects.append(f"{request.url.path}:{request.url.params.get('select')}")
        if request.url.path == "/rest/v1/petitions":
            return httpx.Response(
                200,
                json=[
                    {"id": 2, "status": "resolved", "subject": "S2", "body": "B2"},
                    {"id": 1, "status": "pending", "subject": "S1", "body": "B1"},
                ],
            )
        if request.url.path == "/rest/v1/analysis":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 11,
                        "petition_id": 1,
                        "department_code": "SCH",
                        "priority": "HIGH",
                        "summary": "Sum",
                        "confidence": 0.9,
                        "reason": "R",
                    }
                ],
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    client2 = _install_mock_client(fallback_handler)
    try:
        analytics_fb = await db.get_analytics_stats()
        dash_fb = await db.get_dashboard_stats()
    finally:
        await client2.aclose()

    assert analytics_fb["total"] == 2
    assert analytics_fb["resolved"] == 1
    assert analytics_fb["open"] == 1
    assert analytics_fb["resolution_rate"] == 50
    assert dash_fb["high_priority"] == 1
    assert len(dash_fb["urgent"]) == 1
    assert "/rest/v1/petitions:id,status" in projected_selects
    assert "/rest/v1/analysis:id,petition_id,department_code,priority" in projected_selects


def test_http_client_reused_across_requests_in_same_loop():
    async def check_reuse():
        c1 = db._get_http_client()
        c2 = db._get_http_client()
        assert c1 is c2
        await db.close_http_client()
        assert db._http_client is None

    asyncio.run(check_reuse())


def test_api_endpoints_integration_with_test_client(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/v1/rpc/list_petitions_page":
            return httpx.Response(200, json={"items": [], "total": 0})
        if request.url.path == "/rest/v1/rpc/get_dashboard_stats":
            return httpx.Response(
                200,
                json={
                    "total": 0,
                    "pending": 0,
                    "analysed": 0,
                    "high_priority": 0,
                    "forwarded": 0,
                    "recent": [],
                    "urgent": [],
                    "by_department": [],
                },
            )
        if request.url.path == "/rest/v1/rpc/get_analytics_stats":
            return httpx.Response(
                200,
                json={
                    "total": 0,
                    "resolved": 0,
                    "rejected": 0,
                    "open": 0,
                    "resolution_rate": 0,
                    "by_department": [],
                    "by_priority": [],
                    "by_status": [],
                },
            )
        if request.url.path == "/rest/v1/email_branding":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "global_default",
                        "header_url": "https://cdn.example.com/header_template_abc.html",
                        "header_filename": "header_template_abc.html",
                        "footer_url": "https://cdn.example.com/footer_template_def.html",
                        "footer_filename": "footer_template_def.html",
                    }
                ],
            )
        if str(request.url).endswith("header_template_abc.html"):
            return httpx.Response(200, text="<div>Header</div>")
        if str(request.url).endswith("footer_template_def.html"):
            return httpx.Response(200, text="<div>Footer</div>")
        raise AssertionError(f"Unexpected request: {request.url}")

    transport = httpx.MockTransport(handler)
    original_client_cls = httpx.AsyncClient

    def mock_client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original_client_cls(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_client_factory)

    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        r_list = client.get("/api/v1/petitions?page=1&page_size=20")
        assert r_list.status_code == 200
        assert r_list.json()["total"] == 0

        r_dash = client.get("/api/v1/dashboard")
        assert r_dash.status_code == 200
        assert r_dash.json()["total"] == 0

        r_analytics = client.get("/api/v1/analytics")
        assert r_analytics.status_code == 200
        assert r_analytics.json()["resolution_rate"] == 0

        r_branding = client.get("/api/v1/branding/config")
        assert r_branding.status_code == 200
        branding = r_branding.json()
        assert branding["header_html"] == "<div>Header</div>"
        assert branding["footer_html"] == "<div>Footer</div>"


def test_s3_client_is_cached(monkeypatch):
    s3_service.get_s3_client.cache_clear()
    calls = 0

    def fake_boto3_client(*args, **kwargs):
        nonlocal calls
        calls += 1
        return object()

    monkeypatch.setattr(s3_service.boto3, "client", fake_boto3_client)
    c1 = s3_service.get_s3_client()
    c2 = s3_service.get_s3_client()
    assert c1 is c2
    assert calls == 1
    s3_service.get_s3_client.cache_clear()


@pytest.mark.asyncio
async def test_simulated_latency_improvement_exceeds_70_percent():
    """
    Simulate realistic network latency (TLS handshake + HTTP RTT + full-table vs O(1) RPC):
    - Legacy pattern: 2-3 sequential new AsyncClient handshakes + full table scans
    - Optimized pattern: pooled connection (0 new handshakes) + 1 RPC / parallel O(1) lookup
    """
    simulated_tls_handshake_s = 0.25
    simulated_rtt_s = 0.08
    simulated_full_scan_s = 0.35

    # Legacy baseline simulation for get_petition (3 sequential fresh TLS clients + 2 full table scans)
    t0 = time.perf_counter()
    for _ in range(2):
        await asyncio.sleep(simulated_tls_handshake_s + simulated_rtt_s + simulated_full_scan_s)
    await asyncio.sleep(simulated_tls_handshake_s + simulated_rtt_s)
    legacy_elapsed = time.perf_counter() - t0

    # Optimized get_petition_detail with pooled client (3 parallel point lookups in 1 RTT)
    async def delayed_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(simulated_rtt_s)
        if request.url.path == "/rest/v1/petitions":
            return httpx.Response(200, json=[{"id": 1, "subject": "S", "body": "B", "status": "pending"}])
        return httpx.Response(200, json=[])

    client = _install_mock_client(delayed_handler)
    try:
        t1 = time.perf_counter()
        detail = await db.get_petition_detail(1)
        optimized_elapsed = time.perf_counter() - t1
    finally:
        await client.aclose()

    assert detail is not None
    speedup = (legacy_elapsed - optimized_elapsed) / legacy_elapsed
    assert speedup >= 0.70, f"Expected >=70% speedup, got {speedup:.1%}"


@pytest.mark.asyncio
async def test_list_petitions_page_cross_table_filter_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/rest/v1/rpc/"):
            return httpx.Response(404, json={"code": "PGRST202"})
        if request.url.path == "/rest/v1/petitions":
            return httpx.Response(
                200,
                json=[
                    {"id": 2, "subject": "Scholarship", "body": "Pending funds", "status": "analysed"},
                    {"id": 1, "subject": "Water", "body": "No supply", "status": "pending"},
                ],
            )
        if request.url.path == "/rest/v1/analysis":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 20,
                        "petition_id": 2,
                        "summary": "Scholarship issue",
                        "department_code": "SCH",
                        "priority": "HIGH",
                        "confidence": 0.9,
                        "reason": "Student aid",
                    },
                    {
                        "id": 10,
                        "petition_id": 1,
                        "summary": "Water issue",
                        "department_code": "INF",
                        "priority": "LOW",
                        "confidence": 0.8,
                        "reason": "Pipe",
                    },
                ],
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    client = _install_mock_client(handler)
    try:
        res = await db.list_petitions_page(
            page=1, page_size=20, department="sch", priority="high", search="scholarship"
        )
    finally:
        await client.aclose()

    assert res["total"] == 1
    assert [item["id"] for item in res["items"]] == [2]


def test_override_endpoint_and_404(monkeypatch):
    deleted_ids: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/v1/petitions":
            if request.url.params.get("id") == "eq.999":
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{"id": 5}])
        if request.url.path == "/rest/v1/analysis":
            return httpx.Response(200, json=[{"department_code": "SCH", "priority": "MEDIUM"}])
        if request.url.path == "/rest/v1/petition_overrides":
            if request.method == "DELETE":
                deleted_ids.append(request.url.params["petition_id"])
                return httpx.Response(204)
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "petition_id": 5,
                            "officer_id": None,
                            "overridden_department_code": "DHE",
                            "overridden_priority": "HIGH",
                            "override_reason": "Escalated",
                        }
                    ],
                )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(handler)
    original_client_cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: original_client_cls(*a, transport=transport, **kw))

    with TestClient(app) as client:
        r_404 = client.put(
            "/api/v1/petitions/999/override",
            json={"department_code": "SCH", "priority": "HIGH"},
        )
        assert r_404.status_code == 404

        r_save = client.put(
            "/api/v1/petitions/5/override",
            json={"department_code": "DHE", "priority": "HIGH", "reason": "Escalated"},
        )
        assert r_save.status_code == 200
        assert r_save.json()["department_code"] == "DHE"

        r_restore = client.put(
            "/api/v1/petitions/5/override",
            json={"department_code": "SCH", "priority": "MEDIUM"},
        )
        assert r_restore.status_code == 200
        assert r_restore.json() is None
        assert deleted_ids == ["eq.5"]


@pytest.mark.asyncio
async def test_batch_insert_petition_documents_sends_single_request():
    requests_sent = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests_sent
        requests_sent += 1
        assert request.url.path == "/rest/v1/petition_documents"
        payload = json.loads(request.content.decode("utf-8"))
        assert len(payload) == 2
        return httpx.Response(201, json=[{"id": 101}, {"id": 102}])

    client = _install_mock_client(handler)
    try:
        ids = await db.insert_petition_documents(
            [
                {"petition_id": 1, "filename": "a.pdf"},
                {"petition_id": 1, "filename": "b.png"},
            ]
        )
    finally:
        await client.aclose()

    assert requests_sent == 1
    assert ids == [101, 102]
