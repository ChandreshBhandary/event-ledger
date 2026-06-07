from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError

from app.core.telemetry import logger, tracer_provider
from app.db.database import init_db
from app.api import events, health


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Event Gateway starting up")
    await init_db()
    yield
    logger.info("Event Gateway shutting down")
    tracer_provider.shutdown()


app = FastAPI(
    title="Event Gateway API",
    description="Public-facing entry point for financial transaction events",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(events.router)
app.include_router(health.router)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    detail = "; ".join(
        f"{'.'.join(str(l) for l in e['loc'])}: {e['msg']}" for e in errors
    )
    logger.warning("Validation error", extra={"detail": detail, "path": str(request.url)})
    return JSONResponse(
        status_code=422,
        content={"error": "Validation failed", "detail": detail},
    )
