"""
Shared fixtures.  Each service gets its own in-memory SQLite DB so tests
are fully isolated from each other and from any on-disk databases.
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
    """Remove all cached 'app.*' entries from sys.modules so the next
    import loads cleanly from whichever path is currently first."""
    for key in list(sys.modules):
        if key == "app" or key.startswith("app."):
            del sys.modules[key]


def _use_path(keep, remove):
    """Swap sys.path so that *keep* is first and *remove* is absent."""
    if remove in sys.path:
        sys.path.remove(remove)
    if keep not in sys.path:
        sys.path.insert(0, keep)


# ════════════════════════════════════════════════════════════════════════════
# Account Service fixture
# ════════════════════════════════════════════════════════════════════════════
@pytest_asyncio.fixture
async def account_app():
    """Fresh Account Service app backed by an in-memory SQLite database."""
    _use_path(AS_PATH, GW_PATH)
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
    yield acc_main.app


@pytest_asyncio.fixture
async def account_client(account_app):
    async with AsyncClient(transport=ASGITransport(app=account_app), base_url="http://test") as c:
        yield c


# ════════════════════════════════════════════════════════════════════════════
# Event Gateway fixture
# ════════════════════════════════════════════════════════════════════════════
@pytest_asyncio.fixture
async def gateway_app(account_client):
    _use_path(GW_PATH, AS_PATH)
    _flush_app_modules()

    os.environ["GATEWAY_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    os.environ["GATEWAY_ACCOUNT_SERVICE_URL"] = "http://account-service"

    import app.core.config as gw_cfg
    importlib.reload(gw_cfg)

    import app.db.database as gw_db
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

    gw_db.engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    gw_db.AsyncSessionLocal = async_sessionmaker(
        gw_db.engine, class_=AsyncSession, expire_on_commit=False
    )

    import app.services.account_client as acc_client_mod
    importlib.reload(acc_client_mod)

    from httpx import ASGITransport as T

    async def _patched_post(path, payload, trace_id):
        async with AsyncClient(
            transport=T(app=account_client._transport.app),
            base_url="http://account-service",
        ) as c:
            return await c.post(path, json=payload, headers={"X-Trace-Id": trace_id})

    async def _patched_get(path, trace_id):
        async with AsyncClient(
            transport=T(app=account_client._transport.app),
            base_url="http://account-service",
        ) as c:
            return await c.get(path, headers={"X-Trace-Id": trace_id})

    acc_client_mod._post = _patched_post
    acc_client_mod._get = _patched_get

    import app.main as gw_main
    importlib.reload(gw_main)

    await gw_db.init_db()
    yield gw_main.app

    # Restore for next fixture
    _use_path(AS_PATH, GW_PATH)
    _flush_app_modules()


@pytest_asyncio.fixture
async def gateway_client(gateway_app):
    async with AsyncClient(transport=ASGITransport(app=gateway_app), base_url="http://test") as c:
        yield c