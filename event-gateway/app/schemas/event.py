from datetime import datetime
from typing import Any
from pydantic import BaseModel, field_validator, ConfigDict
from decimal import Decimal


class EventCreate(BaseModel):
    eventId: str
    accountId: str
    type: str
    amount: float
    currency: str
    eventTimestamp: datetime
    metadata: dict[str, Any] | None = None

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in ("CREDIT", "DEBIT"):
            raise ValueError("type must be CREDIT or DEBIT")
        return v

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("amount must be greater than 0")
        return v

    @field_validator("eventId", "accountId", "currency")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("field must not be empty")
        return v


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    eventId: str
    accountId: str
    type: str
    amount: float
    currency: str
    eventTimestamp: datetime
    metadata: dict[str, Any] | None = None
    receivedAt: datetime

    @classmethod
    def from_orm_event(cls, e) -> "EventResponse":
        return cls(
            eventId=e.event_id,
            accountId=e.account_id,
            type=e.type,
            amount=float(e.amount),
            currency=e.currency,
            eventTimestamp=e.event_timestamp,
            metadata=e.metadata_,
            receivedAt=e.received_at,
        )


class ErrorResponse(BaseModel):
    error: str
    detail: str | None = None
