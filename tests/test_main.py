import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main
from models import Fill, Order, OrderSide, OrderStatus, OrderType


class _FakeOrderStore:
    def __init__(self, order=None):
        self._order = order

    def get_order(self, ticker, status, created_us):
        _ = ticker
        _ = status
        _ = created_us
        return self._order


class _FakeEngine:
    def __init__(self, report=None, order=None):
        self._report = report
        self.order_store = _FakeOrderStore(order)
        self.rejected = []
        self.failed_transactions = []

    def process_new_order(self, order):
        self.last_order = order
        return self._report

    def _reject_order(self, order):
        self.rejected.append(order)
        order.status = OrderStatus.CANCELLED

    def _post_failed_transaction(self, order, reason):
        self.failed_transactions.append((order, reason))


class MainApiTests(unittest.TestCase):
    def test_create_order_serializes_filled_report_for_frontend(self):
        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="acct-1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=5.0,
            status=OrderStatus.FILLED,
            avg_fill_price=101.0,
            filled_qty=5.0,
            created_us=1_700_000_000_000_000,
        )
        fill = Fill(
            order_row_key=order.get_row_key(),
            fill_price=101.0,
            fill_qty=5.0,
            timestamp_us=1_700_000_000_000_100,
        )
        engine = _FakeEngine(
            report={
                "order": order,
                "fills": [fill],
                "residual_qty": 0.0,
                "final_status": OrderStatus.FILLED,
                "rejection_reason": None,
            }
        )

        with patch.object(main, "build_engine", return_value=engine):
            response = main.create_order(
                main.FrontendOrderRequest(
                    symbol="aapl",
                    user_id="user-1",
                    account_id="acct-1",
                    side="buy",
                    type="market",
                    qty=5.0,
                )
            )

        self.assertEqual(response["status"], "filled")
        self.assertEqual(response["symbol"], "AAPL")
        self.assertEqual(response["side"], "BUY")
        self.assertEqual(response["type"], "market")
        self.assertEqual(response["executedPrice"], 101.0)
        self.assertEqual(response["totalAmount"], 505.0)
        self.assertEqual(response["residualQty"], 0.0)
        self.assertIsNone(response["rejectionReason"])
        self.assertEqual(engine.last_order.ticker, "AAPL")
        self.assertEqual(engine.last_order.side, "BUY")
        self.assertEqual(engine.last_order.order_type, "MARKET")

    def test_cancel_order_returns_404_when_missing(self):
        engine = _FakeEngine(order=None)

        with patch.object(main, "build_engine", return_value=engine):
            with self.assertRaises(HTTPException) as ctx:
                main.cancel_order("AAPL", 123)

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.detail, "Order not found.")

    def test_cancel_order_returns_409_for_filled_order(self):
        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="acct-1",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            qty=1.0,
            status=OrderStatus.FILLED,
            created_us=123,
        )
        engine = _FakeEngine(order=order)

        with patch.object(main, "build_engine", return_value=engine):
            with self.assertRaises(HTTPException) as ctx:
                main.cancel_order("AAPL", 123)

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("FILLED", ctx.exception.detail)

    def test_cancel_order_marks_order_cancelled(self):
        order = Order(
            ticker="AAPL",
            u_id="user-1",
            acc_id="acct-1",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            qty=1.0,
            limit_price=100.0,
            status=OrderStatus.PENDING,
            created_us=123,
        )
        engine = _FakeEngine(order=order)

        with patch.object(main, "build_engine", return_value=engine):
            response = main.cancel_order("AAPL", 123)

        self.assertEqual(response["status"], "cancelled")
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(engine.rejected, [order])
        self.assertEqual(engine.failed_transactions, [(order, "Order cancelled.")])


if __name__ == "__main__":
    unittest.main()
