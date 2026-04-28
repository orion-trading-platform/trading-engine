import unittest
from types import SimpleNamespace

from worker import run_stream_loop


class _FakeOrderStore:
    def __init__(self, tickers, held=None, held_error=None):
        self._tickers = tickers
        self._held = list(held or [])
        self._held_error = held_error

    def scan_orders(self, ticker=None, status=None):
        _ = ticker
        _ = status
        return [SimpleNamespace(ticker=t) for t in self._tickers]

    def list_held_tickers(self):
        if self._held_error is not None:
            raise self._held_error
        return list(self._held)


class _FakeMarketDataClient:
    def __init__(self, events):
        self.events = events
        self.subscriptions = []

    def stream_snapshots(self, symbols):
        self.subscriptions.append(tuple(symbols))
        for event in self.events:
            yield event


class _FakeEngine:
    def __init__(self, tickers, events, reports_by_ticker=None, held=None, held_error=None):
        self.order_store = _FakeOrderStore(tickers, held=held, held_error=held_error)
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

    def test_stream_subscribes_held_tickers_with_no_open_orders(self):
        events = [{"payload": {"snapshots": {"AAPL": {"latest_trade": {"p": 1.0}}}}}]
        engine = _FakeEngine(tickers=[], events=events, held=["AAPL", "COST", "JPM"])

        run_stream_loop(engine=engine, once=True)

        self.assertEqual(engine.market_data.subscriptions, [("AAPL", "COST", "JPM")])

    def test_stream_unions_open_orders_with_held_tickers(self):
        events = [{"payload": {"snapshots": {"MSFT": {"latest_trade": {"p": 1.0}}}}}]
        engine = _FakeEngine(tickers=["MSFT"], events=events, held=["AAPL", "MSFT"])

        run_stream_loop(engine=engine, once=True)

        # Sorted union, no duplicates.
        self.assertEqual(engine.market_data.subscriptions, [("AAPL", "MSFT")])

    def test_stream_falls_back_to_open_orders_when_held_tickers_fail(self):
        events = [{"payload": {"snapshots": {"MSFT": {"latest_trade": {"p": 1.0}}}}}]
        engine = _FakeEngine(
            tickers=["MSFT"],
            events=events,
            held_error=RuntimeError("holdings endpoint unavailable"),
        )

        run_stream_loop(engine=engine, once=True)

        self.assertEqual(engine.market_data.subscriptions, [("MSFT",)])

    def test_stream_error_event_does_not_reconcile_orders(self):
        events = [{"event": "error", "payload": {"message": "bad subscription"}}]
        engine = _FakeEngine(tickers=["AAPL"], events=events)

        reports = run_stream_loop(engine=engine, once=True)

        self.assertEqual(reports, [])
        self.assertEqual(engine.reconciled, [])


if __name__ == "__main__":
    unittest.main()
