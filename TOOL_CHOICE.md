# PaySplit — Architecture & Tool Choice Rationale

This document explains the technical decisions, data modeling choices, and architectural trade-offs behind PaySplit.

---

## 1. Web Framework & Language: Python 3.12 + FastAPI

**Choice:** FastAPI with Pydantic v2 and native `async`/`await`.

**Why:**
- **Strict boundary validation:** Financial payloads (amounts, percentages, BVN/NIN formats, rule combinations) are validated declaratively via Pydantic v2 models before hitting business logic.
- **Non-blocking I/O:** Salary inflows fan out to database transactions and outbound payment gateway HTTP calls (`httpx.AsyncClient`). Async endpoints handle concurrent webhooks without blocking worker threads.
- **Zero-effort OpenAPI:** FastAPI automatically generates `/openapi.json`, `/docs` (Swagger UI), and `/redoc` directly from typed schemas.

**Trade-off vs. Node.js/NestJS:** NestJS offers strong DI conventions, but Python's native `decimal.Decimal` and SQLAlchemy 2.0 async ORM make exact financial arithmetic and complex transactional ledger queries cleaner with less boilerplate.

---

## 2. Database & Double-Entry Ledger Design

**Choice:** PostgreSQL (production) + SQLAlchemy 2.0 Async + Alembic, with seamless SQLite (`aiosqlite`) fallback for local development and fast tests.

### Monetary Representation
- **All money values are stored as `BigInteger` minor units** (e.g., Nigerian Kobo where `600,000.00 NGN = 60,000,000` minor units).
- **Percentages are stored as `Numeric(5, 2)` (`Decimal`)** and multiplied using `Decimal(..., rounding=ROUND_DOWN)` before casting back to integer minor units.
- **Zero floating-point arithmetic:** `float` is never used anywhere in ledger or split calculations, eliminating IEEE-754 rounding drift.

### Immutable Double-Entry Ledger
The ledger consists of three core tables:
1. **`accounts`**: Chart of accounts covering system clearing (`SYSTEM_CLEARING`, `EXTERNAL_SETTLEMENT`, `FEE_REVENUE`) and user accounts (`USER_MAIN_WALLET`, `SAVINGS_VAULT`). Each account tracks its `normal_balance` (`DEBIT` or `CREDIT`) and materialized `balance_minor`.
2. **`transactions`**: Financial transaction headers keyed by a unique `idempotency_key` (e.g. `inflow:{user_id}:{reference}` or `split:{execution_key}:rule:{rule_id}`). Duplicate requests return the original transaction rather than re-posting.
3. **`ledger_entries`**: Append-only, immutable lines referencing `transaction_id` and `account_id` with `CheckConstraint("amount_minor > 0")`.

**Invariant:** `LedgerService.post_transaction` enforces `SUM(DEBIT) == SUM(CREDIT)` on every transaction and locks involved rows (`SELECT ... FOR UPDATE` on PostgreSQL) before computing `balance_after_minor`. Failed external payouts that exhaust retries are **never deleted**; instead, `LedgerService.reverse_transaction` posts an exact mirror `REVERSAL` transaction returning funds from `EXTERNAL_SETTLEMENT` to `USER_MAIN_WALLET`.

**Trade-off:** Updating a cached `balance_minor` column alongside append-only `ledger_entries` avoids `SUM()` full-table scans on reads while preserving a complete audit trail. The trade-off is requiring row-level locks during concurrent writes to the same wallet, which PostgreSQL handles efficiently with `FOR UPDATE`.

---

## 3. Split Rules Engine & Insufficient Funds Handling

**Choice:** Pure deterministic planner (`calculate_split_allocations`) decoupled from database/network side effects.

**Why:**
- Isolating the split math into a pure function guarantees identical behavior across webhook inflows, simulated inflows, scheduled standing cycles, and unit tests.
- Rules are sorted by `(priority ASC, created_at ASC)` and evaluated against remaining funds.
- **Configurable shortfall policies** (`SplitProfile.insufficient_funds_policy`):
  - `SKIP_AND_CONTINUE` (default): Skips a rule that exceeds remaining funds and continues evaluating smaller lower-priority rules.
  - `PARTIAL_FILL`: Allocates whatever remainder is left to the first rule that hits the shortfall, leaving `0` for subsequent rules.
  - `STOP_ON_SHORTFALL`: Halts allocation at the first shortfall, preserving the remainder safely in `USER_MAIN_WALLET`.

