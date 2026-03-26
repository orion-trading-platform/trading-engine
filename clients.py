"""
MarketDataClient: live quotes/market data
OrderStoreClient: order stores in database
"""

import os

import requests

from models import Order, OrderStatus, OrderType, Quote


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
            "side": order.side,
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
        """
        Return orders for *ticker*, optionally filtered by status.

        NOTE: The DB API currently only exposes PENDING orders via /orders/active.
        PARTIALLY_FILLED orders are not yet returned — pending DB team update.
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
                side=o["side"],
                order_type=OrderType.LIMIT if lp else OrderType.MARKET,
                qty=o["quantity"],
                limit_price=lp,
                status=o["status"],
                created_us=o["timestamp"],
            )
            if status is None or order.status == status:
                orders.append(order)
        return orders

    def update_order_status(self, order, new_status):
        # TODO: pending DB team — no status-update endpoint exists yet
        # Needs: PATCH /orders/{row_key}/status  or  DELETE + POST to change key
        raise NotImplementedError("Pending DB team: order status update endpoint needed.")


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
