from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.models.enums import NotificationType, PayCycleFrequency, PayoutStatus
from app.schemas.split import SplitExecutionResponse


class SimulateInflowRequest(BaseModel):
    user_id: str | None = Field(default=None, description="Optional user ID; defaults to authenticated user")
    amount_minor: int | None = Field(default=None, gt=0, examples=[60000000])
    reference: str | None = Field(default=None, max_length=128)
    narration: str = Field(default="Monthly Salary Deposit", max_length=255)


class PaystackWebhookData(BaseModel):
    reference: str
    amount: int = Field(..., gt=0, description="Amount in minor units (kobo)")
    currency: str = Field(default="NGN")
    account_number: str = Field(..., description="Destination PaySplit virtual account number")
    narration: str | None = Field(default="Salary Inflow")
    metadata: dict | None = None


class PaystackWebhookPayload(BaseModel):
    event: str = Field(..., examples=["charge.success"])
    data: PaystackWebhookData


class PayoutTransferResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    execution_item_id: str | None
    ledger_transaction_id: str
    idempotency_key: str
    amount_minor: int
    currency: str
    bank_code: str
    account_number: str
    beneficiary_name: str
    provider: str
    provider_transfer_code: str | None
    provider_reference: str | None
    status: PayoutStatus
    attempt_count: int
    max_attempts: int
    next_retry_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class InflowResponse(BaseModel):
    idempotent_replay: bool
    inflow_transaction_id: str
    reference: str
    gross_amount_minor: int
    wallet_balance_after_minor: int
    split_execution: SplitExecutionResponse | None
    payouts: list[PayoutTransferResponse] = []


class PayCycleUpsertRequest(BaseModel):
    frequency: PayCycleFrequency = PayCycleFrequency.MONTHLY
    day_of_month: int | None = Field(default=25, ge=1, le=28)
    day_of_week: int | None = Field(default=None, ge=0, le=6)
    cron_expression: str | None = Field(default=None, max_length=64, examples=["0 9 25 * *"])
    expected_salary_minor: int = Field(..., gt=0, examples=[60000000])
    auto_execute_from_wallet: bool = Field(default=False)
    reminder_days_before: int = Field(default=2, ge=0, le=14)
    is_active: bool = Field(default=True)

    @model_validator(mode="after")
    def validate_schedule_fields(self) -> "PayCycleUpsertRequest":
        if self.frequency == PayCycleFrequency.MONTHLY and self.day_of_month is None:
            raise ValueError("MONTHLY pay cycle requires 'day_of_month'")
        if self.frequency == PayCycleFrequency.BIWEEKLY and self.day_of_week is None:
            raise ValueError("BIWEEKLY pay cycle requires 'day_of_week' (0=Monday .. 6=Sunday)")
        if self.frequency == PayCycleFrequency.CUSTOM_CRON and not self.cron_expression:
            raise ValueError("CUSTOM_CRON pay cycle requires 'cron_expression'")
        return self


class PayCycleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    frequency: PayCycleFrequency
    day_of_month: int | None
    day_of_week: int | None
    cron_expression: str | None
    expected_salary_minor: int
    auto_execute_from_wallet: bool
    reminder_days_before: int
    is_active: bool
    next_run_at: datetime
    last_run_at: datetime | None
    last_reminder_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    notification_type: NotificationType
    title: str
    message: str
    is_read: bool
    created_at: datetime
