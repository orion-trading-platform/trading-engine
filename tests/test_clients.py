import unittest
from unittest.mock import Mock, patch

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


class OrderStoreClientTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
