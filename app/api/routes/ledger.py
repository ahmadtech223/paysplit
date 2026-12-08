from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.ledger import (
    AccountResponse,
    LedgerEntryResponse,
    TransactionResponse,
    VaultCreateRequest,
)
from app.services.ledger_service import LedgerService

router = APIRouter(prefix="/ledger", tags=["Double-Entry Ledger & Vaults"])


@router.get(
    "/accounts",
    response_model=list[AccountResponse],
    summary="List user's main wallet and savings vault accounts",
)
async def list_accounts(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AccountResponse]:
    accounts = await LedgerService.list_user_accounts(db, current_user.id)
    return [AccountResponse.model_validate(a) for a in accounts]


@router.post(
    "/vaults",
    response_model=AccountResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new savings vault sub-account",
)
async def create_vault(
    payload: VaultCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AccountResponse:
    vault = await LedgerService.create_savings_vault(
        db,
        user_id=current_user.id,
        name=payload.name,
        is_locked=payload.is_locked,
        vault_goal_minor=payload.vault_goal_minor,
        lock_until=payload.lock_until,
    )
    await db.commit()
    await db.refresh(vault)
    return AccountResponse.model_validate(vault)


@router.get(
    "/accounts/{account_id}/entries",
    response_model=list[LedgerEntryResponse],
    summary="List immutable double-entry ledger lines for a specific account",
)
async def list_account_entries(
    account_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[LedgerEntryResponse]:
    entries = await LedgerService.list_account_entries(db, current_user.id, account_id, limit=limit)
    return [LedgerEntryResponse.model_validate(e) for e in entries]


@router.get(
    "/transactions",
    response_model=list[TransactionResponse],
    summary="List user's posted ledger transactions and their balanced entries",
)
async def list_transactions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[TransactionResponse]:
    txs = await LedgerService.list_user_transactions(db, current_user.id, limit=limit, offset=offset)
    return [TransactionResponse.model_validate(tx) for tx in txs]