---

## 4. Payment Gateway Integration (Adapter Pattern)

**Choice:** Abstract `PaymentGatewayAdapter` with `MockPaystackAdapter` (default sandbox) and `PaystackPaymentAdapter` (live/test HTTPX client).

**Why:**
- Paystack is the natural fit for NGN virtual accounts (Dedicated Virtual Accounts / NUBAN) and NGN bank transfers, and its webhook model (`x-paystack-signature` HMAC-SHA512 over raw request bytes) is industry-standard.
- The `MockPaystackAdapter` enables 100% offline deterministic testing and demos without API keys—including deterministic failure triggers (beneficiary account numbers ending in `9999` or explicit transient failure counters) so retry and reversal flows are verifiable end-to-end.

**Trade-off:** A single-provider adapter keeps complexity low today; supporting Flutterwave or Stripe Connect later only requires adding another `PaymentGatewayAdapter` implementation.

---

## 5. Background Scheduling & Retries

**Choice:** `APScheduler` (`AsyncIOScheduler`) persisted with `SQLAlchemyJobStore` inside the same PostgreSQL/SQLite database.

**Why:**
- **Zero extra infrastructure:** Free-tier PaaS hosts (Render Free, Railway starter, Koyeb) penalize or charge separately for Redis + dedicated Celery worker dynos. Running `APScheduler` in-process with `SQLAlchemyJobStore` deploys as a single container while surviving restarts and avoiding duplicate cron registration (`replace_existing=True`, `max_instances=1`).
- **Exponential backoff + auto-reversal:** `PayCycleService.retry_failed_payouts` schedules retries at `base_seconds * 2^(attempt - 1)` and triggers an automatic ledger reversal once `max_attempts` is reached.

**Trade-off:** In-process APScheduler is ideal for single-instance or modest-scale deployments. When scaling horizontally to multiple API replicas behind a load balancer, the scheduler should either be extracted into a single dedicated worker process (setting `SCHEDULER_ENABLED=false` on web replicas) or migrated to Celery/Temporal/Cloud Scheduler.

---

## 6. Security & Authentication

- **Passwords:** `bcrypt` (cost factor 12) directly via the `bcrypt` library.
- **JWT:** Short-lived access tokens (30 min) + persisted, revocable, rotating refresh tokens (`refresh_tokens` table keyed by `jti`).
- **KYC Gate:** Unverified users (`kyc_status != VERIFIED`) cannot activate live split rules (`403 Forbidden`), ensuring compliance before automated external payouts occur.
- **Webhooks:** Raw request body verified against `x-paystack-signature` using constant-time `hmac.compare_digest` over HMAC-SHA512.
- **Rate Limiting:** `slowapi` limits authentication endpoints (`20/minute` by default) to mitigate credential stuffing.

---

## 7. Deployment Platform

**Choice:** **Render Free Tier** (`render.yaml` Blueprint) with Dockerized runtime (`Dockerfile`) + managed PostgreSQL (`paysplit-db`), alongside `docker-compose.yml` for local development and `Procfile` / `railway.json` for PaaS portability.

**Live Production URL:** https://paysplit-api-8ej6.onrender.com (Swagger UI: https://paysplit-api-8ej6.onrender.com/docs)

**Why Render Free Tier:**
- **Zero-cost full stack:** Render's free Blueprint provisions both a Docker web service and a managed PostgreSQL database from a single declarative `render.yaml` file, auto-generating `JWT_SECRET_KEY` and `PAYSTACK_WEBHOOK_SECRET`.
- **Consistent migrations & startup:** Containerizing `alembic upgrade head && uvicorn app.main:app` guarantees identical schema migrations and runtime behavior across local Docker Compose and Render.
- **URL normalization:** `Settings.derive_database_urls` automatically normalizes Render's `postgres://` / `postgresql://` connection string into both `postgresql+asyncpg://` (for FastAPI) and `postgresql+psycopg2://` (for Alembic and APScheduler's sync `SQLAlchemyJobStore`).

**Trade-offs vs. alternatives:**
- **Render vs. Railway / Fly.io:** Railway's free trial expires into usage-based billing, and Fly.io requires card verification for many regions; Render provides a predictable free web service + Blueprint IaC out of the box. The main trade-off on Render's free tier is cold-start latency (~30–50s after 15 minutes of inactivity) and single-instance execution, which pairs cleanly with our in-process `APScheduler` design.
