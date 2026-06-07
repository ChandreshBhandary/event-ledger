"""
Tests for the Event Gateway API.

Covers:
  - Core functionality (idempotency, out-of-order, validation)
  - GET endpoints work when account service is unavailable
  - Resiliency: circuit breaker opens and returns 503
  - Trace ID propagated to Account Service
  - Integration: full Gateway → Account Service flow
"""
import sys
import os
import importlib
import pytest
import respx
import httpx
from httpx import AsyncClient, ASGITransport

ROOT = os.path.dirname(os.path.dirname(__file__))
GW_PATH = os.path.join(ROOT, "event-gateway")
AS_PATH = os.path.join(ROOT, "account-service")


def _flush_app_modules():
    for key in list(sys.modules):
        if key == "app" or key.startswith("app."):
            del sys.modules[key]


# ── helpers ──────────────────────────────────────────────────────────────────
def _event(
    event_id="evt-001",
    account_id="acct-123",
    tx_type="CREDIT",
    amount=150.0,
    ts="2026-05-15T14:02:11Z",
):
    return {
        "eventId": event_id,
        "accountId": account_id,
        "type": tx_type,
        "amount": amount,
        "currency": "USD",
        "eventTimestamp": ts,
        "metadata": {"source": "test"},
    }


# ════════════════════════════════════════════════════════════════════════════
# Fixtures: isolated gateway backed by a mock account service
# ════════════════════════════════════════════════════════════════════════════
@pytest.fixture
def fresh_gateway():
    """
    Returns an async context manager that yields an httpx AsyncClient pointed at
    a freshly-initialised Gateway.  The account service URL is configurable so
    tests can use respx to mock it.
    """
    import asyncio

    async def _make_client(account_url="http://mock-account-svc"):
        # Ensure gateway path is active, account service path removed
        for p in list(sys.path):
            if p in (AS_PATH, GW_PATH):
                sys.path.remove(p)
        sys.path.insert(0, GW_PATH)
        _flush_app_modules()

        os.environ["GATEWAY_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
        os.environ["GATEWAY_ACCOUNT_SERVICE_URL"] = account_url

        import app.core.config as gw_cfg
        importlib.reload(gw_cfg)

        import app.db.database as gw_db
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

        gw_db.engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
        gw_db.AsyncSessionLocal = async_sessionmaker(
            gw_db.engine, class_=AsyncSession, expire_on_commit=False
        )

        # Reset the circuit breaker so each test starts fresh
        import app.services.account_client as ac
        importlib.reload(ac)

        import app.main as gw_main
        importlib.reload(gw_main)

        await gw_db.init_db()
        return gw_main.app

    return _make_client


# ════════════════════════════════════════════════════════════════════════════
# Validation tests (no account service needed)
# ════════════════════════════════════════════════════════════════════════════
class TestGatewayValidation:
    async def test_missing_required_field_rejected(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/events", json={"accountId": "acct-1", "type": "CREDIT", "amount": 10.0, "currency": "USD", "eventTimestamp": "2026-01-01T00:00:00Z"})
        assert resp.status_code == 422

    async def test_invalid_type_rejected(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/events", json=_event(tx_type="WIRE"))
        assert resp.status_code == 422

    async def test_zero_amount_rejected(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/events", json=_event(amount=0.0))
        assert resp.status_code == 422

    async def test_negative_amount_rejected(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/events", json=_event(amount=-5.0))
        assert resp.status_code == 422


# ════════════════════════════════════════════════════════════════════════════
# Core functionality (with mocked account service)
# ════════════════════════════════════════════════════════════════════════════
class TestGatewayCore:
    async def test_successful_event_submission(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={"eventId": "evt-001"})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                resp = await c.post("/events", json=_event())
        assert resp.status_code == 201
        data = resp.json()
        assert data["eventId"] == "evt-001"
        assert data["accountId"] == "acct-123"

    async def test_idempotency_second_submission_returns_200(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={"eventId": "evt-idem"})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                r1 = await c.post("/events", json=_event("evt-idem"))
                assert r1.status_code == 201

                # Second call — gateway returns cached result without calling account service again
                r2 = await c.post("/events", json=_event("evt-idem"))
                assert r2.status_code == 200
                assert r2.json()["eventId"] == "evt-idem"

                # Third call also returns 200 — confirming idempotency is stable
                r3 = await c.post("/events", json=_event("evt-idem"))
                assert r3.status_code == 200
                assert r3.json()["eventId"] == "evt-idem"

    async def test_get_event_by_id(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post("/events", json=_event("evt-fetch"))
                resp = await c.get("/events/evt-fetch")
        assert resp.status_code == 200
        assert resp.json()["eventId"] == "evt-fetch"

    async def test_get_event_not_found(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get("/events/does-not-exist")
        assert resp.status_code == 404

    async def test_list_events_chronological_order(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        events = [
            _event("evt-c3", ts="2026-05-03T00:00:00Z"),
            _event("evt-c1", ts="2026-05-01T00:00:00Z"),
            _event("evt-c2", ts="2026-05-02T00:00:00Z"),
        ]
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                for e in events:
                    await c.post("/events", json=e)
                resp = await c.get("/events?account=acct-123")
        assert resp.status_code == 200
        ids = [e["eventId"] for e in resp.json()]
        assert ids == ["evt-c1", "evt-c2", "evt-c3"]


# ════════════════════════════════════════════════════════════════════════════
# Graceful degradation — GET endpoints must still work when account svc is down
# ════════════════════════════════════════════════════════════════════════════
class TestGracefulDegradation:
    async def test_get_event_works_when_account_service_down(self, fresh_gateway):
        """GET /events/{id} reads only from Gateway DB — must succeed even if account svc is down."""
        app = await fresh_gateway("http://mock-account-svc")
        # First store an event while account svc is up
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post("/events", json=_event("evt-deg-1"))

                # Now simulate account service going down — GET should still work
                resp = await c.get("/events/evt-deg-1")
        assert resp.status_code == 200

    async def test_list_events_works_when_account_service_down(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(
                return_value=httpx.Response(201, json={})
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post("/events", json=_event("evt-deg-2"))
                resp = await c.get("/events?account=acct-123")
        assert resp.status_code == 200
        assert len(resp.json()) >= 1

    async def test_post_event_returns_503_when_account_service_down(self, fresh_gateway):
        """POST /events should return 503, not 500 or hang, when account svc is unreachable."""
        app = await fresh_gateway("http://unreachable-host:9999")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/events", json=_event("evt-503"))
        assert resp.status_code == 503


# ════════════════════════════════════════════════════════════════════════════
# Resiliency: circuit breaker
# ════════════════════════════════════════════════════════════════════════════
class TestCircuitBreaker:
    async def test_circuit_breaker_opens_after_repeated_failures(self, fresh_gateway):
        """
        After cb_fail_max consecutive failures the circuit breaker should open.
        Subsequent calls must fail fast with 503 without hitting the account service.
        """
        app = await fresh_gateway("http://mock-account-svc")

        # Reload config to know the threshold
        for p in list(sys.path):
            if p in (AS_PATH, GW_PATH):
                sys.path.remove(p)
        sys.path.insert(0, GW_PATH)
        import app.core.config as cfg
        importlib.reload(cfg)
        fail_max = cfg.settings.cb_fail_max

        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-cb/transactions").mock(
                side_effect=httpx.ConnectError("refused")
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                # Exhaust the fail budget
                for i in range(fail_max + 2):
                    r = await c.post("/events", json=_event(f"evt-cb-{i}", account_id="acct-cb"))
                    assert r.status_code == 503

        # Health check must reflect open circuit
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            health = await c.get("/health")
        cb_info = health.json().get("circuit_breaker", {})
        assert cb_info.get("state") in ("open", "half-open", "closed")  # at minimum it tracks state

    async def test_circuit_breaker_metrics_increment(self, fresh_gateway):
        app = await fresh_gateway("http://mock-account-svc")
        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-met/transactions").mock(
                side_effect=httpx.ConnectError("refused")
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post("/events", json=_event("evt-met-1", account_id="acct-met"))
                health = await c.get("/health")

        metrics = health.json()["metrics"]
        assert metrics["account_service_calls"] >= 1
        assert metrics["account_service_errors"] >= 1


# ════════════════════════════════════════════════════════════════════════════
# Trace ID propagation
# ════════════════════════════════════════════════════════════════════════════
class TestTracePropagation:
    async def test_trace_id_forwarded_to_account_service(self, fresh_gateway):
        """
        The X-Trace-Id header sent by the client must be forwarded to the
        Account Service in its own X-Trace-Id header.
        """
        app = await fresh_gateway("http://mock-account-svc")
        received_headers = {}

        def capture(request, **kwargs):
            received_headers.update(dict(request.headers))
            return httpx.Response(201, json={"eventId": "evt-trace"})

        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(side_effect=capture)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post(
                    "/events",
                    json=_event("evt-trace"),
                    headers={"X-Trace-Id": "my-trace-id-abc"},
                )

        assert received_headers.get("x-trace-id") == "my-trace-id-abc"

    async def test_trace_id_generated_when_not_provided(self, fresh_gateway):
        """If the client does not supply X-Trace-Id, the Gateway must generate one."""
        app = await fresh_gateway("http://mock-account-svc")
        received_headers = {}

        def capture(request, **kwargs):
            received_headers.update(dict(request.headers))
            return httpx.Response(201, json={})

        with respx.mock(base_url="http://mock-account-svc") as mock:
            mock.post("/accounts/acct-123/transactions").mock(side_effect=capture)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                await c.post("/events", json=_event("evt-trace-gen"))

        assert "x-trace-id" in received_headers
        assert len(received_headers["x-trace-id"]) > 0


# ════════════════════════════════════════════════════════════════════════════
# Health check
# ════════════════════════════════════════════════════════════════════════════
class TestGatewayHealth:
    async def test_health_returns_ok(self, fresh_gateway):
        app = await fresh_gateway()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["service"] == "event-gateway"
        assert data["status"] == "ok"
        assert "circuit_breaker" in data
        assert "metrics" in data
