# PaySplit cURL Walkthrough

All monetary amounts in requests use **minor units** (`kobo` for NGN, where `100` kobo = `1.00` NGN; e.g., `600,000 NGN` = `60000000`).

Base URL: `http://localhost:8000`

---

## 1. Health Check

```bash
curl -s http://localhost:8000/health
```

## 2. Register & Authenticate

### Register a New User
```bash
curl -s -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{
    "email": "ada.okafor@example.com",
    "password": "StrongPass123!",
    "full_name": "Ada Okafor",
    "phone_number": "+2348012345678"
  }'
```

### Login (or use seeded demo user `ada.okafor@paysplit.dev` / `PaySplitDemo123!`)
```bash
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{
    "email": "ada.okafor@example.com",
    "password": "StrongPass123!"
  }'
```

Save `ACCESS_TOKEN` and `REFRESH_TOKEN` from the response:
```bash
export ACCESS_TOKEN="<access_token>"
export REFRESH_TOKEN="<refresh_token>"
```

### Refresh Tokens
```bash
curl -s -X POST http://localhost:8000/api/v1/auth/refresh \
  -H "Content-Type: application/json" \
  -d "{\"refresh_token\": \"$REFRESH_TOKEN\"}"
```

### Get Current User Profile
```bash
curl -s http://localhost:8000/api/v1/auth/me \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

---

## 3. KYC Verification & Virtual Account Provisioning

```bash
curl -s -X POST http://localhost:8000/api/v1/kyc/verify \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "id_type": "BVN",
    "id_number": "22334455667",
    "date_of_birth": "1994-05-14"
  }'
```

### Fetch Virtual Account
```bash
curl -s http://localhost:8000/api/v1/kyc/virtual-account \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

---

## 4. Savings Vaults & Ledger Accounts

### Create Savings Vaults
```bash
curl -s -X POST http://localhost:8000/api/v1/ledger/vaults \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Emergency Fund",
    "is_locked": false,
    "vault_goal_minor": 120000000
  }'
```
Save `VAULT_ID="<vault_id>"`.

### List Accounts (Main Wallet + Vaults)
```bash
curl -s http://localhost:8000/api/v1/ledger/accounts \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

---

## 5. Split Profile & Rules Engine

### Update Insufficient-Funds Policy
Supported policies: `SKIP_AND_CONTINUE`, `PARTIAL_FILL`, `STOP_ON_SHORTFALL`.
```bash
curl -s -X PUT http://localhost:8000/api/v1/splits/profile \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "insufficient_funds_policy": "SKIP_AND_CONTINUE",
    "is_active": true
  }'
```

### Create Percentage Rule (10% to Emergency Fund)
```bash
curl -s -X POST http://localhost:8000/api/v1/splits/rules \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{
    \"name\": \"Emergency Fund (10%)\",
    \"rule_type\": \"PERCENTAGE\",
    \"destination_type\": \"SAVINGS_VAULT\",
    \"percentage\": \"10.00\",
    \"priority\": 1,
    \"is_active\": true,
    \"vault_account_id\": \"$VAULT_ID\"
  }"
```

### Create Fixed External Bank Rule (100,000 NGN to Mother)
```bash
curl -s -X POST http://localhost:8000/api/v1/splits/rules \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Mother Monthly Allowance",
    "rule_type": "FIXED",
    "destination_type": "EXTERNAL_BANK",
    "fixed_amount_minor": 10000000,
    "priority": 2,
    "is_active": true,
    "bank_code": "058",
    "account_number": "0123456789",
    "beneficiary_name": "Mrs. Ngozi Okafor"
  }'
```

### List, Update, Pause, Resume, Reorder, Delete Rules
```bash
# List rules
curl -s http://localhost:8000/api/v1/splits/rules \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Get single rule
curl -s http://localhost:8000/api/v1/splits/rules/$RULE_ID \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Update rule
curl -s -X PATCH http://localhost:8000/api/v1/splits/rules/$RULE_ID \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "Emergency Reserve"}'

# Pause rule
curl -s -X POST http://localhost:8000/api/v1/splits/rules/$RULE_ID/pause \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Resume rule
curl -s -X POST http://localhost:8000/api/v1/splits/rules/$RULE_ID/resume \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Reorder rules
curl -s -X PUT http://localhost:8000/api/v1/splits/rules/reorder \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"orders\": [{\"rule_id\": \"$RULE_ID\", \"priority\": 1}]}"

# Delete rule
curl -s -X DELETE http://localhost:8000/api/v1/splits/rules/$RULE_ID \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

---

## 6. Pay Cycle Scheduling

```bash
curl -s -X PUT http://localhost:8000/api/v1/pay-cycles \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "frequency": "MONTHLY",
    "day_of_month": 25,
    "expected_salary_minor": 60000000,
    "auto_execute_from_wallet": false,
    "reminder_days_before": 2,
    "is_active": true
  }'

curl -s http://localhost:8000/api/v1/pay-cycles \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

---

## 7. Trigger Salary Inflow (Dev Simulator & Signed Webhook)

### Option A: Simulate Salary Deposit (`/dev/simulate-inflow`)
```bash
curl -s -X POST http://localhost:8000/dev/simulate-inflow \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "amount_minor": 60000000,
    "narration": "Monthly Salary Deposit"
  }'
```

### Option B: Signed Provider Webhook (`/webhooks/salary-inflow`)
Compute the HMAC-SHA512 signature of the exact JSON body using `PAYSTACK_WEBHOOK_SECRET`:
```bash
BODY='{"event":"charge.success","data":{"reference":"WH-SAL-202612","amount":60000000,"currency":"NGN","account_number":"'"$VIRTUAL_ACCOUNT_NUMBER"'","narration":"ACME Payroll"}}'
SIG=$(python -c "import hmac,hashlib,sys; print(hmac.new(b'whsec_test_mock_secret', sys.argv[1].encode(), hashlib.sha512).hexdigest())" "$BODY")

curl -s -X POST http://localhost:8000/webhooks/salary-inflow \
  -H "Content-Type: application/json" \
  -H "x-paystack-signature: $SIG" \
  -d "$BODY"
```

---

## 8. Inspect Executions, Payouts, Ledger, & Notifications

```bash
# Split executions
curl -s http://localhost:8000/api/v1/splits/executions \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# External payouts
curl -s http://localhost:8000/api/v1/splits/payouts \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Ledger transactions (with balanced DEBIT/CREDIT entries)
curl -s http://localhost:8000/api/v1/ledger/transactions \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Entries for a specific account
curl -s http://localhost:8000/api/v1/ledger/accounts/$ACCOUNT_ID/entries \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Trigger pay-cycle check & failed payout retries manually
curl -s -X POST http://localhost:8000/api/v1/pay-cycles/trigger-check \
  -H "Authorization: Bearer $ACCESS_TOKEN"

curl -s -X POST http://localhost:8000/api/v1/pay-cycles/retry-payouts \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Notifications
curl -s http://localhost:8000/api/v1/pay-cycles/notifications \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Logout
curl -s -X POST http://localhost:8000/api/v1/auth/logout \
  -H "Content-Type: application/json" \
  -d "{\"refresh_token\": \"$REFRESH_TOKEN\"}"
```
