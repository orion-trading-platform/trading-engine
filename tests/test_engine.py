import unittest

from clients import InMemoryOrderStoreClient, StubMarketDataClient
from engine import TradingEngine
from models import Order, OrderSide, OrderStatus, OrderType, Quote


class TradingEngineTests(unittest.TestCase):
    def test_buy_fill_updates_balance_holdings_and_transaction_sign(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 1000.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=5,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["final_status"], OrderStatus.FILLED)
        self.assertEqual(store.get_holding("1", "AAPL")["quantity"], 5)
        self.assertAlmostEqual(store.get_holding("1", "AAPL")["cost_basis"], 101.0)
        self.assertAlmostEqual(store.get_balance("1")["balance"], 495.0)
        self.assertEqual(store.transactions[0]["amount"], -505.0)

    def test_sell_fill_uses_existing_holding_and_credits_cash(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 100.0)
        store.update_holdings("1", "AAPL", 10.0, 90.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=4,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["final_status"], OrderStatus.FILLED)
        self.assertEqual(store.get_holding("1", "AAPL")["quantity"], 6.0)
        self.assertEqual(store.get_holding("1", "AAPL")["cost_basis"], 90.0)
        self.assertAlmostEqual(store.get_balance("1")["balance"], 500.0)
        self.assertEqual(store.transactions[0]["amount"], 400.0)

    def test_poll_once_reconciles_resting_orders(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 1000.0)
        engine = TradingEngine(market, store)

        resting = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            qty=2,
            limit_price=101.0,
            status=OrderStatus.PENDING,
        )
        store.put_order(resting)

        reports = engine.poll_once()

        self.assertEqual(len(reports), 1)
        self.assertEqual(resting.status, OrderStatus.FILLED)

    def test_insufficient_funds_cancels_order(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 100.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=5,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["rejection_reason"], "Insufficient funds.")
        self.assertEqual(report["final_status"], OrderStatus.CANCELLED)
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(store.scan_orders("AAPL", OrderStatus.PENDING), [])
        self.assertEqual(store.transactions, [])

    def test_insufficient_shares_cancels_order(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 1000.0)
        store.update_holdings("1", "AAPL", 1.0, 90.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=5,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["rejection_reason"], "Insufficient shares.")
        self.assertEqual(report["final_status"], OrderStatus.CANCELLED)
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(store.scan_orders("AAPL", OrderStatus.PENDING), [])
        self.assertEqual(store.transactions, [])


if __name__ == "__main__":
    unittest.main()
