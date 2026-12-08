from dataclasses import dataclass
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.exceptions import LedgerInvariantError, NotFoundError, ValidationDomainError
from app.models.enums import (
    AccountType,
    EntryType,
    NormalBalance,
    TransactionStatus,
    TransactionType,
)
from app.models.ledger import Account, LedgerEntry, Transaction


@dataclass(frozen=True)
class LedgerLineInput:
    account_id: str
    entry_type: EntryType
    amount_minor: int
    currency: str = "NGN"


class LedgerService:
    """Immutable double-entry accounting ledger service."""

    SYSTEM_ACCOUNTS = (
        (AccountType.SYSTEM_CLEARING, NormalBalance.DEBIT, "System Inbound Clearing"),
        (AccountType.EXTERNAL_SETTLEMENT, NormalBalance.CREDIT, "External Payout Settlement"),
        (AccountType.FEE_REVENUE, NormalBalance.CREDIT, "Platform Fee Revenue"),
    )

    @classmethod
    async def ensure_system_accounts(cls, db: AsyncSession, currency: str = "NGN") -> dict[AccountType, Account]:
        """Ensure global clearing, settlement, and fee revenue accounts exist."""
        result = await db.execute(
            select(Account).where(Account.user_id.is_(None), Account.currency == currency)
        )
        existing = {acc.account_type: acc for acc in result.scalars().all()}

        for acc_type, normal_side, name in cls.SYSTEM_ACCOUNTS:
            if acc_type not in existing:
                acc = Account(
                    user_id=None,
                    account_type=acc_type,
                    normal_balance=normal_side,
                    name=name,
                    currency=currency,
                    balance_minor=0,
                )
                db.add(acc)
                existing[acc_type] = acc

        await db.flush()
        return existing

    @staticmethod
    async def get_or_create_user_main_wallet(
        db: AsyncSession, user_id: str, currency: str = "NGN"
    ) -> Account:
        """Fetch or provision the user's primary NGN salary wallet account."""
        result = await db.execute(
            select(Account).where(
                Account.user_id == user_id,
                Account.account_type == AccountType.USER_MAIN_WALLET,
                Account.currency == currency,
            )
        )
        wallet = result.scalar_one_or_none()
        if wallet is None:
            wallet = Account(
                user_id=user_id,
                account_type=AccountType.USER_MAIN_WALLET,
                normal_balance=NormalBalance.CREDIT,
                name="Main Salary Wallet",
                currency=currency,
                balance_minor=0,
            )
            db.add(wallet)
            await db.flush()
        return wallet

    @staticmethod
    async def create_savings_vault(
        db: AsyncSession,
        *,
        user_id: str,
        name: str,
        is_locked: bool = False,
        vault_goal_minor: int | None = None,
        lock_until: datetime | None = None,
        currency: str = "NGN",
    ) -> Account:
        """Create an internal savings vault sub-account for a user."""
        vault = Account(
            user_id=user_id,
            account_type=AccountType.SAVINGS_VAULT,
            normal_balance=NormalBalance.CREDIT,
            name=name,
            currency=currency,
            balance_minor=0,
            is_locked=is_locked,
            vault_goal_minor=vault_goal_minor,
            lock_until=lock_until,
        )
        db.add(vault)
        await db.flush()
        return vault

    @staticmethod
    async def list_user_accounts(db: AsyncSession, user_id: str) -> list[Account]:
        result = await db.execute(
            select(Account)
            .where(Account.user_id == user_id)
            .order_by(Account.account_type.asc(), Account.created_at.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_user_account(db: AsyncSession, user_id: str, account_id: str) -> Account:
        result = await db.execute(
            select(Account).where(Account.id == account_id, Account.user_id == user_id)
        )
        account = result.scalar_one_or_none()
        if account is None:
            raise NotFoundError("Account not found")
        return account

    @staticmethod
    async def post_transaction(
        db: AsyncSession,
        *,
        idempotency_key: str,
        tx_type: TransactionType,
        reference: str,
        description: str,
        lines: list[LedgerLineInput],
        user_id: str | None = None,
        metadata: dict | None = None,
    ) -> tuple[Transaction, bool]:
        """Atomically post a balanced double-entry transaction.

        Returns (transaction, is_idempotent_replay).
        """
        existing_res = await db.execute(
            select(Transaction)
            .options(selectinload(Transaction.entries))
            .where(Transaction.idempotency_key == idempotency_key)
        )
        existing_tx = existing_res.scalar_one_or_none()
        if existing_tx is not None:
            return existing_tx, True

        if len(lines) < 2:
            raise LedgerInvariantError("A double-entry transaction requires at least two ledger lines")

        debit_total = 0
        credit_total = 0
        currencies: set[str] = set()
        for line in lines:
            if line.amount_minor <= 0:
                raise LedgerInvariantError("Ledger entry amount must be strictly positive")
            currencies.add(line.currency)
            if line.entry_type == EntryType.DEBIT:
                debit_total += line.amount_minor
            else:
                credit_total += line.amount_minor

        if len(currencies) != 1:
            raise LedgerInvariantError("Cross-currency lines within a single transaction are not supported")

        if debit_total != credit_total:
            raise LedgerInvariantError(
                f"Unbalanced transaction: DEBIT={debit_total} != CREDIT={credit_total}"
            )

        account_ids = sorted({line.account_id for line in lines})
        stmt = select(Account).where(Account.id.in_(account_ids))
        if db.bind and db.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()

        acc_res = await db.execute(stmt)
        accounts_by_id = {acc.id: acc for acc in acc_res.scalars().all()}
        if len(accounts_by_id) != len(account_ids):
            missing = set(account_ids) - set(accounts_by_id.keys())
            raise NotFoundError(f"Ledger account(s) not found: {', '.join(sorted(missing))}")

        tx = Transaction(
            idempotency_key=idempotency_key,
            user_id=user_id,
            tx_type=tx_type,
            status=TransactionStatus.POSTED,
            reference=reference,
            description=description,
            metadata_json=metadata,
        )
        db.add(tx)
        await db.flush()

        for line in lines:
            account = accounts_by_id[line.account_id]
            if account.normal_balance == NormalBalance.CREDIT:
                delta = line.amount_minor if line.entry_type == EntryType.CREDIT else -line.amount_minor
            else:
                delta = line.amount_minor if line.entry_type == EntryType.DEBIT else -line.amount_minor

            new_balance = account.balance_minor + delta
            if account.account_type in (AccountType.USER_MAIN_WALLET, AccountType.SAVINGS_VAULT) and new_balance < 0:
                raise ValidationDomainError(
                    f"Insufficient balance in account '{account.name}' ({account.id})"
                )

            account.balance_minor = new_balance
            entry = LedgerEntry(
                transaction_id=tx.id,
                account_id=account.id,
                entry_type=line.entry_type,
                amount_minor=line.amount_minor,
                currency=line.currency,
                balance_after_minor=new_balance,
            )
            db.add(entry)

        await db.flush()
        await db.refresh(tx, attribute_names=["entries"])
        return tx, False

    @classmethod
    async def reverse_transaction(
        cls,
        db: AsyncSession,
        *,
        original_tx_id: str,
        idempotency_key: str,
        reason: str,
    ) -> tuple[Transaction, bool]:
        """Post an exact reversing transaction for an existing posted transaction."""
        res = await db.execute(
            select(Transaction)
            .options(selectinload(Transaction.entries))
            .where(Transaction.id == original_tx_id)
        )
        orig = res.scalar_one_or_none()
        if orig is None:
            raise NotFoundError("Original transaction not found")

        mirror_lines = [
            LedgerLineInput(
                account_id=entry.account_id,
                entry_type=EntryType.CREDIT if entry.entry_type == EntryType.DEBIT else EntryType.DEBIT,
                amount_minor=entry.amount_minor,
                currency=entry.currency,
            )
            for entry in orig.entries
        ]
        rev_tx, replayed = await cls.post_transaction(
            db,
            idempotency_key=idempotency_key,
            tx_type=TransactionType.REVERSAL,
            reference=f"REV-{orig.reference}",
            description=f"Reversal of {orig.reference}: {reason}",
            lines=mirror_lines,
            user_id=orig.user_id,
            metadata={"reversed_transaction_id": orig.id, "reason": reason},
        )
        if not replayed:
            orig.status = TransactionStatus.REVERSED
            await db.flush()
        return rev_tx, replayed

    @staticmethod
    async def list_user_transactions(
        db: AsyncSession, user_id: str, limit: int = 50, offset: int = 0
    ) -> list[Transaction]:
        result = await db.execute(
            select(Transaction)
            .options(selectinload(Transaction.entries))
            .where(Transaction.user_id == user_id)
            .order_by(Transaction.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_account_entries(
        db: AsyncSession, user_id: str, account_id: str, limit: int = 100
    ) -> list[LedgerEntry]:
        await LedgerService.get_user_account(db, user_id, account_id)
        result = await db.execute(
            select(LedgerEntry)
            .where(LedgerEntry.account_id == account_id)
            .order_by(LedgerEntry.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())
