from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.telemetry import logger
from app.db.database import get_db
from app.schemas.account import TransactionCreate, TransactionResponse, BalanceResponse, AccountResponse
from app.services import account_service

router = APIRouter(prefix="/accounts", tags=["accounts"])


def _trace_id(request: Request) -> str:
    return request.headers.get("X-Trace-Id", "unknown")


@router.post(
    "/{account_id}/transactions",
    status_code=status.HTTP_201_CREATED,
    response_model=TransactionResponse,
)
async def apply_transaction(
    account_id: str,
    payload: TransactionCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    logger.info(
        "POST /accounts/{account_id}/transactions",
        extra={"trace_id": trace_id, "account_id": account_id, "event_id": payload.eventId},
    )

    tx, created = await account_service.apply_transaction(db, account_id, payload)

    if not created:
        logger.info(
            "Idempotent duplicate transaction",
            extra={"trace_id": trace_id, "event_id": payload.eventId},
        )
        from fastapi.responses import JSONResponse
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=TransactionResponse.from_orm(tx).model_dump(mode="json"),
        )

    logger.info(
        "Transaction applied",
        extra={"trace_id": trace_id, "event_id": payload.eventId, "type": payload.type, "amount": payload.amount},
    )
    return TransactionResponse.from_orm(tx)


@router.get("/{account_id}/balance", response_model=BalanceResponse)
async def get_balance(
    account_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    logger.info("GET /accounts/{account_id}/balance", extra={"trace_id": trace_id, "account_id": account_id})

    balance = await account_service.compute_balance(db, account_id)
    # Determine currency from latest transaction if account exists
    account = await account_service.get_account(db, account_id)
    currency = account.currency if account else "USD"
    return BalanceResponse(accountId=account_id, balance=balance, currency=currency)


@router.get("/{account_id}", response_model=AccountResponse)
async def get_account(
    account_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    trace_id = _trace_id(request)
    logger.info("GET /accounts/{account_id}", extra={"trace_id": trace_id, "account_id": account_id})

    account = await account_service.get_account(db, account_id)
    if not account:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found")

    balance = await account_service.compute_balance(db, account_id)
    txs = sorted(account.transactions, key=lambda t: t.event_timestamp)
    return AccountResponse(
        accountId=account.account_id,
        currency=account.currency,
        balance=balance,
        transactions=[TransactionResponse.from_orm(t) for t in txs],
    )
