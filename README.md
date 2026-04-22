# Trading Engine

## API

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/orders` | Submit a new market or limit order |
| `DELETE` | `/api/orders/{ticker}/{timestamp}` | Cancel an active order |
| `GET` | `/health` | Health check |

## Setup

```bash
cp .env.example .env
```

Edit your .env file:

```bash
DB_API_URL=http://localhost:8000
MARKET_DATA_URL=http://localhost:8001
SERVICE_AUTH_KEY=internal-service-auth-key
HTTP_TIMEOUT=5
```

## Run Locally

```bash
uv sync
uv run uvicorn main:app --reload --port 8002
```

Server starts at `http://localhost:8002`