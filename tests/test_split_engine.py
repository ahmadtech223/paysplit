from datetime import datetime, timezone
from decimal import Decimal
from app.models.enums import (
    DestinationType,
    InsufficientFundsPolicy,
    RuleType,
    SplitExecutionStatus,
    SplitItemStatus,
)
from app.models.split import SplitRule
from app.services.split_service import calculate_split_allocations


def _make_rule(
    *,
    name: str,
    rule_type: RuleType,
    priority: int,
    percentage: str | None = None,
    fixed_amount_minor: int | None = None,
    is_active: bool = True,
) -> SplitRule:
    return SplitRule(
        id=f"rule-{priority}-{name}",
        profile_id="profile-1",
        user_id="user-1",
        name=name,
        rule_type=rule_type,
        destination_type=DestinationType.SAVINGS_VAULT,
        percentage=Decimal(percentage) if percentage is not None else None,
        fixed_amount_minor=fixed_amount_minor,
        priority=priority,
        is_active=is_active,
        vault_account_id="vault-1",
        created_at=datetime.now(timezone.utc),
    )


def test_exact_600k_salary_split_math():
    """600,000 NGN split across 10% Emergency, 100k Mother, 50k Brother, 200k House Savings."""
    rules = [
        _make_rule(name="House Savings", rule_type=RuleType.FIXED, priority=4, fixed_amount_minor=20_000_000),
        _make_rule(name="Mother", rule_type=RuleType.FIXED, priority=2, fixed_amount_minor=10_000_000),
        _make_rule(name="Emergency Fund", rule_type=RuleType.PERCENTAGE, priority=1, percentage="10.00"),
        _make_rule(name="Brother", rule_type=RuleType.FIXED, priority=3, fixed_amount_minor=5_000_000),
    ]
    plan = calculate_split_allocations(
        gross_amount_minor=60_000_000,
        available_balance_minor=60_000_000,
        rules=rules,
        policy=InsufficientFundsPolicy.SKIP_AND_CONTINUE,
    )

    assert plan.status == SplitExecutionStatus.COMPLETED
    assert plan.allocated_amount_minor == 41_000_000  # 410,000 NGN
    assert plan.unallocated_remainder_minor == 19_000_000  # 190,000 NGN
    assert [i.rule.name for i in plan.items] == ["Emergency Fund", "Mother", "Brother", "House Savings"]
    assert [i.executed_amount_minor for i in plan.items] == [6_000_000, 10_000_000, 5_000_000, 20_000_000]


def test_percentage_rounding_down_prevents_over_allocation():
    """Odd minor-unit salaries use exact ROUND_DOWN integer kobo arithmetic."""
    rules = [
        _make_rule(name="A", rule_type=RuleType.PERCENTAGE, priority=1, percentage="33.33"),
        _make_rule(name="B", rule_type=RuleType.PERCENTAGE, priority=2, percentage="66.67"),
    ]
    plan = calculate_split_allocations(
        gross_amount_minor=101,
        available_balance_minor=101,
        rules=rules,
        policy=InsufficientFundsPolicy.SKIP_AND_CONTINUE,
    )
    assert plan.items[0].executed_amount_minor == 33
    assert plan.items[1].executed_amount_minor == 67
    assert plan.allocated_amount_minor == 100
    assert plan.unallocated_remainder_minor == 1


def test_insufficient_funds_skip_and_continue():
    """When priority 2 exceeds remaining funds, SKIP_AND_CONTINUE still funds smaller priority 3."""
    rules = [
        _make_rule(name="Emergency 10%", rule_type=RuleType.PERCENTAGE, priority=1, percentage="10.00"),
        _make_rule(name="Big Transfer", rule_type=RuleType.FIXED, priority=2, fixed_amount_minor=15_000_000),
        _make_rule(name="Small Transfer", rule_type=RuleType.FIXED, priority=3, fixed_amount_minor=5_000_000),
    ]
    # Salary = 100,000 NGN (10,000,000 kobo)
    # 10% = 1,000,000 -> remaining 9,000,000 -> 15M skipped -> 5M funded -> 4M left
    plan = calculate_split_allocations(
        gross_amount_minor=10_000_000,
        available_balance_minor=10_000_000,
        rules=rules,
        policy=InsufficientFundsPolicy.SKIP_AND_CONTINUE,
    )
    assert plan.status == SplitExecutionStatus.PARTIAL
    assert plan.items[0].status == SplitItemStatus.EXECUTED
    assert plan.items[1].status == SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert plan.items[1].executed_amount_minor == 0
    assert plan.items[2].status == SplitItemStatus.EXECUTED
    assert plan.items[2].executed_amount_minor == 5_000_000
    assert plan.unallocated_remainder_minor == 4_000_000


def test_insufficient_funds_partial_fill():
    """PARTIAL_FILL allocates remaining balance to the rule hitting shortfall."""
    rules = [
        _make_rule(name="Rent", rule_type=RuleType.FIXED, priority=1, fixed_amount_minor=12_000_000),
        _make_rule(name="Savings", rule_type=RuleType.FIXED, priority=2, fixed_amount_minor=2_000_000),
    ]
    plan = calculate_split_allocations(
        gross_amount_minor=10_000_000,
        available_balance_minor=10_000_000,
        rules=rules,
        policy=InsufficientFundsPolicy.PARTIAL_FILL,
    )
    assert plan.status == SplitExecutionStatus.PARTIAL
    assert plan.items[0].status == SplitItemStatus.PARTIAL
    assert plan.items[0].executed_amount_minor == 10_000_000
    assert plan.items[1].status == SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert plan.unallocated_remainder_minor == 0


def test_insufficient_funds_stop_on_shortfall():
    """STOP_ON_SHORTFALL halts lower rules even if a lower rule could fit."""
    rules = [
        _make_rule(name="Priority 1", rule_type=RuleType.FIXED, priority=1, fixed_amount_minor=4_000_000),
        _make_rule(name="Priority 2 Shortfall", rule_type=RuleType.FIXED, priority=2, fixed_amount_minor=8_000_000),
        _make_rule(name="Priority 3 Small", rule_type=RuleType.FIXED, priority=3, fixed_amount_minor=1_000_000),
    ]
    plan = calculate_split_allocations(
        gross_amount_minor=10_000_000,
        available_balance_minor=10_000_000,
        rules=rules,
        policy=InsufficientFundsPolicy.STOP_ON_SHORTFALL,
    )
    assert plan.status == SplitExecutionStatus.PARTIAL
    assert plan.items[0].executed_amount_minor == 4_000_000
    assert plan.items[1].status == SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert plan.items[2].status == SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS
    assert plan.unallocated_remainder_minor == 6_000_000


def test_paused_rules_are_excluded():
    rules = [
        _make_rule(name="Active", rule_type=RuleType.FIXED, priority=1, fixed_amount_minor=1_000_000, is_active=True),
        _make_rule(name="Paused", rule_type=RuleType.FIXED, priority=2, fixed_amount_minor=2_000_000, is_active=False),
    ]
    plan = calculate_split_allocations(
        gross_amount_minor=5_000_000,
        available_balance_minor=5_000_000,
        rules=rules,
        policy=InsufficientFundsPolicy.SKIP_AND_CONTINUE,
    )
    assert len(plan.items) == 1
    assert plan.allocated_amount_minor == 1_000_000
    assert plan.unallocated_remainder_minor == 4_000_000
