# PaySplit — Automated Salary Routing Engine

PaySplit is a fintech backend API and execution engine that automatically routes a user's incoming salary across internal savings vaults and external beneficiary bank accounts according to priority-ordered user rules.

- **Live API:** https://paysplit-api-8ej6.onrender.com
- **Swagger UI (`/docs`):** https://paysplit-api-8ej6.onrender.com/docs
- **ReDoc (`/redoc`):** https://paysplit-api-8ej6.onrender.com/redoc
- **Health Check:** https://paysplit-api-8ej6.onrender.com/health

## Overview of Approach

PaySplit is designed around five core engineering principles for reliable financial automation (see [TOOL_CHOICE.md](TOOL_CHOICE.md) for deep-dive architectural rationale and trade-offs):

1. **Exact Integer Money & Immutable Double-Entry Ledger:** All monetary balances and amounts are stored in minor units (`BigInteger`, e.g., Nigerian Kobo where `600,000 NGN = 60,000,000` kobo)—never floating-point numbers. Every deposit, vault transfer, external payout, and reversal creates balanced `DEBIT` and `CREDIT` lines in `ledger_entries` under an idempotent `transactions` header (`SUM(DEBIT) == SUM(CREDIT)`).
2. **Deterministic, Priority-Ordered Split Engine:** Split calculation is isolated in a pure function (`calculate_split_allocations`) using `Decimal(..., rounding=ROUND_DOWN)` for percentage rules. Rules run in user-defined priority order and handle salary shortfalls gracefully via configurable policies (`SKIP_AND_CONTINUE`, `PARTIAL_FILL`, `STOP_ON_SHORTFALL`), always leaving unallocated funds safely in the user's main wallet.
3. **KYC-Gated Virtual Accounts:** Users register and verify identity (BVN/NIN/Passport) before activating live split rules. Verification provisions a dedicated inbound virtual bank account per user to receive employer salary transfers.
4. **Adapter-Based Payment Integration & Idempotent Webhooks:** `PaymentGatewayAdapter` decouples core routing logic from the payment provider, defaulting to `MockPaystackAdapter` for offline sandbox testing while supporting `PaystackPaymentAdapter` when live/test keys are configured. Incoming webhooks verify HMAC-SHA512 signatures over the raw request payload and deduplicate replays via idempotency keys.
5. **Single-Host Scheduling & Self-Healing Payout Retries:** `APScheduler` backed by a SQLAlchemy job store checks upcoming pay-cycle reminders (`MONTHLY`, `BIWEEKLY`, `CUSTOM_CRON`), runs optional wallet-funded standing splits, and retries failed external payouts with exponential backoff—automatically posting a ledger reversal back to the main wallet if retries are exhausted.

## Key Capabilities

- **Auth & KYC Onboarding:** JWT authentication (access + rotating refresh tokens, bcrypt hashing, rate limiting) and BVN/NIN verification that provisions a dedicated virtual bank account per verified user.
- **Immutable Double-Entry Ledger:** Every kobo/cent movement records balanced `DEBIT` and `CREDIT` lines in `ledger_entries` under an idempotent `transactions` header. All amounts are stored as `BigInteger` minor units (never floats).
- **Priority Split Rules Engine:** Supports `PERCENTAGE` and `FIXED` rules targeting `SAVINGS_VAULT` sub-accounts or `EXTERNAL_BANK` transfers, with 100% percentage cap validation and configurable insufficient-funds policies (`SKIP_AND_CONTINUE`, `PARTIAL_FILL`, `STOP_ON_SHORTFALL`).
- **Webhook & Sandbox Inflows:** HMAC-SHA512 verified `POST /webhooks/salary-inflow` plus `POST /dev/simulate-inflow` backed by a swappable `PaymentGatewayAdapter` (`MockPaystackAdapter` / `PaystackPaymentAdapter`).
- **Pay Cycle Scheduling & Retry Worker:** `APScheduler` backed by a SQLAlchemy job store checks upcoming pay-cycle reminders, runs optional wallet-funded standing splits, and retries failed external payouts with exponential backoff and automatic ledger reversal on exhaustion.

## Architecture

