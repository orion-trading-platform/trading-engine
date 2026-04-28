import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clients import MarketDataClient, OrderStoreClient


class MarketDataClientTests(unittest.TestCase):
    @patch("clients.requests.get")
    def test_get_quote_accepts_nested_market_data_payload(self, mock_get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "symbol": "AAPL",
            "quote": {
                "bp": 189.5,
                "bs": 10,
                "ap": 190.0,
                "as": 12,
            },
        }
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        quote = MarketDataClient(base_url="http://example.com").get_quote("AAPL")

        self.assertEqual(quote.ticker, "AAPL")
        self.assertEqual(quote.bid_price, 189.5)
        self.assertEqual(quote.ask_price, 190.0)
        self.assertEqual(quote.bid_size, 10)
        self.assertEqual(quote.ask_size, 12)

    @patch("clients.requests.get")
    def test_stream_snapshots_yields_parsed_events(self, mock_get):
        response = Mock()
        response.raise_for_status.return_value = None
        response.iter_lines.return_value = [
            "id: 1",
            "retry: 3000",
            "data: {\"timestamp\": 1.0, \"snapshots\": {\"AAPL\": {}}}",
            "",
        ]

        ctx = MagicMock()
        ctx.__enter__.return_value = response
        ctx.__exit__.return_value = False
        mock_get.return_value = ctx

        events = list(MarketDataClient(base_url="http://example.com").stream_snapshots(["AAPL"]))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], "1")
        self.assertEqual(events[0]["retry"], 3000)
        self.assertEqual(events[0]["payload"]["snapshots"], {"AAPL": {}})

    @patch("clients.requests.get")
    def test_stream_snapshots_skips_malformed_payloads(self, mock_get):
        response = Mock()
        response.raise_for_status.return_value = None
        response.iter_lines.return_value = [
            "data: not-json",
            "",
            "data: {\"snapshots\": {\"AAPL\": {}}}",
            "",
        ]

        ctx = MagicMock()
        ctx.__enter__.return_value = response
        ctx.__exit__.return_value = False
        mock_get.return_value = ctx

        events = list(MarketDataClient(base_url="http://example.com").stream_snapshots(["AAPL"]))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["snapshots"], {"AAPL": {}})

    @patch("clients.requests.get")
    def test_get_quote_raises_lookup_error_on_404(self, mock_get):
        response = Mock()
        response.status_code = 404
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        with self.assertRaises(LookupError):
            MarketDataClient(base_url="http://example.com").get_quote("AAPL")


class OrderStoreClientTests(unittest.TestCase):
    @patch("clients.requests.get")
    def test_scan_orders_sends_service_headers(self, mock_get):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"orders": []}
        mock_get.return_value = response

        with patch.dict("clients.os.environ", {"SERVICE_AUTH_KEY": "svc-key"}):
            from importlib import reload

            import clients as clients_module

            reload(clients_module)
            client = clients_module.OrderStoreClient(base_url="http://example.com")
            client.scan_orders()

        _, kwargs = mock_get.call_args
        self.assertEqual(kwargs["headers"], {"X-Service-Key": "svc-key"})

    @patch("clients.requests.post")
    def test_post_transaction_sends_rich_ledger_fields(self, mock_post):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"ok": True}
        mock_post.return_value = response

        client = OrderStoreClient(base_url="http://example.com")
        client.post_transaction(
            account_id="acct-1",
            type="TRADE",
            amount=-505.0,
            transaction_id="tx-1",
            status="PENDING",
            symbol="AAPL",
            quantity=5.0,
            price=101.0,
            order_id="AAPL-123",
            order_type="MARKET",
        )

        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs["json"]["status"], "PENDING")
        self.assertEqual(kwargs["json"]["symbol"], "AAPL")
        self.assertEqual(kwargs["json"]["quantity"], 5.0)
        self.assertEqual(kwargs["json"]["price"], 101.0)
        self.assertEqual(kwargs["json"]["order_id"], "AAPL-123")
        self.assertEqual(kwargs["json"]["order_type"], "MARKET")

    @patch("clients.requests.patch")
    def test_settle_transaction_patches_order_transaction(self, mock_patch):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"total": 1}
        mock_patch.return_value = response

        client = OrderStoreClient(base_url="http://example.com")
        client.settle_transaction(
            account_id="acct-1",
            order_id="AAPL-123",
            status="COMPLETED",
            price=101.0,
            amount=-505.0,
        )

        _, kwargs = mock_patch.call_args
        self.assertEqual(kwargs["json"]["account_id"], "acct-1")
        self.assertEqual(kwargs["json"]["order_id"], "AAPL-123")
        self.assertEqual(kwargs["json"]["status"], "COMPLETED")
        self.assertEqual(kwargs["json"]["price"], 101.0)
        self.assertEqual(kwargs["json"]["amount"], -505.0)

    @patch("clients.requests.patch")
    def test_settle_transaction_sends_service_headers(self, mock_patch):
        response = Mock()
        response.raise_for_status.return_value = None
        response.status_code = 200
        response.json.return_value = {"total": 1}
        mock_patch.return_value = response

        with patch.dict("clients.os.environ", {"SERVICE_AUTH_KEY": "svc-key"}):
            from importlib import reload

            import clients as clients_module

            reload(clients_module)
            client = clients_module.OrderStoreClient(base_url="http://example.com")
            client.settle_transaction(
                account_id="acct-1",
                order_id="AAPL-123",
                status="COMPLETED",
            )

        _, kwargs = mock_patch.call_args
        self.assertEqual(kwargs["headers"], {"X-Service-Key": "svc-key"})

    @patch("clients.requests.get")
    def test_get_order_returns_order_object(self, mock_get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "ticker": "AAPL",
            "status": "PENDING",
            "timestamp": 1744675200000000,
            "user_id": "user-1",
            "account_id": "acct-1",
            "side": "BUY",
            "order_type": "LIMIT",
            "quantity": 3.0,
            "limit_price": 185.25,
            "filled_qty": 1.0,
        }
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        order = OrderStoreClient(base_url="http://example.com").get_order("AAPL", "PENDING", 1744675200000000)

        self.assertIsNotNone(order)
        self.assertEqual(order.ticker, "AAPL")
        self.assertEqual(order.status, "PENDING")
        self.assertEqual(order.qty, 3.0)
        self.assertEqual(order.limit_price, 185.25)

    @patch("clients.requests.get")
    def test_get_order_returns_none_on_404(self, mock_get):
        response = Mock()
        response.status_code = 404
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        order = OrderStoreClient(base_url="http://example.com").get_order("AAPL", "PENDING", 123)

        self.assertIsNone(order)

    @patch("clients.requests.delete")
    def test_delete_order_returns_true_on_success(self, mock_delete):
        response = Mock()
        response.status_code = 204
        response.raise_for_status.return_value = None
        mock_delete.return_value = response

        deleted = OrderStoreClient(base_url="http://example.com").delete_order("AAPL", "PENDING", 123)

        self.assertTrue(deleted)

    @patch("clients.requests.delete")
    def test_delete_order_returns_false_on_404(self, mock_delete):
        response = Mock()
        response.status_code = 404
        response.raise_for_status.return_value = None
        mock_delete.return_value = response

        deleted = OrderStoreClient(base_url="http://example.com").delete_order("AAPL", "PENDING", 123)

        self.assertFalse(deleted)


if __name__ == "__main__":
    unittest.main()
