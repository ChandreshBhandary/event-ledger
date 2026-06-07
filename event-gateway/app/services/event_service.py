from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models.event import Event
from app.schemas.event import EventCreate, EventResponse


async def get_event_by_id(db: AsyncSession, event_id: str) -> Event | None:
    result = await db.execute(select(Event).where(Event.event_id == event_id))
    return result.scalar_one_or_none()


async def get_events_by_account(db: AsyncSession, account_id: str) -> list[Event]:
    result = await db.execute(
        select(Event)
        .where(Event.account_id == account_id)
        .order_by(Event.event_timestamp.asc())
    )
    return list(result.scalars().all())


async def create_event(db: AsyncSession, payload: EventCreate) -> tuple[Event, bool]:
    """
    Returns (event, created) where created=False means it was a duplicate.
    Idempotency: if the eventId already exists, return the stored record unchanged.
    """
    existing = await get_event_by_id(db, payload.eventId)
    if existing:
        return existing, False

    event = Event(
        event_id=payload.eventId,
        account_id=payload.accountId,
        type=payload.type,
        amount=payload.amount,
        currency=payload.currency,
        event_timestamp=payload.eventTimestamp,
        metadata_=payload.metadata,
        received_at=datetime.now(timezone.utc),
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return event, True
