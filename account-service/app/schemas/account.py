from datetime import datetime
from pydantic import BaseModel, field_validator, ConfigDict


class TransactionCreate(BaseModel):
    eventId: str
    type: str
    amount: float
    currency: str
    eventTimestamp: datetime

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


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    eventId: str
    type: str
    amount: float
    currency: str
    eventTimestamp: datetime
    appliedAt: datetime

    @classmethod
    def from_orm(cls, t) -> "TransactionResponse":
        return cls(
            eventId=t.event_id,
            type=t.type,
            amount=float(t.amount),
            currency=t.currency,
            eventTimestamp=t.event_timestamp,
            appliedAt=t.applied_at,
        )


class BalanceResponse(BaseModel):
    accountId: str
    balance: float
    currency: str


class AccountResponse(BaseModel):
    accountId: str
    currency: str
    balance: float
    transactions: list[TransactionResponse]
