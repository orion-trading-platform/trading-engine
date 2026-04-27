"""
MarketDataClient: live quotes/market data
OrderStoreClient: order stores in database
"""

import json
import logging
import os

import requests

from models import Order, OrderStatus, Quote

logger = logging.getLogger(__name__)

DB_API_URL = os.environ.get("DB_API_URL", "http://127.0.0.1:8000")
MARKET_DATA_URL = os.environ.get("MARKET_DATA_URL", "http://127.0.0.1:8001")
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "5"))
SERVICE_AUTH_KEY = os.environ.get("SERVICE_AUTH_KEY", "")


def _first_present(data, *keys, default=None):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


class MarketDataClient:
    """HTTP client wrapping the Market Data team's API."""

    def __init__(self, base_url=MARKET_DATA_URL, timeout=HTTP_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get_quote(self, ticker):
        """Fetch the latest bid/ask quote for *ticker* and return a Quote object."""
        resp = requests.get(
            f"{self.base_url}/api/stocks/{ticker}/quote",
            timeout=self.timeout,
        )
        if resp.status_code == 404:
            raise LookupError(f"No quote available for '{ticker}'")
        resp.raise_for_status()
        data = resp.json()
        quote_data = data.get("quote", data)
        bid_price = float(_first_present(quote_data, "bid_price", "bidPrice", "bp"))
        ask_price = float(_first_present(quote_data, "ask_price", "askPrice", "ap"))
        bid_size = int(float(_first_present(quote_data, "bid_size", "bidSize", "bs", default=0)))
        ask_size = int(float(_first_present(quote_data, "ask_size", "askSize", "as", default=0)))
        return Quote(
            ticker=(data.get("symbol") or ticker).upper(),
            bid_price=bid_price,
            bid_size=bid_size,
            ask_price=ask_price,
            ask_size=ask_size,
            last_price=(bid_price + ask_price) / 2,
        )

    def stream_snapshots(self, symbols):
        """Yield parsed SSE events from /api/stream for the provided ticker symbols."""
        normalized = sorted({s.strip().upper() for s in symbols if s and s.strip()})
        if not normalized:
            return

        params = {"symbols": ",".join(normalized)}
        # Use a larger read timeout for long-lived SSE connections.
        timeout = (self.timeout, max(self.timeout * 6, 30.0))

        with requests.get(
            f"{self.base_url}/api/stream",
            params=params,
            stream=True,
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            fields = {"data": []}

            for raw_line in resp.iter_lines(decode_unicode=True):
                if raw_line is None:
                    continue
                line = raw_line.strip()

                if line == "":
                    event = self._parse_sse_event(fields)
                    if event is not None:
                        yield event
                    fields = {"data": []}
                    continue

                if line.startswith(":"):
                    continue

                name, sep, value = line.partition(":")
                if sep == "":
                    continue
                value = value.lstrip(" ")

                if name == "data":
                    fields["data"].append(value)
                elif name in ("event", "id", "retry"):
                    fields[name] = value

            # Flush the last event when the stream ends without a trailing newline.
            event = self._parse_sse_event(fields)
            if event is not None:
                yield event

    @staticmethod
    def _parse_sse_event(fields):
        if not fields.get("data"):
            return None

        raw_payload = "\n".join(fields["data"])
        try:
            payload = json.loads(raw_payload)
        except json.JSONDecodeError:
            logger.warning("Skipping malformed SSE payload: %s", raw_payload)
            return None

        event = {
            "event": fields.get("event"),
            "id": fields.get("id"),
            "payload": payload,
        }
        if "retry" in fields:
            try:
                event["retry"] = int(fields["retry"])
            except ValueError:
                event["retry"] = fields["retry"]

        return event


class StubMarketDataClient:
    def __init__(self, quotes=None):
        self._quotes = quotes or {}

    def set_quote(self, quote):
        self._quotes[quote.ticker] = quote

    def get_quote(self, ticker):
        if ticker not in self._quotes:
            raise LookupError(f"No quote exists for '{ticker}'")
        return self._quotes[ticker]

class OrderStoreClient:
    """HTTP client wrapping the DB team's order-store API."""

    def __init__(self, base_url=DB_API_URL, timeout=HTTP_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._svc_headers = {"X-Service-Key": SERVICE_AUTH_KEY} if SERVICE_AUTH_KEY else {}

    def put_order(self, order):
        """Write a new order to the DB. Called when the engine receives a fresh order."""
        payload = {
            "ticker": order.ticker,
            "user_id": order.u_id,
            "account_id": order.acc_id or "",
            "side": order.side,
            "order_type": order.order_type,
            "quantity": order.qty,
            "limit_price": order.limit_price or 0.0,
        }
        resp = requests.post(
            f"{self.base_url}/orders",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        order.created_us = data["timestamp"]
        order.status = data["status"]
        order.filled_qty = data.get("filled_qty", order.filled_qty)
        return data

    def get_order(self, ticker, status, created_us):
        """Fetch a single active order by ticker and timestamp. Returns an Order object or None."""
        resp = requests.get(
            f"{self.base_url}/orders/{ticker}/{created_us}",
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        o = resp.json()
        lp = o.get("limit_price") or None
        if lp == 0.0:
            lp = None
        return Order(
            ticker=o["ticker"],
            u_id=o["user_id"],
            acc_id=o.get("account_id"),
            side=o["side"],
            order_type=o["order_type"],
            qty=o["quantity"],
            limit_price=lp,
            filled_qty=o.get("filled_qty", 0.0),
            status=o["status"],
            created_us=o["timestamp"],
        )

    def delete_order(self, ticker, status, created_us):
        """Delete an active order by ticker and timestamp. Returns True if deleted, False if not found."""
        resp = requests.delete(
            f"{self.base_url}/orders/{ticker}/{created_us}",
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        return True

    def scan_orders(self, ticker=None, status=None):
        """Return orders for *ticker*, optionally filtered by status.
        Returns both PENDING and PARTIALLY_FILLED orders from /orders/active.
        """
        params = {"limit": 1000}
        if ticker:
            params["ticker"] = ticker
        resp = requests.get(
            f"{self.base_url}/orders/active",
            params=params,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        raw_orders = resp.json()["orders"]

        orders = []
        for o in raw_orders:
            lp = o.get("limit_price") or None
            if lp == 0.0:
                lp = None
            order = Order(
                ticker=o["ticker"],
                u_id=o["user_id"],
                acc_id=o.get("account_id"),
                side=o["side"],
                order_type=o["order_type"],
                qty=o["quantity"],
                limit_price=lp,
                filled_qty=o.get("filled_qty", 0.0),
                status=o["status"],
                created_us=o["timestamp"],
            )
            if status is None or order.status == status:
                orders.append(order)
        return orders

    def update_order_status(self, order, new_status):
        """Transition order status via PATCH /orders/{ticker}/{timestamp}/status."""
        payload = {
            "new_status": new_status,
            "filled_qty": order.filled_qty,
            "avg_fill_price": order.avg_fill_price,
        }
        resp = requests.patch(
            f"{self.base_url}/orders/{order.ticker}/{order.created_us}/status",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        order.status = data["status"]
        order.filled_qty = data["filled_qty"]
        return data

    def update_holdings(self, acc_id, ticker, quantity, cost_basis):
        #Update a user's portfolio holding after a fill. Calls PUT /holdings/{acc_id}.
        payload = {
            "ticker": ticker,
            "quantity": quantity,
            "cost_basis": cost_basis,
        }
        resp = requests.put(
            f"{self.base_url}/holdings/{acc_id}",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def get_holding(self, acc_id, ticker):
        resp = requests.get(
            f"{self.base_url}/holdings/{acc_id}/{ticker}",
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def list_held_tickers(self):
        """Distinct tickers currently held (qty != 0) across all accounts.
        Service-only endpoint; used to keep market snapshots fresh for held positions.
        """
        resp = requests.get(
            f"{self.base_url}/holdings/_active_tickers",
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return [str(t).upper() for t in resp.json().get("tickers", [])]

    def get_balance(self, account_id):
        """Fetch current balance and version for an account. Calls GET /accounts/{account_id}/balance."""
        resp = requests.get(
            f"{self.base_url}/accounts/{account_id}/balance",
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()  # returns {account_id, balance, currency, version}

    def update_balance(self, account_id, amount, version):
        """Adjust a user's cash balance after a fill. Calls PATCH /accounts/{account_id}/balance.
        Pass a negative amount to deduct (buy) or positive to add (sell).
        """
        payload = {
            "amount": amount,
            "version": version,
        }
        resp = requests.patch(
            f"{self.base_url}/accounts/{account_id}/balance",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def post_transaction(
        self,
        account_id,
        type,
        amount,
        transaction_id,
        status=None,
        symbol=None,
        quantity=None,
        price=None,
        order_id=None,
        transfer_id=None,
        order_type=None,
    ):
        """Create a ledger transaction row. Used for pending trades and terminal fallback writes."""
        payload = {
            "account_id": account_id,
            "type": type,
            "amount": amount,
            "transaction_id": transaction_id,
        }
        if status is not None:
            payload["status"] = status
        if symbol is not None:
            payload["symbol"] = symbol
        if quantity is not None:
            payload["quantity"] = quantity
        if price is not None:
            payload["price"] = price
        if order_id is not None:
            payload["order_id"] = order_id
        if transfer_id is not None:
            payload["transfer_id"] = transfer_id
        if order_type is not None:
            payload["order_type"] = order_type
        resp = requests.post(
            f"{self.base_url}/transactions",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def post_failed_transaction(
        self,
        account_id,
        transaction_id,
        failure_reason,
        ticker,
        quantity=None,
        price=None,
        order_id=None,
        order_type=None,
    ):
        payload = {
            "account_id": account_id,
            "type": "REJECTED",
            "amount": 0.0,
            "transaction_id": transaction_id,
            "status": "REJECTED",
            "failure_reason": failure_reason,
            "symbol": ticker,
        }
        if quantity is not None:
            payload["quantity"] = quantity
        if price is not None:
            payload["price"] = price
        if order_id is not None:
            payload["order_id"] = order_id
        if order_type is not None:
            payload["order_type"] = order_type
        resp = requests.post(
            f"{self.base_url}/transactions",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def settle_transaction(self, account_id, order_id, status, price=None, amount=None, failure_reason=None):
        payload = {
            "account_id": account_id,
            "order_id": order_id,
            "status": status,
        }
        if price is not None:
            payload["price"] = price
        if amount is not None:
            payload["amount"] = amount
        if failure_reason is not None:
            payload["failure_reason"] = failure_reason
        resp = requests.patch(
            f"{self.base_url}/transactions",
            json=payload,
            headers=self._svc_headers,
            timeout=self.timeout,
        )
        if resp.status_code == 404:
            raise LookupError(f"No pending transaction found for order '{order_id}'")
        resp.raise_for_status()
        return resp.json()


class InMemoryOrderStoreClient:
    # Local testing
    def __init__(self):
        self.store = {}
        self.holdings = {}
        self.balances = {}
        self.transactions = []

    def key(self, ticker, status, created_us):
        return f"{ticker}#{status}#{created_us}"

    def put_order(self, order):
        self.store[order.get_row_key()] = order

    def get_order(self, ticker, status, created_us):
        return self.store.get(self.key(ticker, status, created_us))

    def delete_order(self, ticker, status, created_us):
        del self.store[self.key(ticker, status, created_us)]

    def scan_orders(self, ticker=None, status=None):
        results = []
        for order in self.store.values():
            if ticker is not None and order.ticker != ticker:
                continue
            if status is not None and order.status != status:
                continue
            results.append(order)
        return results

    def update_order_status(self, order, new_status):
        old_status = order.status
        order.status = new_status
        self.put_order(order)
        self.delete_order(order.ticker, old_status, order.created_us)
        return {
            "ticker": order.ticker,
            "status": order.status,
            "timestamp": order.created_us,
            "filled_qty": order.filled_qty,
        }

    def get_holding(self, acc_id, ticker):
        return self.holdings.get((str(acc_id), ticker), {"ticker": ticker, "quantity": 0.0, "cost_basis": 0.0})

    def list_held_tickers(self):
        return sorted({
            h["ticker"].upper()
            for h in self.holdings.values()
            if h.get("quantity", 0) != 0
        })

    def update_holdings(self, acc_id, ticker, quantity, cost_basis):
        holding = {
            "ticker": ticker,
            "quantity": quantity,
            "cost_basis": cost_basis,
        }
        self.holdings[(str(acc_id), ticker)] = holding
        return holding

    def seed_balance(self, account_id, balance, currency="USD", version=0):
        self.balances[str(account_id)] = {
            "account_id": account_id,
            "balance": balance,
            "currency": currency,
            "version": version,
        }

    def get_balance(self, account_id):
        key = str(account_id)
        if key not in self.balances:
            raise LookupError(f"Account '{account_id}' not found")
        return dict(self.balances[key])

    def update_balance(self, account_id, amount, version):
        current = self.get_balance(account_id)
        if current["version"] != version:
            raise RuntimeError("Version conflict")
        new_balance = current["balance"] + amount
        if new_balance < 0:
            raise ValueError("Insufficient funds")
        updated = dict(current)
        updated["balance"] = new_balance
        updated["version"] += 1
        self.balances[str(account_id)] = updated
        return dict(updated)

    def post_transaction(
        self,
        account_id,
        type,
        amount,
        transaction_id,
        status=None,
        symbol=None,
        quantity=None,
        price=None,
        order_id=None,
        transfer_id=None,
        order_type=None,
    ):
        record = {
            "account_id": str(account_id),
            "type": type,
            "amount": amount,
            "transaction_id": transaction_id,
        }
        if status is not None:
            record["status"] = status
        if symbol is not None:
            record["symbol"] = symbol
        if quantity is not None:
            record["quantity"] = quantity
        if price is not None:
            record["price"] = price
        if order_id is not None:
            record["order_id"] = order_id
        if transfer_id is not None:
            record["transfer_id"] = transfer_id
        if order_type is not None:
            record["order_type"] = order_type
        self.transactions.append(record)
        return record

    def post_failed_transaction(
        self,
        account_id,
        transaction_id,
        failure_reason,
        ticker,
        quantity=None,
        price=None,
        order_id=None,
        order_type=None,
    ):
        record = {
            "account_id": str(account_id),
            "type": "REJECTED",
            "amount": 0.0,
            "transaction_id": transaction_id,
            "status": "REJECTED",
            "failure_reason": failure_reason,
            "symbol": ticker,
        }
        if quantity is not None:
            record["quantity"] = quantity
        if price is not None:
            record["price"] = price
        if order_id is not None:
            record["order_id"] = order_id
        if order_type is not None:
            record["order_type"] = order_type
        self.transactions.append(record)
        return record

    def settle_transaction(self, account_id, order_id, status, price=None, amount=None, failure_reason=None):
        matches = []
        for record in self.transactions:
            if record.get("account_id") != str(account_id):
                continue
            if record.get("order_id") != order_id:
                continue
            if record.get("type") != "TRADE":
                continue
            if record.get("status") != "PENDING":
                continue
            record["status"] = status
            if price is not None:
                record["price"] = price
            if amount is not None:
                record["amount"] = amount
            if failure_reason is not None:
                record["failure_reason"] = failure_reason
            matches.append(dict(record))

        if not matches:
            raise LookupError(f"No pending transaction found for order '{order_id}'")

        return {
            "account_id": str(account_id),
            "transactions": matches,
            "total": len(matches),
        }
