"""
Integration tests: full Gateway → Account Service flow.

Both services run as real ASGI apps in-process with in-memory SQLite databases.
No mocking of HTTP — the Gateway actually calls the Account Service via an
ASGI transport-backed httpx client, giving us end-to-end coverage.
"""
import sys
import os
import importlib
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

ROOT = os.path.dirname(os.path.dirname(__file__))
GW_PATH = os.path.join(ROOT, "event-gateway")
AS_PATH = os.path.join(ROOT, "account-service")


def _flush_app_modules():
    for key in list(sys.modules):
        if key == "app" or key.startswith("app."):
            del sys.modules[key]


@pytest_asyncio.fixture
async def services():
    """
    Boots both services in-process.  Patches the Gateway's account client to
    route calls through the Account Service ASGI app rather than real TCP.
    Yields (gateway_client, account_client).
    """
    # ── Account Service ──────────────────────────────────────────────────────
    for p in list(sys.path):
        if p in (AS_PATH, GW_PATH):
            sys.path.remove(p)
    sys.path.insert(0, AS_PATH)
    _flush_app_modules()

    os.environ["ACCOUNT_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

    import app.core.config as acc_cfg
    importlib.reload(acc_cfg)

    import app.db.database as acc_db
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

    acc_db.engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    acc_db.AsyncSessionLocal = async_sessionmaker(
        acc_db.engine, class_=AsyncSession, expire_on_commit=False
    )

    import app.main as acc_main
    importlib.reload(acc_main)
    await acc_db.init_db()
    account_app = acc_main.app

    # ── Gateway ──────────────────────────────────────────────────────────────
    sys.path.remove(AS_PATH)
    sys.path.insert(0, GW_PATH)
    _flush_app_modules()

    os.environ["GATEWAY_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    os.environ["GATEWAY_ACCOUNT_SERVICE_URL"] = "http://account-service"

    import app.core.config as gw_cfg  # type: ignore
    importlib.reload(gw_cfg)

    import app.db.database as gw_db  # type: ignore
    gw_db.engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    gw_db.AsyncSessionLocal = async_sessionmaker(
        gw_db.engine, class_=AsyncSession, expire_on_commit=False
    )

    import app.services.account_client as ac  # type: ignore
    importlib.reload(ac)

    # Patch HTTP calls to route through account_app ASGI
    async def _patched_post(path, payload, trace_id):
        async with AsyncClient(
            transport=ASGITransport(app=account_app),
            base_url="http://account-service",
        ) as c:
            return await c.post(path, json=payload, headers={"X-Trace-Id": trace_id})

    async def _patched_get(path, trace_id):
        async with AsyncClient(
            transport=ASGITransport(app=account_app),
            base_url="http://account-service",
        ) as c:
            return await c.get(path, headers={"X-Trace-Id": trace_id})

    ac._post = _patched_post
    ac._get = _patched_get

    import app.main as gw_main  # type: ignore
    importlib.reload(gw_main)
    await gw_db.init_db()

    async with (
        AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as gw,
        AsyncClient(transport=ASGITransport(app=account_app), base_url="http://test") as ac_client,
    ):
        yield gw, ac_client


def _event(eid, acct="acct-integ", tx_type="CREDIT", amount=100.0, ts="2026-05-01T10:00:00Z"):
    return {
        "eventId": eid,
        "accountId": acct,
        "type": tx_type,
        "amount": amount,
        "currency": "USD",
        "eventTimestamp": ts,
    }


# ────────────────────────────────────────────────────────────────────────────
class TestIntegration:
    async def test_full_flow_credit_and_balance(self, services):
        gw, ac = services
        resp = await gw.post("/events", json=_event("integ-evt-1", amount=200.0))
        assert resp.status_code == 201

        bal = await ac.get("/accounts/acct-integ/balance")
        assert bal.status_code == 200
        assert bal.json()["balance"] == pytest.approx(200.0)

    async def test_full_flow_credit_debit_balance(self, services):
        gw, ac = services
        await gw.post("/events", json=_event("integ-cr-1", amount=500.0))
        await gw.post("/events", json=_event("integ-db-1", tx_type="DEBIT", amount=150.0))

        bal = await ac.get("/accounts/acct-integ/balance")
        assert bal.json()["balance"] == pytest.approx(350.0)

    async def test_full_flow_idempotency_no_double_credit(self, services):
        gw, ac = services
        evt = _event("integ-idem-1", amount=100.0)
        r1 = await gw.post("/events", json=evt)
        r2 = await gw.post("/events", json=evt)

        assert r1.status_code == 201
        assert r2.status_code == 200

        bal = await ac.get("/accounts/acct-integ/balance")
        # Balance should include only one credit of 100
        assert bal.json()["balance"] == pytest.approx(100.0)

    async def test_full_flow_out_of_order_balance_correct(self, services):
        gw, ac = services
        # Submit in reverse order
        events = [
            _event("integ-ooo-3", amount=30.0, ts="2026-05-03T00:00:00Z"),
            _event("integ-ooo-1", amount=100.0, ts="2026-05-01T00:00:00Z"),
            _event("integ-ooo-2", tx_type="DEBIT", amount=50.0, ts="2026-05-02T00:00:00Z"),
        ]
        for e in events:
            await gw.post("/events", json=e)

        # Gateway should list them in chronological order
        listed = await gw.get("/events?account=acct-integ")
        assert listed.status_code == 200
        ids = [e["eventId"] for e in listed.json()]
        assert ids == ["integ-ooo-1", "integ-ooo-2", "integ-ooo-3"]

        # Balance must be 100 - 50 + 30 = 80
        bal = await ac.get("/accounts/acct-integ/balance")
        assert bal.json()["balance"] == pytest.approx(80.0)

    async def test_both_health_checks_pass(self, services):
        gw, ac = services
        gw_health = await gw.get("/health")
        ac_health = await ac.get("/health")
        assert gw_health.json()["status"] == "ok"
        assert ac_health.json()["status"] == "ok"
