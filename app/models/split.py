from datetime import datetime
from decimal import Decimal
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base
from app.models.enums import (
    DestinationType,
    InsufficientFundsPolicy,
    RuleType,
    SplitExecutionStatus,
    SplitItemStatus,
    TriggerSource,
)
from app.models.user import new_uuid, utcnow


class SplitProfile(Base):
    """User's salary split profile and insufficient-funds handling policy."""

    __tablename__ = "split_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    insufficient_funds_policy: Mapped[InsufficientFundsPolicy] = mapped_column(
        Enum(InsufficientFundsPolicy, native_enum=False, length=32),
        default=InsufficientFundsPolicy.SKIP_AND_CONTINUE,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped["User"] = relationship(back_populates="split_profile")
    rules: Mapped[list["SplitRule"]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="SplitRule.priority.asc()",
    )


class SplitRule(Base):
    """Individual salary routing rule (percentage or fixed) ordered by priority."""

    __tablename__ = "split_rules"
    __table_args__ = (
        CheckConstraint("priority >= 1", name="ck_split_rule_priority_ge_1"),
        CheckConstraint(
            "(percentage IS NULL) OR (percentage > 0 AND percentage <= 100)",
            name="ck_split_rule_percentage_range",
        ),
        CheckConstraint(
            "(fixed_amount_minor IS NULL) OR (fixed_amount_minor > 0)",
            name="ck_split_rule_fixed_positive",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    profile_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("split_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    rule_type: Mapped[RuleType] = mapped_column(
        Enum(RuleType, native_enum=False, length=24), nullable=False
    )
    destination_type: Mapped[DestinationType] = mapped_column(
        Enum(DestinationType, native_enum=False, length=32), nullable=False
    )
    percentage: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    fixed_amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Destination: Internal Savings Vault
    vault_account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )

    # Destination: External Beneficiary Bank Account
    bank_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    account_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    beneficiary_name: Mapped[str | None] = mapped_column(String(150), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    profile: Mapped["SplitProfile"] = relationship(back_populates="rules")


class SplitExecution(Base):
    """Audit record of a single salary split batch execution."""

    __tablename__ = "split_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(150), unique=True, index=True, nullable=False)
    inflow_transaction_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="RESTRICT"), unique=True, nullable=True
    )
    trigger_source: Mapped[TriggerSource] = mapped_column(
        Enum(TriggerSource, native_enum=False, length=32), nullable=False
    )
    gross_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allocated_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unallocated_remainder_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[SplitExecutionStatus] = mapped_column(
        Enum(SplitExecutionStatus, native_enum=False, length=24), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    items: Mapped[list["SplitExecutionItem"]] = relationship(
        back_populates="execution", cascade="all, delete-orphan"
    )


class SplitExecutionItem(Base):
    """Per-rule outcome within a split execution batch."""

    __tablename__ = "split_execution_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("split_executions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    rule_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("split_rules.id", ondelete="SET NULL"), nullable=True
    )
    rule_name: Mapped[str] = mapped_column(String(120), nullable=False)
    rule_type: Mapped[RuleType] = mapped_column(
        Enum(RuleType, native_enum=False, length=24), nullable=False
    )
    destination_type: Mapped[DestinationType] = mapped_column(
        Enum(DestinationType, native_enum=False, length=32), nullable=False
    )
    requested_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    executed_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[SplitItemStatus] = mapped_column(
        Enum(SplitItemStatus, native_enum=False, length=36), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ledger_transaction_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    execution: Mapped["SplitExecution"] = relationship(back_populates="items")
