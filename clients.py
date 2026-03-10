"""
MarketDataClient: live quotes/market data
OrderStoreClient: order stores in database
"""


class MarketDataClient:
    # Client to the market-data team's API

    def get_quote(self, ticker):
        pass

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
    """Pass-through client to the DB team's order-store API."""

    def put_order(self, order):
        # use API to write/update order
        pass
    def get_order(self, ticker, status, created_us):
        # use API to fetch one order row
        pass

    def delete_order(self, ticker, status, created_us):
        # use API to delete one order row
        pass
    def scan_orders(self, ticker, status=None):
        # use api to scan rows by ticker/status
        pass

    # assuming key includes status
    def update_order_status(self, order, new_status):
        pass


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
