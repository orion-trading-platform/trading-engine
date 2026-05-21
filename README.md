# Orion Trading Engine

FastAPI service that accepts simulated equity orders for the Orion paper-trading platform. The engine validates order requests, checks marketability against live quote data, simulates fills, persists order state, and coordinates settlement through the database/account/ledger service.

This is not a brokerage or a full exchange. It is a class-project trading engine for paper trading: no real money moves, no real market orders are placed, and fills are simulated from quote snapshots.

## Runtime roles

- [`main.py`](main.py): HTTP API used by the frontend to submit and cancel orders.
- [`engine.py`](engine.py): core order validation, marketability checks, fill computation, settlement, and reconciliation logic.
- [`worker.py`](worker.py): background loop that subscribes to the market-data stream and re-checks resting orders when quotes change.
- [`clients.py`](clients.py): HTTP clients for market data and database/account/ledger services, plus in-memory/stub clients used by tests.
- [`models.py`](models.py): lightweight order, quote, fill, and status/type models.

## How the order flow works

1. The frontend submits `POST /api/orders` with ticker, user/account identifiers, side, type, quantity, and optional limit price.
2. The engine normalizes the payload and validates basic business rules.
3. The engine fetches the latest quote from the market-data service.
4. If the order is marketable and the user has enough cash or shares, the engine simulates a fill.
5. Settlement updates order state, account cash, holdings, and ledger transactions through the database service.
6. If the order does not fill completely, it remains `PENDING` or `PARTIALLY_FILLED` for later worker reconciliation.
7. The worker subscribes to market-data SSE snapshots for active order symbols and held portfolio symbols, then re-runs reconciliation when quotes update.

## Supported order behavior

- `MARKET` and `LIMIT` orders.
- `BUY` and `SELL` sides.
- Market orders require displayed liquidity on the relevant side of the quote.
- Buys require sufficient cash; sells require sufficient holdings.
- Resting limit orders can fill later if the quote becomes marketable.
- Cancellation is allowed unless an order is already `FILLED` or `CANCELLED`.

## Fill model

The engine is quote-driven rather than book-matching-driven.

- Marketability is based on current best bid/ask.
- Small fills execute at the best bid or ask.
- Larger fills use a simple price-impact curve when size exceeds top-of-book liquidity.
- Aggressive limit orders can fill beyond top-of-book size if the limit allows the impacted price.
- There is no internal matching between Orion users.

This model is intentionally simple: it produces realistic enough behavior for a paper-trading MVP without requiring a full exchange order book.

## External dependencies

| Service | Default local URL | Used for |
| --- | --- | --- |
| Database/API service | `http://127.0.0.1:8000` | Order persistence, account balances, holdings, ledger transaction creation/settlement, active order scans. |
| Market Data API | `http://127.0.0.1:8001` | Latest quotes and SSE snapshot streams. |

Internal service calls can send `X-Service-Key` using the shared `SERVICE_AUTH_KEY` environment variable.

## Local development

### Prerequisites

- Python 3.13+
- [`uv`](https://docs.astral.sh/uv/)
- Running `database-system` and `market-data-api` services for full-stack behavior

### Setup

```bash
git clone https://github.com/orion-trading-platform/trading-engine.git
cd trading-engine
uv sync
cp .env.example .env
```

`.env` defaults:

```bash
DB_API_URL=http://127.0.0.1:8000
MARKET_DATA_URL=http://127.0.0.1:8001
SERVICE_AUTH_KEY=internal-service-auth-key
HTTP_TIMEOUT=5
```

Run the API:

```bash
uv run uvicorn main:app --reload --port 8002
```

Run the reconciliation worker in a separate terminal:

```bash
uv run python worker.py
```

Run tests:

```bash
uv run pytest
```

## API

### `GET /health`

```json
{"status":"ok"}
```

### `POST /api/orders`

Creates a new order.

Example request:

```json
{
  "symbol": "AAPL",
  "user_id": "1",
  "account_id": "101",
  "side": "BUY",
  "type": "LIMIT",
  "qty": 5,
  "limit_price": 190.0
}
```

Example response:

```json
{
  "orderId": "AAPL#PENDING#1740000000000000",
  "status": "pending",
  "symbol": "AAPL",
  "side": "BUY",
  "type": "limit",
  "qty": 5,
  "executedPrice": 0.0,
  "totalAmount": 0.0,
  "timestamp": "2025-02-19T12:00:00+00:00",
  "residualQty": 5,
  "rejectionReason": null
}
```

Frontend-facing statuses:

- `pending`
- `partially_filled`
- `filled`
- `rejected`
- `cancelled`

### `DELETE /api/orders/{ticker}/{timestamp}`

Cancels an active order by ticker and timestamp. Returns `404` if the order does not exist and `409` if the order is already terminal.

## Docker

The [`Dockerfile`](Dockerfile) starts `uvicorn` on container port `8080`.

```bash
docker build -t orion-trading-engine .
docker run --env-file .env -p 8002:8080 orion-trading-engine
```

## Test coverage

The automated suite includes 33 tests across:

| File | Coverage |
| --- | --- |
| [`tests/test_main.py`](tests/test_main.py) | API request normalization, frontend response serialization, and cancel-order behavior. |
| [`tests/test_clients.py`](tests/test_clients.py) | Quote parsing, SSE parsing, malformed payload handling, service headers, and order-store request formatting. |
| [`tests/test_engine.py`](tests/test_engine.py) | Fill logic, rejection paths, settlement behavior, holdings updates, balance updates, price impact, and pending/completed ledger transactions. |
| [`tests/test_worker.py`](tests/test_worker.py) | Stream subscriptions, held-ticker fallback behavior, error-event handling, and resting-order reconciliation. |

## Current design assumptions and limitations

- The engine does not maintain a full internal order book.
- The engine processes one fill attempt per reconciliation cycle.
- Account validation happens during fill/settlement, not only at order entry.
- Cash balance updates rely on the database service's optimistic concurrency behavior.
- If transaction settlement lookup fails, the engine falls back to posting a completed transaction directly.
- If upstream services are unavailable, orders may remain pending or settlement may fail after an attempted fill.
- Production-grade brokerage concerns such as compliance, real custody, real market connectivity, audit retention, and market-hours edge cases are out of scope for this class MVP.
