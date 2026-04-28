# Trading Engine

This repository implements a small trading engine service for market and limit equity orders. It exposes a FastAPI API for order submission and cancellation, pulls quotes from an external market-data service, persists orders through an external order-store service, and updates balances, holdings, and ledger transactions after fills.

The codebase is split into two runtime paths:

- `main.py`: HTTP API used by a frontend or another service to create and cancel orders.
- `worker.py`: background worker that subscribes to a market-data stream and re-checks resting orders when quotes change.

## What The Code Does

At a high level, the engine does this:

1. Accepts a new order through `POST /api/orders`.
2. Validates the order shape and basic business rules.
3. Fetches the latest quote for the ticker from the market-data service.
4. Immediately fills the order if it is marketable and the account has enough cash or shares.
5. Otherwise stores the order as resting (`PENDING` or `PARTIALLY_FILLED`) so the worker can try again on later quote updates.
6. When a fill happens, updates:
   - order status and filled quantity
   - account holdings
   - account cash balance
   - ledger transaction status

If an order cannot be accepted or settled, the engine marks it as `CANCELLED` and posts a rejected ledger transaction when possible.

## Main Components

- [`main.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/main.py): FastAPI app, request/response translation layer, health check, order submit/cancel endpoints.
- [`engine.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/engine.py): core order validation, marketability checks, fill computation, persistence, settlement, and reconciliation logic.
- [`worker.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/worker.py): long-running market-stream loop that refreshes active tickers and reconciles resting orders on quote events.
- [`clients.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/clients.py): HTTP clients for upstream services plus in-memory/stub clients used by tests.
- [`models.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/models.py): lightweight models for orders, quotes, fills, and enum-like status/type constants.

## Order Lifecycle

### New orders

The API accepts:

- `MARKET` orders
- `LIMIT` orders
- `BUY` and `SELL` sides

For a new order, the engine:

- rejects invalid quantity or invalid limit price
- rejects market orders with no displayed liquidity on the required side of the book
- rejects buys with insufficient cash
- rejects sells with insufficient holdings
- stores accepted but unfilled orders for later reconciliation

### Resting orders

Resting orders are re-evaluated by the worker whenever the market-data stream emits updated snapshots for subscribed tickers. The worker subscribes to:

- tickers with active open orders
- tickers currently held in user portfolios

This keeps partially filled or waiting limit orders eligible for later execution as quotes move.

### Cancellation

`DELETE /api/orders/{ticker}/{timestamp}` cancels an order unless it is already `FILLED` or already `CANCELLED`.

## Fill Model

This is not a full order book matching engine. It uses external quote snapshots and a simple execution model:

- Marketability is based on the current best bid/ask and visible size.
- Small fills execute at the best bid or ask.
- Larger fills use an impact curve that increases buy price or decreases sell price as size exceeds top-of-book liquidity.
- Aggressive limit orders can fill more than top-of-book size if the limit price allows walking the book according to that impact model.

Important implication: fills are quote-driven, not matched against a locally maintained limit order book.

## External Dependencies

The engine depends on two upstream services:

- Market data service
  - quote lookup: `GET /api/stocks/{ticker}/quote`
  - streaming snapshots: `GET /api/stream`
- Order store / account service
  - create, fetch, scan, update, and delete orders
  - fetch and update holdings
  - fetch and update balances
  - create and settle ledger transactions

The trading engine is therefore not standalone. It assumes those upstream APIs already exist and are reachable.

## API

### `GET /health`

Returns a basic health response:

```json
{"status":"ok"}
```

### `POST /api/orders`

Creates a new order.

Example request:

```json
{
  "symbol": "AAPL",
  "user_id": "user-1",
  "account_id": "acct-1",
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

Frontend-facing statuses are:

- `pending`
- `partially_filled`
- `filled`
- `rejected`
- `cancelled` for successful cancellation requests

### `DELETE /api/orders/{ticker}/{timestamp}`

Cancels an existing active order by ticker and order timestamp.

Returns `404` if the order is missing and `409` if the order is already terminal.

## Environment Variables

Copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

Supported variables:

```bash
DB_API_URL=http://127.0.0.1:8000
MARKET_DATA_URL=http://127.0.0.1:8001
SERVICE_AUTH_KEY=internal-service-auth-key
HTTP_TIMEOUT=5
```

- `DB_API_URL`: base URL for the order/account/ledger service
- `MARKET_DATA_URL`: base URL for the quote and streaming service
- `SERVICE_AUTH_KEY`: optional service-to-service auth header value sent as `X-Service-Key`
- `HTTP_TIMEOUT`: timeout for upstream HTTP calls

## Local Development

This project uses Python `3.13` and `uv`.

Install dependencies:

```bash
uv sync
```

Run the API locally:

```bash
uv run uvicorn main:app --reload --port 8002
```

Run the stream worker:

```bash
uv run python worker.py
```

Run tests:

```bash
uv run pytest
```

## Docker

The included [`Dockerfile`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/Dockerfile) builds the API service container and starts `uvicorn` on port `8080`.

Example:

```bash
docker build -t trading-engine .
docker run --env-file .env -p 8080:8080 trading-engine
```

## Current Design Assumptions And Limitations

- There is no internal matching between users in this repo; execution is based only on external quotes.
- The engine processes one fill attempt per reconciliation cycle.
- Account validation is done at fill time, not just at order entry.
- Cash balance updates use optimistic concurrency with a retry loop on version conflicts.
- If transaction settlement lookup fails, the engine falls back to posting a completed transaction directly.
- If upstream services are unavailable, orders may remain pending or settlement may fail after a fill attempt.

## Test Coverage

The current automated suite includes `33` tests across:

- [`tests/test_main.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/tests/test_main.py): API request normalization, frontend response serialization, and cancel-order behavior
- [`tests/test_clients.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/tests/test_clients.py): quote parsing, SSE parsing, malformed payload handling, and order-store request formatting
- [`tests/test_engine.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/tests/test_engine.py): fill logic, rejection paths, settlement behavior, holdings updates, and balance updates
- [`tests/test_worker.py`](/Users/benjaminmao/Desktop/Rice/Senior_Spring/COMP413/413-trading-engine/tests/test_worker.py): stream subscriptions, held-ticker fallback behavior, error-event handling, and resting-order reconciliation

In aggregate, the tests cover:

- API-layer order creation and cancellation behavior
- quote parsing and SSE stream parsing
- malformed SSE payload handling
- order-store client request formatting
- market and limit order execution behavior
- insufficient funds and insufficient shares rejection paths
- pending and completed ledger transaction behavior
- holdings and balance updates after fills
- worker stream subscription, fallback, and reconciliation behavior
