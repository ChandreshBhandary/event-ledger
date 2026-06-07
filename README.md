# Event Ledger
Chandresh Bhandary's Event Ledger project for Charles Schwab Sr Manager position 2026-121738.
A distributed financial transaction processing system composed of two microservices, built with Python and FastAPI.

---

## Architecture

```
Browser / Client
      │
      │  POST /events
      │  GET  /events/{id}
      │  GET  /events?account=...
      │  GET  /health
      ▼
┌─────────────────────────┐
│   Event Gateway API     │   :8000
│   (public-facing)       │
│                         │
│  • Validates input      │
│  • Enforces idempotency │
│  • Stores event records │
│  • Circuit breaker ──── │──── POST /accounts/{id}/transactions
│  • Structured logging   │◄─── GET  /accounts/{id}/balance
│  • Trace propagation    │     GET  /accounts/{id}
└─────────────────────────┘     GET  /health
                                      │
                         ┌────────────▼────────────┐
                         │   Account Service       │   :8001
                         │   (internal only)       │
                         │                         │
                         │  • Manages balances     │
                         │  • Transaction history  │
                         │  • Out-of-order safe    │
                         └─────────────────────────┘
```

### Service Responsibilities

**Event Gateway** (`event-gateway/`) — Port 8000
- Entry point for all client requests
- Validates and persists every `EventCreate` payload into its own SQLite database
- Enforces idempotency: a duplicate `eventId` returns the original record (HTTP 200) without calling the Account Service a second time
- Forwards new events to the Account Service via its internal HTTP client, which is wrapped in a **circuit breaker** and **retry with exponential backoff**
- `GET /events/{id}` and `GET /events?account=...` serve directly from the Gateway's own database — they continue to work even when the Account Service is down

**Account Service** (`account-service/`) — Port 8001
- Internal-only service (not exposed to external clients)
- Maintains account records and individual transaction history in its own SQLite database
- Computes balances by summing all CREDITs minus all DEBITs — balance is always correct regardless of the order events were received
- Idempotent: re-submitting a transaction with the same `eventId` returns the original record without altering the balance

### Key Design Decisions

| Concern | Approach |
|---|---|
| Idempotency | Gateway checks `eventId` before persisting; Account Service checks again before applying |
| Out-of-order tolerance | Balance recomputed from all stored transactions each time — arrival order is irrelevant |
| Service isolation | Each service has its own SQLite database; no shared state |
| Resiliency | Circuit breaker (see below) |
| Observability | JSON structured logs with `trace_id`, `level`, `timestamp`, `service`; custom in-process metrics |
| Trace propagation | `X-Trace-Id` header generated at the Gateway and forwarded to the Account Service |

---

## Resiliency Pattern: Circuit Breaker

**Why circuit breaker?**

Pure retry strategies can make a struggling downstream service worse — each retry adds load during recovery. A circuit breaker adds a third state: **open**. Once the Account Service fails `cb_fail_max` (default: 5) consecutive times, the circuit opens. For `cb_reset_timeout` (default: 30) seconds, the Gateway immediately returns `503 Service Unavailable` without hitting the Account Service at all, giving it time to recover. After the timeout, one probe request is allowed through (half-open); if it succeeds, the circuit closes again.

This is paired with **retry + exponential backoff** (via `tenacity`) for transient errors *before* the circuit breaker counts a failure — handling brief network hiccups without tripping the breaker.

```
Client → Gateway → [tenacity retry: up to 2 attempts, 0.5–2s backoff]
                       ↓ still failing?
                   [pybreaker records failure]
                       ↓ fail_max reached?
                   Circuit OPENS → immediate 503 (no Account Service call)
                       ↓ reset_timeout expires
                   Circuit HALF-OPEN → one probe attempt
                       ↓ probe succeeds?
                   Circuit CLOSES → normal operation resumes
```

Configuration (environment variables, prefixed `GATEWAY_`):
- `GATEWAY_CB_FAIL_MAX` — failures before opening (default: `5`)
- `GATEWAY_CB_RESET_TIMEOUT` — seconds before half-open (default: `30`)
- `GATEWAY_RETRY_ATTEMPTS` — max retry attempts (default: `2`)
- `GATEWAY_ACCOUNT_SERVICE_TIMEOUT` — per-request timeout in seconds (default: `5.0`)

---

## Prerequisites

- **Docker + Docker Compose** (recommended), or
- **Python 3.12+** for manual setup

---

## Running with Docker Compose (recommended)

```bash
git clone <repo-url>
cd event-ledger

docker compose up --build
```

Services will be available at:
- Event Gateway: http://localhost:8000
- Account Service: http://localhost:8001 *(internal, but accessible locally for debugging)*

