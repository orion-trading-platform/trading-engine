"""
Core class implementations

TABLE_ORDERS:  {TICKER}#{STATUS}#{MICROSECOND_TS}
Fields: u_id, side, qty, limit_price
"""

import time


class OrderSide:
    BUY  = "BUY"
    SELL = "SELL"


class OrderType:
    MARKET = "MARKET"
    LIMIT  = "LIMIT"


class OrderStatus:
    PENDING          = "PENDING"           # accepted, not yet touched by engine
    PARTIALLY_FILLED = "PARTIALLY_FILLED"  # some qty filled, remainder resting
    FILLED           = "FILLED"            # fully executed
    CANCELLED        = "CANCELLED"         # voided before full fill



class Quote:
    """
    Latest quote snapshot for a single ticker.

    Fields:
    bid_price / bid_size  : best bid
    ask_price / ask_size  : best ask
    last_price            : last trade price (reference for market orders)
    """

    def __init__(
        self,
        ticker,
        bid_price,
        bid_size,
        ask_price,
        ask_size,
        last_price,
        timestamp_us=None,
    ):
        self.ticker = ticker
        self.bid_price = bid_price
        self.bid_size = bid_size
        self.ask_price = ask_price
        self.ask_size = ask_size
        self.last_price = last_price
        self.timestamp_us = timestamp_us if timestamp_us is not None else time.time_ns() // 1_000

    def get_spread(self):
        return self.ask_price - self.bid_price

    def get_mid_price(self):
        return (self.bid_price + self.ask_price) / 2

class Order:
    """
    Represents a single user order, mapped to TABLE_ORDERS.

    Row key: {ticker}#{status}#{created_us}
    """

    def __init__(
        self,
        ticker,
        u_id,
        side,
        order_type,
        qty,
        limit_price=None,
        status=None,
        filled_qty=None,
        avg_fill_price=None,
        created_us=None,
        acc_id=None,  # TODO: pending DB team — include acc_id in POST /orders and GET /orders/active
    ):

        self.ticker = ticker
        self.u_id = u_id
        self.acc_id = acc_id
        self.side = side
        self.order_type = order_type
        self.qty = qty
        self.limit_price = limit_price
        self.status = status if status is not None else OrderStatus.PENDING
        self.filled_qty = filled_qty if filled_qty is not None else 0
        self.avg_fill_price = avg_fill_price
        self.created_us = created_us if created_us is not None else time.time_ns() // 1_000

        if self.order_type == OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT order requires a limit_price.")
        if self.order_type == OrderType.MARKET and self.limit_price is not None:
            raise ValueError("MARKET order cannot have limit_price.")

    def get_remaining_qty(self):
        return self.qty - self.filled_qty

    def get_row_key(self):
        return f"{self.ticker}#{self.status}#{self.created_us}"


class Fill:
    """A single (partial) fill event produced during order matching."""

    def __init__(self, order_row_key, fill_price, fill_qty, timestamp_us=None):
        self.order_row_key = order_row_key
        self.fill_price = fill_price
        self.fill_qty = fill_qty
        self.timestamp_us = timestamp_us if timestamp_us is not None else time.time_ns() // 1_000
