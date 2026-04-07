import unittest
from unittest.mock import Mock, patch

from clients import MarketDataClient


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


if __name__ == "__main__":
    unittest.main()
