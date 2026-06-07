"""
Account service logic.

Balance computation:
  balance = SUM(amount WHERE type='CREDIT') - SUM(amount WHERE type='DEBIT')

Out-of-order tolerance: transactions are stored with their original eventTimestamp.
Balance is always recomputed from all stored transactions — order of arrival does
not affect the result.

Idempotency: if a transaction with the same eventId already exists, we return the
existing record without mutating the balance.
"""

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models.account import Account, Transaction
from app.schemas.account import TransactionCreate


async def get_or_create_account(db: AsyncSession, account_id: str, currency: str) -> Account:
    result = await db.execute(select(Account).where(Account.account_id == account_id))
    account = result.scalar_one_or_none()
    if not account:
        account = Account(account_id=account_id, currency=currency, created_at=datetime.now(timezone.utc))
        db.add(account)
        await db.flush()
    return account


async def apply_transaction(
    db: AsyncSession, account_id: str, payload: TransactionCreate
) -> tuple[Transaction, bool]:
    """Returns (transaction, created). created=False means idempotent duplicate."""
    # Idempotency check
    result = await db.execute(
        select(Transaction).where(Transaction.event_id == payload.eventId)
    )
    existing = result.scalar_one_or_none()
    if existing:
        return existing, False

    # Ensure account exists
    await get_or_create_account(db, account_id, payload.currency)

    tx = Transaction(
        event_id=payload.eventId,
        account_id=account_id,
        type=payload.type,
        amount=payload.amount,
        currency=payload.currency,
        event_timestamp=payload.eventTimestamp,
        applied_at=datetime.now(timezone.utc),
    )
    db.add(tx)
    await db.commit()
    await db.refresh(tx)
    return tx, True


async def compute_balance(db: AsyncSession, account_id: str) -> float:
    """Recompute balance from all transactions — correct regardless of arrival order."""
    result = await db.execute(
        select(Transaction).where(Transaction.account_id == account_id)
    )
    transactions = result.scalars().all()
    balance = Decimal("0")
    for tx in transactions:
        if tx.type == "CREDIT":
            balance += Decimal(str(tx.amount))
        else:
            balance -= Decimal(str(tx.amount))
    return float(balance)


async def get_account(db: AsyncSession, account_id: str) -> Account | None:
    result = await db.execute(select(Account).where(Account.account_id == account_id))
    return result.scalar_one_or_none()
