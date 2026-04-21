import unittest
from types import SimpleNamespace

from worker import run_stream_loop


class _FakeOrderStore:
    def __init__(self, tickers):
        self._tickers = tickers

    def scan_orders(self, ticker=None, status=None):
        _ = ticker
        _ = status
        return [SimpleNamespace(ticker=t) for t in self._tickers]


class _FakeMarketDataClient:
    def __init__(self, events):
        self.events = events
        self.subscriptions = []

    def stream_snapshots(self, symbols):
        self.subscriptions.append(tuple(symbols))
        for event in self.events:
            yield event


class _FakeEngine:
    def __init__(self, tickers, events, reports_by_ticker=None):
        self.order_store = _FakeOrderStore(tickers)
        self.market_data = _FakeMarketDataClient(events)
        self.reports_by_ticker = reports_by_ticker or {}
        self.reconciled = []

    def reconcile_resting(self, ticker):
        self.reconciled.append(ticker)
        return self.reports_by_ticker.get(ticker, [])


class WorkerStreamTests(unittest.TestCase):
    def test_stream_loop_once_reconciles_symbols_from_stream_event(self):
        events = [
            {
                "payload": {
                    "snapshots": {
                        "AAPL": {"latest_trade": {"p": 190.0}},
                        "MSFT": {"latest_trade": {"p": 420.0}},
                    }
                }
            }
        ]
        reports_by_ticker = {"AAPL": [{"fills": [1]}], "MSFT": [{"fills": [2]}]}
        engine = _FakeEngine(tickers=["AAPL", "MSFT"], events=events, reports_by_ticker=reports_by_ticker)

        reports = run_stream_loop(engine=engine, once=True)

        self.assertEqual(engine.market_data.subscriptions, [("AAPL", "MSFT")])
        self.assertEqual(engine.reconciled, ["AAPL", "MSFT"])
        self.assertEqual(len(reports), 2)

    def test_stream_loop_once_returns_when_no_active_tickers(self):
        engine = _FakeEngine(tickers=[], events=[])

        reports = run_stream_loop(engine=engine, once=True)

        self.assertEqual(reports, [])
        self.assertEqual(engine.market_data.subscriptions, [])


if __name__ == "__main__":
    unittest.main()
