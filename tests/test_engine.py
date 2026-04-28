import unittest

from clients import InMemoryOrderStoreClient, StubMarketDataClient
from engine import TradingEngine, compute_fill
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
        self.assertEqual(store.transactions[0]["status"], "COMPLETED")
        self.assertEqual(store.transactions[0]["transaction_id"], f"AAPL-{order.created_us}")
        self.assertEqual(store.transactions[0]["symbol"], "AAPL")
        self.assertEqual(store.transactions[0]["quantity"], 5)
        self.assertAlmostEqual(store.transactions[0]["price"], 101.0)
        self.assertEqual(store.transactions[0]["order_id"], f"AAPL-{order.created_us}")
        self.assertEqual(store.transactions[0]["order_type"], OrderType.MARKET)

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

    def test_settlement_failure_posts_rejected_ledger_entry(self):
        class FailingBalanceStore(InMemoryOrderStoreClient):
            def update_balance(self, account_id, amount, version):
                raise RuntimeError("bank rail down")

        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 101.0, 20, 100.5),
            }
        )
        store = FailingBalanceStore()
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
        self.assertEqual(report["rejection_reason"], "Settlement failed: bank rail down")
        self.assertEqual(len(store.transactions), 1)
        self.assertEqual(store.transactions[0]["type"], "TRADE")
        self.assertEqual(store.transactions[0]["status"], "REJECTED")
        self.assertEqual(
            store.transactions[0]["failure_reason"],
            "Settlement failed: bank rail down",
        )

    def test_resting_limit_order_posts_pending_transaction_then_settles_later(self):
        market = StubMarketDataClient(
            {
                "AAPL": Quote("AAPL", 100.0, 20, 105.0, 20, 102.5),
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
            order_type=OrderType.LIMIT,
            qty=2,
            limit_price=101.0,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["final_status"], OrderStatus.PENDING)
        self.assertEqual(len(store.transactions), 1)
        self.assertEqual(store.transactions[0]["status"], "PENDING")
        self.assertEqual(store.transactions[0]["amount"], -202.0)
        self.assertEqual(store.transactions[0]["order_id"], f"AAPL-{order.created_us}")

        market.set_quote(Quote("AAPL", 100.0, 20, 101.0, 20, 100.5))
        reports = engine.poll_once()

        self.assertEqual(len(reports), 1)
        self.assertEqual(store.transactions[0]["status"], "COMPLETED")
        self.assertAlmostEqual(store.transactions[0]["amount"], -202.0)
        self.assertAlmostEqual(store.transactions[0]["price"], 101.0)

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
        self.assertEqual(len(store.transactions), 1)
        self.assertEqual(store.transactions[0]["type"], "REJECTED")
        self.assertEqual(store.transactions[0]["status"], "REJECTED")
        self.assertEqual(store.transactions[0]["failure_reason"], "Insufficient funds.")
        self.assertEqual(store.transactions[0]["symbol"], "AAPL")
        self.assertEqual(store.transactions[0]["quantity"], 5)
        self.assertEqual(store.transactions[0]["order_id"], f"AAPL-{order.created_us}")
        self.assertEqual(store.transactions[0]["order_type"], OrderType.MARKET)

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
        self.assertEqual(len(store.transactions), 1)
        self.assertEqual(store.transactions[0]["type"], "REJECTED")
        self.assertEqual(store.transactions[0]["status"], "REJECTED")
        self.assertEqual(store.transactions[0]["failure_reason"], "Insufficient shares.")

    def test_market_buy_rejected_when_ask_size_is_zero(self):
        market = StubMarketDataClient(
            {
                "PEP": Quote("PEP", 100.0, 10, 101.0, 0, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 1000.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="PEP",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=1,
        )

        report = engine.process_new_order(order)

        self.assertEqual(report["final_status"], OrderStatus.CANCELLED)
        self.assertEqual(report["rejection_reason"], "Market buy rejected: ask size is 0.")
        self.assertEqual(len(store.scan_orders("PEP", OrderStatus.PENDING)), 0)
        self.assertEqual(store.transactions[0]["status"], "REJECTED")

    def test_pending_market_sell_rejected_when_bid_size_is_zero_on_recheck(self):
        market = StubMarketDataClient(
            {
                "PEP": Quote("PEP", 100.0, 0, 101.0, 10, 100.5),
            }
        )
        store = InMemoryOrderStoreClient()
        store.seed_balance("1", 1000.0)
        engine = TradingEngine(market, store)

        order = Order(
            ticker="PEP",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=1,
            status=OrderStatus.PENDING,
        )
        store.put_order(order)
        store.post_transaction(
            account_id="1",
            type="TRADE",
            amount=0.0,
            transaction_id=f"PEP-{order.created_us}",
            status="PENDING",
            symbol="PEP",
            quantity=1.0,
            order_id=f"PEP-{order.created_us}",
            order_type=OrderType.MARKET,
        )

        reports = engine.reconcile_resting("PEP")

        self.assertEqual(reports, [])
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(store.transactions[0]["status"], "REJECTED")
        self.assertEqual(store.transactions[0]["failure_reason"], "Market sell rejected: bid size is 0.")

    def test_large_market_buy_gets_impacted_average_price(self):
        quote = Quote("AAPL", 9.0, 100, 10.0, 100, 9.5)
        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=1000,
        )

        fill = compute_fill(order, quote)

        self.assertIsNotNone(fill)
        self.assertEqual(fill.fill_qty, 1000)
        self.assertAlmostEqual(fill.fill_price, 11.141518440112254)

    def test_aggressive_limit_buy_fills_more_than_top_of_book(self):
        quote = Quote("AAPL", 9.0, 100, 10.0, 100, 9.5)
        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="1",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            qty=1000,
            limit_price=11.0,
        )

        fill = compute_fill(order, quote)

        self.assertIsNotNone(fill)
        self.assertGreater(fill.fill_qty, 100)
        self.assertAlmostEqual(fill.fill_qty, 400.0)
        self.assertAlmostEqual(fill.fill_price, 10.416666666666668)


if __name__ == "__main__":
    unittest.main()
