import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.telemetry import logger
from app.db.database import get_db
from app.schemas.event import EventCreate, EventResponse, ErrorResponse
from app.services import event_service
from app.services.account_client import apply_transaction, AccountServiceUnavailable

router = APIRouter(prefix="/events", tags=["events"])


def _trace_id(request: Request) -> str:
    """Extract or generate a trace ID for the request."""
    return request.headers.get("X-Trace-Id") or str(uuid.uuid4())


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=EventResponse,
    responses={
        200: {"description": "Duplicate — original event returned", "model": EventResponse},
        400: {"description": "Validation error", "model": ErrorResponse},
        503: {"description": "Account service unavailable", "model": ErrorResponse},
    },
)
async def submit_event(
    payload: EventCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    log = logger.bind(trace_id=trace_id) if hasattr(logger, "bind") else logger
    logger.info(
        "POST /events received",
        extra={"trace_id": trace_id, "event_id": payload.eventId, "account_id": payload.accountId},
    )

    # Persist (idempotent)
    event, created = await event_service.create_event(db, payload)

    if not created:
        logger.info(
            "Duplicate event — returning cached",
            extra={"trace_id": trace_id, "event_id": payload.eventId},
        )
        from fastapi.responses import JSONResponse
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=EventResponse.from_orm_event(event).model_dump(mode="json"),
        )

    # Forward to Account Service
    try:
        await apply_transaction(
            account_id=payload.accountId,
            event_id=payload.eventId,
            tx_type=payload.type,
            amount=payload.amount,
            currency=payload.currency,
            event_timestamp=payload.eventTimestamp.isoformat(),
            trace_id=trace_id,
        )
    except AccountServiceUnavailable as exc:
        # Roll back the persisted event so a retry can re-attempt
        await db.delete(event)
        await db.commit()
        logger.error(
            "Account service unavailable — rolled back event",
            extra={"trace_id": trace_id, "event_id": payload.eventId, "error": str(exc)},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )

    logger.info(
        "Event created and applied",
        extra={"trace_id": trace_id, "event_id": payload.eventId},
    )
    return EventResponse.from_orm_event(event)


@router.get(
    "/{event_id}",
    response_model=EventResponse,
    responses={404: {"description": "Not found", "model": ErrorResponse}},
)
async def get_event(
    event_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    logger.info("GET /events/{id}", extra={"trace_id": trace_id, "event_id": event_id})

    event = await event_service.get_event_by_id(db, event_id)
    if not event:
        raise HTTPException(status_code=404, detail=f"Event '{event_id}' not found")
    return EventResponse.from_orm_event(event)


@router.get(
    "",
    response_model=List[EventResponse],
)
async def list_events(
    account: str = Query(..., description="Account ID to filter by"),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    logger.info("GET /events?account=", extra={"trace_id": trace_id, "account_id": account})

    events = await event_service.get_events_by_account(db, account)
    return [EventResponse.from_orm_event(e) for e in events]