```mermaid
flowchart TD
    Employer["Employer Payroll / Bank"] -->|"Deposit to Dedicated Virtual Account"| Gateway["Payment Gateway (Paystack / Mock)"]
    Gateway -->|"POST /webhooks/salary-inflow (HMAC-SHA512)"| API["FastAPI Application"]
    Dev["Developer / Demo Client"] -->|"POST /dev/simulate-inflow"| API

    API --> Inflow["InflowService"]
    Inflow -->|"1. Credit Main Wallet (Idempotent)"| Ledger["Double-Entry Ledger Service"]
    Inflow -->|"2. Plan Priority Allocations"| Engine["Split Rules Engine"]

    Engine -->|"Internal Savings Deposit"| Ledger
    Engine -->|"External Transfer Settlement"| Ledger
    Engine -->|"Dispatch Payout"| Gateway

    Worker["APScheduler Worker"] -->|"Pay Cycle Reminders & Standing Splits"| Engine
    Worker -->|"Exponential Backoff Retries / Reversals"| Gateway
    Worker -->|"Reversal Entries"| Ledger

    Ledger --> DB[("PostgreSQL / SQLite")]
    Worker --> DB
```

## Project Structure

```text
paysplit/
├── alembic/                    # Alembic migrations & environment
├── app/
│   ├── api/
│   │   ├── deps.py             # JWT auth & KYC dependencies
│   │   └── routes/             # Auth, KYC, Ledger, Splits, Pay Cycles, Webhooks
│   ├── core/                   # Config, async DB engine, security, exceptions
│   ├── models/                 # SQLAlchemy 2.0 ORM models & enums
│   ├── schemas/                # Pydantic v2 request/response schemas
│   ├── services/               # Ledger, Split Engine, Inflow, PayCycle, Gateway Adapter
│   ├── workers/                # APScheduler persistent background jobs
│   └── main.py                 # FastAPI app factory & lifespan
├── tests/                      # Unit & integration pytest suite
├── seed.py                     # Realistic 600,000 NGN demo user & rules seeder
├── postman_collection.json     # Ready-to-import Postman collection
├── openapi.json                # Exported OpenAPI 3.1 specification
├── CURL_EXAMPLES.md            # Sequential cURL commands for all endpoints
├── TOOL_CHOICE.md              # Architecture & technology trade-offs write-up
├── Dockerfile
├── docker-compose.yml
├── Procfile
├── render.yaml
├── railway.json
└── requirements.txt
```

## How to Run & Try the Demo

### Option 1: Local Setup (SQLite Quickstart)

1. **Clone the repository and enter the directory:**
   ```bash
   git clone https://github.com/ahmadtech223/paysplit.git
   cd paysplit
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   By default, `.env.example` uses `sqlite+aiosqlite:///./paysplit.db` and `PAYMENT_MODE=mock` so you can run immediately with zero external dependencies.

4. **Run database migrations & seed demo data:**
   ```bash
   alembic upgrade head
   python seed.py
   ```
   This seeds `ada.okafor@paysplit.dev` (password: `PaySplitDemo123!`) earning `600,000 NGN` (`60,000,000` kobo) monthly with:
   - `10%` -> Emergency Fund vault
   - `100,000 NGN` -> Mother (external bank)
   - `50,000 NGN` -> Brother (external bank)
   - `200,000 NGN` -> House Savings vault

5. **Start the API server:**
   ```bash
   uvicorn app.main:app --reload
   ```
   - Swagger UI: http://localhost:8000/docs
   - ReDoc: http://localhost:8000/redoc
   - OpenAPI JSON: http://localhost:8000/openapi.json

6. **Simulate a salary deposit (with the seeded user):**
   - Log in at `POST /api/v1/auth/login` with `ada.okafor@paysplit.dev` / `PaySplitDemo123!`.
   - Call `POST /dev/simulate-inflow` with `{"amount_minor": 60000000}` (`600,000 NGN`).
   - Inspect resulting balances at `GET /api/v1/ledger/accounts` (`190,000 NGN` Main Wallet, `60,000 NGN` Emergency Fund, `200,000 NGN` House Savings, plus `100,000 NGN` and `50,000 NGN` external payouts).
   - See [CURL_EXAMPLES.md](CURL_EXAMPLES.md) or import [postman_collection.json](postman_collection.json) for every endpoint in sequence.

### Option 2: Docker Compose Setup (API + PostgreSQL)

