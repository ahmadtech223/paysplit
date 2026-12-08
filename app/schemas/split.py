from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator
from app.models.enums import (
    DestinationType,
    InsufficientFundsPolicy,
    RuleType,
    SplitExecutionStatus,
    SplitItemStatus,
    TriggerSource,
)


class SplitProfileUpdateRequest(BaseModel):
    insufficient_funds_policy: InsufficientFundsPolicy
    is_active: bool = True


class SplitProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    insufficient_funds_policy: InsufficientFundsPolicy
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SplitRuleCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120, examples=["Emergency Fund"])
    rule_type: RuleType
    destination_type: DestinationType
    percentage: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("100"), examples=["10.00"])
    fixed_amount_minor: int | None = Field(default=None, gt=0, examples=[10000000])
    priority: int = Field(default=1, ge=1, le=100)
    is_active: bool = Field(default=True)

    vault_account_id: str | None = Field(default=None)
    bank_code: str | None = Field(default=None, min_length=3, max_length=20, examples=["058"])
    account_number: str | None = Field(default=None, min_length=10, max_length=20, examples=["0123456789"])
    beneficiary_name: str | None = Field(default=None, min_length=2, max_length=150, examples=["Mrs. Okafor"])

    @model_validator(mode="after")
    def validate_rule_fields(self) -> "SplitRuleCreateRequest":
        if self.rule_type == RuleType.PERCENTAGE:
            if self.percentage is None or self.fixed_amount_minor is not None:
                raise ValueError("PERCENTAGE rule requires 'percentage' and must omit 'fixed_amount_minor'")
        elif self.rule_type == RuleType.FIXED:
            if self.fixed_amount_minor is None or self.percentage is not None:
                raise ValueError("FIXED rule requires 'fixed_amount_minor' and must omit 'percentage'")

        if self.destination_type == DestinationType.SAVINGS_VAULT:
            if not self.vault_account_id:
                raise ValueError("SAVINGS_VAULT destination requires 'vault_account_id'")
        elif self.destination_type == DestinationType.EXTERNAL_BANK:
            if not (self.bank_code and self.account_number and self.beneficiary_name):
                raise ValueError(
                    "EXTERNAL_BANK destination requires 'bank_code', 'account_number', and 'beneficiary_name'"
                )
        return self


class SplitRuleUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    percentage: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("100"))
    fixed_amount_minor: int | None = Field(default=None, gt=0)
    priority: int | None = Field(default=None, ge=1, le=100)
    vault_account_id: str | None = None
    bank_code: str | None = Field(default=None, min_length=3, max_length=20)
    account_number: str | None = Field(default=None, min_length=10, max_length=20)
    beneficiary_name: str | None = Field(default=None, min_length=2, max_length=150)


class SplitRuleOrderItem(BaseModel):
    rule_id: str
    priority: int = Field(..., ge=1, le=100)


class SplitRuleReorderRequest(BaseModel):
    orders: list[SplitRuleOrderItem] = Field(..., min_length=1)


class SplitRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    profile_id: str
    user_id: str
    name: str
    rule_type: RuleType
    destination_type: DestinationType
    percentage: Decimal | None
    fixed_amount_minor: int | None
    priority: int
    is_active: bool
    vault_account_id: str | None
    bank_code: str | None
    account_number: str | None
    beneficiary_name: str | None
    created_at: datetime
    updated_at: datetime


class SplitExecutionItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    rule_id: str | None
    rule_name: str
    rule_type: RuleType
    destination_type: DestinationType
    requested_amount_minor: int
    executed_amount_minor: int
    status: SplitItemStatus
    reason: str | None
    ledger_transaction_id: str | None


class SplitExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    idempotency_key: str
    inflow_transaction_id: str | None
    trigger_source: TriggerSource
    gross_amount_minor: int
    allocated_amount_minor: int
    unallocated_remainder_minor: int
    status: SplitExecutionStatus
    created_at: datetime
    items: list[SplitExecutionItemResponse] = []

    @computed_field
    @property
    def gross_amount_major(self) -> Decimal:
        return (Decimal(self.gross_amount_minor) / Decimal("100")).quantize(Decimal("0.01"))
