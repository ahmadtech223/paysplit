from datetime import datetime, timedelta, timezone
import json
import pytest
from sqlalchemy import select
from app.core.security import compute_hmac_signature
from app.models.enums import PayoutStatus
from app.models.payment import PayCycle, PayoutTransfer
from app.services.pay_cycle_service import PayCycleService


@pytest.mark.asyncio
async def test_end_to_end_salary_inflow_and_webhook_idempotency(client):
    # 1. Register user
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "ada.e2e@example.com",
            "password": "StrongPassword123!",
            "full_name": "Ada Okafor",
            "phone_number": "+2348012345678",
        },
    )
    assert reg.status_code == 201
    auth_data = reg.json()
    access_token = auth_data["tokens"]["access_token"]
    refresh_token = auth_data["tokens"]["refresh_token"]
    assert auth_data["user"]["kyc_status"] == "UNVERIFIED"
    headers = {"Authorization": f"Bearer {access_token}"}

    # 2. Refresh token rotation works and old token cannot be reused
    ref_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert ref_resp.status_code == 200
    new_access = ref_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {new_access}"}

    reuse_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert reuse_resp.status_code == 401

    # 3. Create savings vaults
    v_emerg = (
        await client.post(
            "/api/v1/ledger/vaults",
            headers=headers,
            json={"name": "Emergency Fund", "is_locked": False, "vault_goal_minor": 120_000_000},
        )
    ).json()
    v_house = (
        await client.post(
            "/api/v1/ledger/vaults",
            headers=headers,
            json={"name": "House Savings", "is_locked": True, "vault_goal_minor": 500_000_000},
        )
    ).json()

    # 4. Creating an active split rule BEFORE KYC must be rejected (403)
    blocked = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Emergency 10%",
            "rule_type": "PERCENTAGE",
            "destination_type": "SAVINGS_VAULT",
            "percentage": "10.00",
            "priority": 1,
            "is_active": True,
            "vault_account_id": v_emerg["id"],
        },
    )
    assert blocked.status_code == 403

    # 5. Verify KYC -> provisions dedicated virtual account
    kyc_resp = await client.post(
        "/api/v1/kyc/verify",
        headers=headers,
        json={"id_type": "BVN", "id_number": "22334455667", "date_of_birth": "1994-05-14"},
    )
    assert kyc_resp.status_code == 200
    va_number = kyc_resp.json()["virtual_account"]["account_number"]
    assert kyc_resp.json()["kyc_status"] == "VERIFIED"

    # 6. Create the 4 split rules (600k scenario)
    r1 = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Emergency Fund",
            "rule_type": "PERCENTAGE",
            "destination_type": "SAVINGS_VAULT",
            "percentage": "10.00",
            "priority": 1,
            "is_active": True,
            "vault_account_id": v_emerg["id"],
        },
    )
    assert r1.status_code == 201

    r2 = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Mother",
            "rule_type": "FIXED",
            "destination_type": "EXTERNAL_BANK",
            "fixed_amount_minor": 10_000_000,
            "priority": 2,
            "is_active": True,
            "bank_code": "058",
            "account_number": "0123456789",
            "beneficiary_name": "Mrs. Okafor",
        },
    )
    assert r2.status_code == 201

    r3 = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Brother",
            "rule_type": "FIXED",
            "destination_type": "EXTERNAL_BANK",
            "fixed_amount_minor": 5_000_000,
            "priority": 3,
            "is_active": True,
            "bank_code": "011",
            "account_number": "3011223344",
            "beneficiary_name": "Chinedu Okafor",
        },
    )
    assert r3.status_code == 201

    r4 = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "House Savings",
            "rule_type": "FIXED",
            "destination_type": "SAVINGS_VAULT",
            "fixed_amount_minor": 20_000_000,
            "priority": 4,
            "is_active": True,
            "vault_account_id": v_house["id"],
        },
    )
    assert r4.status_code == 201

    # Percentage > 100% validation check
    bad_pct = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Too High",
            "rule_type": "PERCENTAGE",
            "destination_type": "SAVINGS_VAULT",
            "percentage": "95.00",
            "priority": 5,
            "is_active": True,
            "vault_account_id": v_emerg["id"],
        },
    )
    assert bad_pct.status_code == 422

    # 7. Simulate 600,000 NGN salary deposit
    sim = await client.post(
        "/dev/simulate-inflow",
        headers=headers,
        json={"amount_minor": 60_000_000, "reference": "SAL-DEC-001", "narration": "Dec Salary"},
    )
    assert sim.status_code == 200
    sim_data = sim.json()
    assert sim_data["idempotent_replay"] is False
    assert sim_data["wallet_balance_after_minor"] == 19_000_000
    assert sim_data["split_execution"]["allocated_amount_minor"] == 41_000_000
    assert len(sim_data["payouts"]) == 2
    assert all(p["status"] == "SUCCESS" for p in sim_data["payouts"])

    # 8. Verify accounts & double-entry ledger invariant on every transaction
    accounts = (await client.get("/api/v1/ledger/accounts", headers=headers)).json()
    by_name = {a["name"]: a for a in accounts}
    assert by_name["Main Salary Wallet"]["balance_minor"] == 19_000_000
    assert by_name["Emergency Fund"]["balance_minor"] == 6_000_000
    assert by_name["House Savings"]["balance_minor"] == 20_000_000

    txs = (await client.get("/api/v1/ledger/transactions", headers=headers)).json()
    assert len(txs) == 5  # 1 inflow + 4 splits
    for tx in txs:
        debits = sum(e["amount_minor"] for e in tx["entries"] if e["entry_type"] == "DEBIT")
        credits = sum(e["amount_minor"] for e in tx["entries"] if e["entry_type"] == "CREDIT")
        assert debits == credits and debits > 0

    # 9. Webhook with invalid HMAC must fail (401)
    wh_payload = {
        "event": "charge.success",
        "data": {
            "reference": "WH-SAL-JAN-001",
            "amount": 60_000_000,
            "currency": "NGN",
            "account_number": va_number,
            "narration": "Jan Salary",
        },
    }
    raw_bytes = json.dumps(wh_payload).encode("utf-8")
    bad_wh = await client.post(
        "/webhooks/salary-inflow",
        content=raw_bytes,
        headers={"Content-Type": "application/json", "x-paystack-signature": "invalid-sig"},
    )
    assert bad_wh.status_code == 401

    # 10. Valid HMAC webhook processes inflow, and duplicate replay is idempotent
    sig = compute_hmac_signature(raw_bytes, "whsec_test_mock_secret", algorithm="sha512")
    wh_ok = await client.post(
        "/webhooks/salary-inflow",
        content=raw_bytes,
        headers={"Content-Type": "application/json", "x-paystack-signature": sig},
    )
    assert wh_ok.status_code == 200
    assert wh_ok.json()["idempotent_replay"] is False
    assert wh_ok.json()["wallet_balance_after_minor"] == 38_000_000

    wh_dup = await client.post(
        "/webhooks/salary-inflow",
        content=raw_bytes,
        headers={"Content-Type": "application/json", "x-paystack-signature": sig},
    )
    assert wh_dup.status_code == 200
    assert wh_dup.json()["idempotent_replay"] is True
    assert wh_dup.json()["wallet_balance_after_minor"] == 38_000_000