```bash
docker compose up --build
```
Then seed inside the running container:
```bash
docker compose exec api python seed.py
```

## Running Tests

```bash
pytest -v
```


### Password reset

- `POST /api/v1/auth/forgot-password` accepts an email address and creates a random, single-use reset token valid for 15 minutes (configurable).
- `POST /api/v1/auth/reset-password` accepts the token and a new password (minimum 8 characters).
- Only a SHA-256 hash of the reset token is stored. A successful reset consumes the token and revokes the user's existing refresh sessions.
- For local development/testing only, set `EXPOSE_PASSWORD_RESET_TOKEN=true` to include the token in the forgot-password response. The API forcibly suppresses this response field when `APP_ENV=production`.
- **Production limitation:** because no email/SMS delivery or other proof-of-ownership channel is configured, a production user cannot receive the reset token through this flow. Do not enable token exposure in production; integrate a trusted delivery channel or use an authenticated/admin-assisted password recovery process first.

## Environment Variables (`.env.example`)

| Variable | Description | Default |
|---|---|---|
| `DATABASE_URL` | Async Postgres (`postgresql+asyncpg://...`) or SQLite URL | `sqlite+aiosqlite:///./paysplit.db` |
| `JWT_SECRET_KEY` | Secret key for signing JWT access/refresh tokens | Dev placeholder (override in prod) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access token TTL in minutes | `30` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh token TTL in days | `7` |
| `PAYMENT_MODE` | `mock` (sandbox simulator) or `paystack` | `mock` |
| `PAYSTACK_SECRET_KEY` | Paystack secret key when `PAYMENT_MODE=paystack` | `sk_test_mock_key` |
| `PAYSTACK_WEBHOOK_SECRET` | Secret used to verify `x-paystack-signature` HMAC-SHA512 | `whsec_test_mock_secret` |
| `SCHEDULER_ENABLED` | Enable APScheduler background worker | `true` |
| `PAY_CYCLE_CHECK_INTERVAL_SECONDS` | Interval for pay-cycle reminder/execution checks | `60` |
| `PAYOUT_RETRY_INTERVAL_SECONDS` | Interval for failed payout retry sweeps | `30` |
| `PAYOUT_MAX_RETRIES` | Max payout attempts before automatic ledger reversal | `3` |
| `PAYOUT_RETRY_BASE_SECONDS` | Exponential backoff base delay in seconds | `60` |

## Deployment (Render Free Tier / Railway / Koyeb)

### Deploy to Render (Free Tier via `render.yaml`)

1. Open the Render Blueprint deploy URL for this repository:
   https://dashboard.render.com/blueprint/new?repo=https://github.com/ahmadtech223/paysplit
2. Sign in to Render with GitHub, select the `ahmadtech223/paysplit` repository (`main` branch), and click **Apply**.
3. Render automatically provisions:
   - **`paysplit-api`** (`plan: free`, Docker runtime using [Dockerfile](Dockerfile), health check `/health`, auto-generated `JWT_SECRET_KEY` and `PAYSTACK_WEBHOOK_SECRET`, and `alembic upgrade head` on startup).
   - **`paysplit-db`** (`plan: free` managed PostgreSQL wired to `DATABASE_URL`).
   *(If deploying with Render's native Python runtime instead of Docker, [Procfile](Procfile) provides the `web:` start command automatically.)*
4. *(Optional)* Seed the demo user once deployed by running `python seed.py` in Render's Web Service Shell.

### Live API URL

Deployed live on Render Free Tier via [render.yaml](render.yaml):

- **Live Base URL:** https://paysplit-api-8ej6.onrender.com
- **Swagger UI:** https://paysplit-api-8ej6.onrender.com/docs
- **ReDoc:** https://paysplit-api-8ej6.onrender.com/redoc
- **OpenAPI JSON:** https://paysplit-api-8ej6.onrender.com/openapi.json
- **Health Check:** https://paysplit-api-8ej6.onrender.com/health

> Note: Render free-tier instances spin down after inactivity, so the first request after idle may take ~30–50 seconds to cold-start.

### Other Platforms
- **Railway:** [railway.json](railway.json) configures Dockerfile build, `/health` readiness checks, and automatic restarts. Add a PostgreSQL plugin in Railway and set `JWT_SECRET_KEY` and `PAYSTACK_WEBHOOK_SECRET`.