Health checks:
```bash
curl http://localhost:8000/health
curl http://localhost:8001/health
```

Stop and clean up:
```bash
docker compose down
```

---

## Running Manually (without Docker)

**Terminal 1 — Account Service:**
```bash
cd account-service
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8001
```

**Terminal 2 — Event Gateway:**
```bash
cd event-gateway
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
GATEWAY_ACCOUNT_SERVICE_URL=http://localhost:8001 uvicorn app.main:app --host 0.0.0.0 --port 8000
```

---

## Running the Tests

Install test dependencies (from the repo root):
```bash
pip install -r tests/requirements-test.txt
# Also install both service dependencies so imports resolve:
pip install -r event-gateway/requirements.txt
pip install -r account-service/requirements.txt
```

Run all tests:
```bash
pytest
```

Run a specific test file:
```bash
pytest tests/test_account_service.py   # Account Service unit tests
pytest tests/test_gateway.py           # Gateway unit + resiliency + trace tests
pytest tests/test_integration.py       # Full Gateway → Account Service integration
```

Run with verbose output:
```bash
pytest -v
```

### What the tests cover

| File | Covers |
|---|---|
| `test_account_service.py` | Balance computation, out-of-order tolerance, idempotency, validation, health check |
| `test_gateway.py` | Input validation, idempotency, event listing (chronological), graceful degradation (GET works when Account Service is down), circuit breaker behavior (opens after failures, metrics), trace ID propagation |
| `test_integration.py` | Full Gateway → Account Service flow: CREDIT, DEBIT, idempotency, out-of-order, health |

---

## Example API Usage

**Submit an event:**
```bash
curl -X POST http://localhost:8000/events \
  -H "Content-Type: application/json" \
  -H "X-Trace-Id: my-trace-123" \
  -d '{
    "eventId": "evt-001",
    "accountId": "acct-123",
    "type": "CREDIT",
    "amount": 150.00,
    "currency": "USD",
    "eventTimestamp": "2026-05-15T14:02:11Z",
    "metadata": { "source": "mainframe-batch", "batchId": "B-9042" }
  }'
```

**Retrieve an event:**
```bash
curl http://localhost:8000/events/evt-001
```

**List events for an account (chronological order):**
```bash
curl "http://localhost:8000/events?account=acct-123"
```

**Check account balance:**
```bash
curl http://localhost:8001/accounts/acct-123/balance
```

---

## Observability

**Structured logs** — both services emit JSON to stdout:
```json
{"timestamp": "2026-05-15T14:02:11", "level": "INFO", "service": "event-gateway",
 "message": "Event created and applied", "trace_id": "my-trace-123", "event_id": "evt-001"}
```

**Health endpoints** — include database status, circuit breaker state, and metrics:
```bash
curl http://localhost:8000/health
```
```json
{
  "service": "event-gateway",
  "status": "ok",
  "database": "ok",
  "circuit_breaker": { "name": "account-service", "state": "closed", "fail_count": 0 },
  "metrics": { "account_service_calls": 12, "account_service_errors": 0, "circuit_breaker_open_rejections": 0 }
}
```

**Distributed tracing** — OpenTelemetry SDK configured with a `ConsoleSpanExporter` (spans printed to stdout). To visualize traces, swap in an OTLP exporter pointed at Jaeger or Zipkin.

---

## Project Structure

```
event-ledger/
├── docker-compose.yml
├── pytest.ini
├── event-gateway/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py              # FastAPI app + lifespan
│       ├── api/
│       │   ├── events.py        # POST/GET /events
│       │   └── health.py        # GET /health
│       ├── core/
│       │   ├── config.py        # Settings (env-var driven)
│       │   └── telemetry.py     # Logging + OpenTelemetry setup
│       ├── db/database.py       # SQLAlchemy async engine
│       ├── models/event.py      # Event ORM model
│       ├── schemas/event.py     # Pydantic request/response schemas
│       └── services/
│           ├── event_service.py      # DB operations
│           └── account_client.py     # Circuit breaker + retry HTTP client
├── account-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py
│       ├── api/
│       │   ├── accounts.py      # POST transactions, GET balance/account
│       │   └── health.py
│       ├── core/
│       │   ├── config.py
│       │   └── telemetry.py
│       ├── db/database.py
│       ├── models/account.py    # Account + Transaction ORM models
│       ├── schemas/account.py
│       └── services/account_service.py   # Balance computation, idempotency
└── tests/
    ├── conftest.py              # Shared fixtures
    ├── requirements-test.txt
    ├── test_account_service.py  # Account Service unit tests
    ├── test_gateway.py          # Gateway unit + resiliency + tracing tests
    └── test_integration.py      # End-to-end integration tests
```