@pytest.mark.asyncio
async def test_failed_payout_retries_and_auto_reversal(client, test_db):
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "retry@example.com",
            "password": "StrongPassword123!",
            "full_name": "Retry Tester",
        },
    )
    headers = {"Authorization": f"Bearer {reg.json()['tokens']['access_token']}"}
    await client.post(
        "/api/v1/kyc/verify",
        headers=headers,
        json={"id_type": "NIN", "id_number": "12345678901", "date_of_birth": "1992-01-10"},
    )

    # Account number ending with 9999 triggers deterministic mock transfer failure
    rule_resp = await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Failing Bank",
            "rule_type": "FIXED",
            "destination_type": "EXTERNAL_BANK",
            "fixed_amount_minor": 10_000_000,
            "priority": 1,
            "is_active": True,
            "bank_code": "058",
            "account_number": "0123459999",
            "beneficiary_name": "Broken Account",
        },
    )
    assert rule_resp.status_code == 201

    sim = await client.post(
        "/dev/simulate-inflow",
        headers=headers,
        json={"amount_minor": 15_000_000, "reference": "FAIL-PAYOUT-1"},
    )
    assert sim.status_code == 200
    assert sim.json()["wallet_balance_after_minor"] == 5_000_000
    assert sim.json()["payouts"][0]["status"] == "FAILED"
    payout_id = sim.json()["payouts"][0]["id"]

    # Fast-forward retries until max_attempts=3 exhausts and auto-reverses to Main Wallet
    async with test_db() as session:
        for _ in range(3):
            res = await session.execute(select(PayoutTransfer).where(PayoutTransfer.id == payout_id))
            payout = res.scalar_one()
            if payout.status == PayoutStatus.REVERSED:
                break
            payout.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await session.commit()
            await PayCycleService.retry_failed_payouts(session)

    payouts = (await client.get("/api/v1/splits/payouts", headers=headers)).json()
    assert payouts[0]["status"] == "REVERSED"

    # Main wallet must have full 15,000,000 kobo restored (5M remainder + 10M reversed)
    accounts = (await client.get("/api/v1/ledger/accounts", headers=headers)).json()
    wallet = next(a for a in accounts if a["account_type"] == "USER_MAIN_WALLET")
    assert wallet["balance_minor"] == 15_000_000


