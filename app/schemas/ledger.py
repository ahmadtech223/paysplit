from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, computed_field
from app.models.enums import (
    AccountType,
    EntryType,
    NormalBalance,
    TransactionStatus,
    TransactionType,
)


class VaultCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=150, examples=["Emergency Fund"])
    is_locked: bool = Field(default=False)
    vault_goal_minor: int | None = Field(default=None, gt=0, examples=[100000000])
    lock_until: datetime | None = Field(default=None)


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str | None
    account_type: AccountType
    normal_balance: NormalBalance
    name: str
    currency: str
    balance_minor: int
    is_locked: bool
    vault_goal_minor: int | None
    lock_until: datetime | None
    created_at: datetime

    @computed_field
    @property
    def balance_major(self) -> Decimal:
        return (Decimal(self.balance_minor) / Decimal("100")).quantize(Decimal("0.01"))


class LedgerEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    transaction_id: str
    account_id: str
    entry_type: EntryType
    amount_minor: int
    currency: str
    balance_after_minor: int
    created_at: datetime

    @computed_field
    @property
    def amount_major(self) -> Decimal:
        return (Decimal(self.amount_minor) / Decimal("100")).quantize(Decimal("0.01"))


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    idempotency_key: str
    user_id: str | None
    tx_type: TransactionType
    status: TransactionStatus
    reference: str
    description: str
    metadata_json: dict | None
    created_at: datetime
    entries: list[LedgerEntryResponse] = []
