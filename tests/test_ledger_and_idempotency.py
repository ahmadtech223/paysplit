import pytest
from app.core.exceptions import LedgerInvariantError, ValidationDomainError
from app.models.enums import AccountType, EntryType, TransactionStatus, TransactionType
from app.services.auth_service import AuthService
from app.services.ledger_service import LedgerLineInput, LedgerService


@pytest.mark.asyncio
async def test_ledger_rejects_unbalanced_entries(db_session):
    sys_accounts = await LedgerService.ensure_system_accounts(db_session)
    user, _ = await AuthService.register_user(
        db_session,
        email="ledger1@example.com",
        password="StrongPassword123!",
        full_name="Ledger One",
    )
    wallet = await LedgerService.get_or_create_user_main_wallet(db_session, user.id)

    with pytest.raises(LedgerInvariantError):
        await LedgerService.post_transaction(
            db_session,
            idempotency_key="unbalanced-1",
            tx_type=TransactionType.SALARY_INFLOW,
            reference="REF-UNBAL-1",
            description="Unbalanced test",
            user_id=user.id,
            lines=[
                LedgerLineInput(
                    account_id=sys_accounts[AccountType.SYSTEM_CLEARING].id,
                    entry_type=EntryType.DEBIT,
                    amount_minor=10_000,
                ),
                LedgerLineInput(
                    account_id=wallet.id,
                    entry_type=EntryType.CREDIT,
                    amount_minor=9_999,
                ),
            ],
        )


@pytest.mark.asyncio
async def test_ledger_idempotency_prevents_double_credit_and_supports_reversal(db_session):
    sys_accounts = await LedgerService.ensure_system_accounts(db_session)
    user, _ = await AuthService.register_user(
        db_session,
        email="ledger2@example.com",
        password="StrongPassword123!",
        full_name="Ledger Two",
    )
    wallet = await LedgerService.get_or_create_user_main_wallet(db_session, user.id)

    lines = [
        LedgerLineInput(
            account_id=sys_accounts[AccountType.SYSTEM_CLEARING].id,
            entry_type=EntryType.DEBIT,
            amount_minor=500_000,
        ),
        LedgerLineInput(
            account_id=wallet.id,
            entry_type=EntryType.CREDIT,
            amount_minor=500_000,
        ),
    ]

    tx1, replayed1 = await LedgerService.post_transaction(
        db_session,
        idempotency_key="idem-credit-1",
        tx_type=TransactionType.SALARY_INFLOW,
        reference="REF-IDEM-1",
        description="First credit",
        user_id=user.id,
        lines=lines,
    )
    tx2, replayed2 = await LedgerService.post_transaction(
        db_session,
        idempotency_key="idem-credit-1",
        tx_type=TransactionType.SALARY_INFLOW,
        reference="REF-IDEM-1",
        description="Duplicate credit",
        user_id=user.id,
        lines=lines,
    )

    await db_session.refresh(wallet)
    assert replayed1 is False
    assert replayed2 is True
    assert tx1.id == tx2.id
    assert wallet.balance_minor == 500_000

    # Overdraft attempt must fail
    with pytest.raises(ValidationDomainError):
        await LedgerService.post_transaction(
            db_session,
            idempotency_key="overdraft-attempt",
            tx_type=TransactionType.EXTERNAL_TRANSFER,
            reference="REF-OVER-1",
            description="Too much",
            user_id=user.id,
            lines=[
                LedgerLineInput(account_id=wallet.id, entry_type=EntryType.DEBIT, amount_minor=600_000),
                LedgerLineInput(
                    account_id=sys_accounts[AccountType.EXTERNAL_SETTLEMENT].id,
                    entry_type=EntryType.CREDIT,
                    amount_minor=600_000,
                ),
            ],
        )

    # Reverse original transaction
    rev_tx, rev_replayed = await LedgerService.reverse_transaction(
        db_session,
        original_tx_id=tx1.id,
        idempotency_key="rev-idem-credit-1",
        reason="Test reversal",
    )
    await db_session.refresh(wallet)
    await db_session.refresh(tx1)
    assert rev_replayed is False
    assert rev_tx.tx_type == TransactionType.REVERSAL
    assert tx1.status == TransactionStatus.REVERSED
    assert wallet.balance_minor == 0