@pytest.mark.asyncio
async def test_pay_cycle_reminders_and_scheduled_wallet_execution(client, test_db):
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "cycle@example.com",
            "password": "StrongPassword123!",
            "full_name": "Cycle Tester",
        },
    )
    headers = {"Authorization": f"Bearer {reg.json()['tokens']['access_token']}"}
    await client.post(
        "/api/v1/kyc/verify",
        headers=headers,
        json={"id_type": "BVN", "id_number": "11223344556", "date_of_birth": "1990-08-20"},
    )
    vault = (
        await client.post(
            "/api/v1/ledger/vaults",
            headers=headers,
            json={"name": "Cycle Vault"},
        )
    ).json()

    # Configure pay cycle with auto_execute_from_wallet=True
    cyc_resp = await client.put(
        "/api/v1/pay-cycles",
        headers=headers,
        json={
            "frequency": "MONTHLY",
            "day_of_month": 25,
            "expected_salary_minor": 20_000_000,
            "auto_execute_from_wallet": True,
            "reminder_days_before": 2,
            "is_active": True,
        },
    )
    assert cyc_resp.status_code == 200

    # Fund wallet first (simulate inflow before rule exists so 20M sits in Main Wallet)
    await client.post(
        "/dev/simulate-inflow",
        headers=headers,
        json={"amount_minor": 20_000_000, "reference": "PRE-FUND-CYCLE"},
    )

    # Now add 50% rule to vault
    await client.post(
        "/api/v1/splits/rules",
        headers=headers,
        json={
            "name": "Half to Vault",
            "rule_type": "PERCENTAGE",
            "destination_type": "SAVINGS_VAULT",
            "percentage": "50.00",
            "priority": 1,
            "is_active": True,
            "vault_account_id": vault["id"],
        },
    )

    # 1. Trigger reminder check 1 day before next_run_at
    async with test_db() as session:
        cyc = (await session.execute(select(PayCycle))).scalar_one()
        cyc.next_run_at = datetime.now(timezone.utc) + timedelta(days=1)
        await session.commit()
        rem_summary = await PayCycleService.run_pay_cycle_checks(session)
        assert rem_summary["reminders_sent"] == 1
        assert rem_summary["cycles_executed"] == 0

    # 2. Trigger due cycle execution when next_run_at is in the past
    async with test_db() as session:
        cyc = (await session.execute(select(PayCycle))).scalar_one()
        cyc.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        await session.commit()
        exec_summary = await PayCycleService.run_pay_cycle_checks(session)
        assert exec_summary["cycles_executed"] == 1

    accounts = (await client.get("/api/v1/ledger/accounts", headers=headers)).json()
    by_name = {a["name"]: a for a in accounts}
    assert by_name["Main Salary Wallet"]["balance_minor"] == 10_000_000
    assert by_name["Cycle Vault"]["balance_minor"] == 10_000_000

    notifs = (await client.get("/api/v1/pay-cycles/notifications", headers=headers)).json()
    assert any(n["notification_type"] == "PAY_CYCLE_REMINDER" for n in notifs)
