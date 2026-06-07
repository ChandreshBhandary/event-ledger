from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.db.database import get_db
from app.services.account_client import get_circuit_breaker, get_metrics

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        pass

    cb = get_circuit_breaker()

    return {
        "service": "event-gateway",
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "error",
        "circuit_breaker": {
            "name": cb.name,
            "state": str(cb.current_state),
            "fail_count": cb.fail_counter,
        },
        "metrics": get_metrics(),
    }
