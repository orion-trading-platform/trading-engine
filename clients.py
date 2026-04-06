"""
MarketDataClient: live quotes/market data
OrderStoreClient: order stores in database
"""

import os

import requests

from models import Order, OrderStatus, Quote


DB_API_URL = os.environ.get("DB_API_URL", "http://127.0.0.1:8000")
MARKET_DATA_URL = os.environ.get("MARKET_DATA_URL", "http://127.0.0.1:8001")


class MarketDataClient:
    """HTTP client wrapping the Market Data team's API."""

    def __init__(self, base_url=MARKET_DATA_URL):
        self.base_url = base_url

    def get_quote(self, ticker):
        """Fetch the latest bid/ask quote for *ticker* and return a Quote object."""
        resp = requests.get(f"{self.base_url}/api/stocks/{ticker}/quote")
        if resp.status_code == 404:
            raise LookupError(f"No quote available for '{ticker}'")
        resp.raise_for_status()
        data = resp.json()
        return Quote(
            ticker=ticker,
            bid_price=data["bid_price"],
            bid_size=int(data["bid_size"]),
            ask_price=data["ask_price"],
            ask_size=int(data["ask_size"]),
            last_price=(data["bid_price"] + data["ask_price"]) / 2,
        )


class StubMarketDataClient:
    def __init__(self, quotes=None):
        self._quotes = quotes or {}

    def set_quote(self, quote):
        self._quotes[quote.ticker] = quote

    def get_quote(self, ticker):
        if ticker not in self._quotes:
            raise Exception(f"No quote exists for '{ticker}'")
        return self._quotes[ticker]

class OrderStoreClient:
    """HTTP client wrapping the DB team's order-store API."""

    def __init__(self, base_url=DB_API_URL):
        self.base_url = base_url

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
        resp = requests.post(f"{self.base_url}/orders", json=payload)
        resp.raise_for_status()

    def get_order(self, ticker, status, created_us):
        # TODO: pending DB team — no single-order fetch endpoint exists yet
        raise NotImplementedError("Pending DB team: single-order fetch endpoint needed.")

    def delete_order(self, ticker, status, created_us):
        # TODO: pending DB team — no order delete endpoint exists yet
        raise NotImplementedError("Pending DB team: order delete endpoint needed.")

    def scan_orders(self, ticker, status=None):
        """Return orders for *ticker*, optionally filtered by status.
        Returns both PENDING and PARTIALLY_FILLED orders from /orders/active.
        """
        params = {"ticker": ticker, "limit": 1000}
        resp = requests.get(f"{self.base_url}/orders/active", params=params)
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
        }
        resp = requests.patch(
            f"{self.base_url}/orders/{order.ticker}/{order.created_us}/status",
            json=payload,
        )
        resp.raise_for_status()

    def update_holdings(self, acc_id, ticker, quantity, cost_basis):
        #Update a user's portfolio holding after a fill. Calls PUT /holdings/{acc_id}.
        payload = {
            "ticker": ticker,
            "quantity": quantity,
            "cost_basis": cost_basis,
        }
        resp = requests.put(f"{self.base_url}/holdings/{acc_id}", json=payload)
        resp.raise_for_status()

    def get_balance(self, account_id):
        """Fetch current balance and version for an account. Calls GET /accounts/{account_id}/balance."""
        resp = requests.get(f"{self.base_url}/accounts/{account_id}/balance")
        resp.raise_for_status()
        return resp.json()  # returns {account_id, balance, currency, version}

    def update_balance(self, account_id, amount, version):
        """Adjust a user's cash balance after a fill. Calls PATCH /accounts/{account_id}/balance.
        Pass a negative amount to deduct (buy) or positive to add (sell).
        version is required for optimistic locking — read the current balance first to get it.
        """
        payload = {
            "amount": amount,
            "version": version,
        }
        resp = requests.patch(f"{self.base_url}/accounts/{account_id}/balance", json=payload)
        resp.raise_for_status()

    def post_transaction(self, account_id, type, amount, transaction_id):
        """Record a trade in the ledger after a fill. Calls POST /transactions."""
        payload = {
            "account_id": account_id,
            "type": type,
            "amount": amount,
            "transaction_id": transaction_id,
        }
        resp = requests.post(f"{self.base_url}/transactions", json=payload)
        resp.raise_for_status()


class InMemoryOrderStoreClient:
    # Local testing
    def __init__(self):
        self.store = {}

    def key(self, ticker, status, created_us):
        return f"{ticker}#{status}#{created_us}"

    def put_order(self, order):
        self.store[order.get_row_key()] = order

    def get_order(self, ticker, status, created_us):
        return self.store.get(self.key(ticker, status, created_us))

    def delete_order(self, ticker, status, created_us):
        del self.store[self.key(ticker, status, created_us)]

    def scan_orders(self, ticker, status=None):
        results = []
        for key, order in self.store.items():
            if not key.startswith(ticker + "#"):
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
