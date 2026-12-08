from abc import ABC, abstractmethod
from dataclasses import dataclass
import hashlib
import uuid
import httpx
from app.core.config import get_settings
from app.core.security import verify_hmac_signature


@dataclass(frozen=True)
class VirtualAccountResult:
    account_number: str
    bank_name: str
    bank_code: str
    account_name: str
    provider: str
    provider_reference: str
    currency: str = "NGN"


@dataclass(frozen=True)
class TransferResult:
    success: bool
    status: str  # "SUCCESS" | "PENDING" | "FAILED"
    provider: str
    provider_reference: str | None = None
    provider_transfer_code: str | None = None
    error_message: str | None = None


class PaymentGatewayAdapter(ABC):
    """Abstract payment provider adapter supporting Paystack live/test and local sandbox mock."""

    @abstractmethod
    async def create_virtual_account(
        self, user_id: str, full_name: str, email: str
    ) -> VirtualAccountResult:
        """Provision a dedicated inbound virtual account for salary collection."""

    @abstractmethod
    async def initiate_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        bank_code: str,
        account_number: str,
        beneficiary_name: str,
        reference: str,
        reason: str,
    ) -> TransferResult:
        """Dispatch an external bank transfer to a beneficiary."""

    @abstractmethod
    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        """Verify incoming webhook HMAC signature."""


class MockPaystackAdapter(PaymentGatewayAdapter):
    """Deterministic sandbox adapter simulating Paystack virtual accounts and transfers."""

    # Class-level failure override map (reference prefix or account_number -> remaining failures)
    simulated_failures: dict[str, int] = {}

    def __init__(self, webhook_secret: str) -> None:
        self.webhook_secret = webhook_secret

    async def create_virtual_account(
        self, user_id: str, full_name: str, email: str
    ) -> VirtualAccountResult:
        digest = hashlib.sha256(f"{user_id}:{email}".encode("utf-8")).hexdigest()
        numeric_part = str(int(digest[:10], 16)).zfill(8)[-8:]
        account_number = f"90{numeric_part}"
        return VirtualAccountResult(
            account_number=account_number,
            bank_name="Wema Bank (PaySplit Sandbox)",
            bank_code="035",
            account_name=f"PAYSPLIT/{full_name.upper()[:40]}",
            provider="paystack_mock",
            provider_reference=f"DVA-{digest[:12].upper()}",
            currency="NGN",
        )

    async def initiate_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        bank_code: str,
        account_number: str,
        beneficiary_name: str,
        reference: str,
        reason: str,
    ) -> TransferResult:
        if account_number in self.simulated_failures and self.simulated_failures[account_number] > 0:
            self.simulated_failures[account_number] -= 1
            return TransferResult(
                success=False,
                status="FAILED",
                provider="paystack_mock",
                provider_reference=reference,
                error_message="Simulated transient upstream bank error",
            )

        if account_number.endswith("9999"):
            return TransferResult(
                success=False,
                status="FAILED",
                provider="paystack_mock",
                provider_reference=reference,
                error_message="Beneficiary bank unreachable (simulated 9999 failure account)",
            )

        return TransferResult(
            success=True,
            status="SUCCESS",
            provider="paystack_mock",
            provider_reference=reference,
            provider_transfer_code=f"TRF_MOCK_{uuid.uuid4().hex[:10].upper()}",
        )

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        return verify_hmac_signature(raw_body, signature, self.webhook_secret, algorithm="sha512")


class PaystackPaymentAdapter(PaymentGatewayAdapter):
    """Paystack REST API adapter using async HTTPX client."""

    def __init__(self, secret_key: str, webhook_secret: str, base_url: str) -> None:
        self.secret_key = secret_key
        self.webhook_secret = webhook_secret
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/json",
        }

    async def create_virtual_account(
        self, user_id: str, full_name: str, email: str
    ) -> VirtualAccountResult:
        first_name, *rest = full_name.strip().split(" ", 1)
        last_name = rest[0] if rest else "User"
        async with httpx.AsyncClient(timeout=15.0) as client:
            cust_resp = await client.post(
                f"{self.base_url}/customer",
                headers=self._headers(),
                json={"email": email, "first_name": first_name, "last_name": last_name},
            )
            cust_resp.raise_for_status()
            customer_code = cust_resp.json()["data"]["customer_code"]

            dva_resp = await client.post(
                f"{self.base_url}/dedicated_account",
                headers=self._headers(),
                json={"customer": customer_code, "preferred_bank": "wema-bank"},
            )
            dva_resp.raise_for_status()
            data = dva_resp.json()["data"]
            return VirtualAccountResult(
                account_number=data["account_number"],
                bank_name=data["bank"]["name"],
                bank_code=str(data["bank"].get("id", "035")),
                account_name=data["account_name"],
                provider="paystack",
                provider_reference=str(data["id"]),
                currency=data.get("currency", "NGN"),
            )

    async def initiate_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        bank_code: str,
        account_number: str,
        beneficiary_name: str,
        reference: str,
        reason: str,
    ) -> TransferResult:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                rec_resp = await client.post(
                    f"{self.base_url}/transferrecipient",
                    headers=self._headers(),
                    json={
                        "type": "nuban",
                        "name": beneficiary_name,
                        "account_number": account_number,
                        "bank_code": bank_code,
                        "currency": currency,
                    },
                )
                rec_resp.raise_for_status()
                recipient_code = rec_resp.json()["data"]["recipient_code"]

                tx_resp = await client.post(
                    f"{self.base_url}/transfer",
                    headers=self._headers(),
                    json={
                        "source": "balance",
                        "amount": amount_minor,
                        "recipient": recipient_code,
                        "reference": reference,
                        "reason": reason,
                        "currency": currency,
                    },
                )
                tx_resp.raise_for_status()
                data = tx_resp.json()["data"]
                status_map = {
                    "success": "SUCCESS",
                    "pending": "PENDING",
                    "otp": "PENDING",
                    "failed": "FAILED",
                    "reversed": "FAILED",
                }
                mapped = status_map.get(str(data.get("status", "pending")).lower(), "PENDING")
                return TransferResult(
                    success=mapped != "FAILED",
                    status=mapped,
                    provider="paystack",
                    provider_reference=data.get("reference", reference),
                    provider_transfer_code=data.get("transfer_code"),
                )
        except Exception as exc:
            return TransferResult(
                success=False,
                status="FAILED",
                provider="paystack",
                provider_reference=reference,
                error_message=str(exc),
            )

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        return verify_hmac_signature(raw_body, signature, self.webhook_secret, algorithm="sha512")


def get_payment_gateway() -> PaymentGatewayAdapter:
    """Return configured payment gateway adapter (mock sandbox by default)."""
    settings = get_settings()
    if settings.PAYMENT_MODE.lower() == "paystack" and not settings.PAYSTACK_SECRET_KEY.startswith("sk_test_mock"):
        return PaystackPaymentAdapter(
            secret_key=settings.PAYSTACK_SECRET_KEY,
            webhook_secret=settings.PAYSTACK_WEBHOOK_SECRET,
            base_url=settings.PAYSTACK_BASE_URL,
        )
    return MockPaystackAdapter(webhook_secret=settings.PAYSTACK_WEBHOOK_SECRET)
