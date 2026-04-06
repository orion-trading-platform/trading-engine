import logging

from models import Fill, OrderSide, OrderStatus, OrderType

logger = logging.getLogger(__name__)


def make_report(order, fills, residual_qty, final_status, rejection_reason=None):
    total_filled_qty = sum((fill.fill_qty for fill in fills), 0)
    return {
        "order": order,
        "fills": fills,
        "residual_qty": residual_qty,
        "final_status": final_status,
        "rejection_reason": rejection_reason,
        "total_filled_qty": total_filled_qty,
    }


def is_marketable(order, quote):
    """Return True when an order can execute at the current quote."""
    if order.order_type == OrderType.MARKET:
        return quote.ask_size > 0 if order.side == OrderSide.BUY else quote.bid_size > 0

    if order.limit_price is None:
        return False

    if order.side == OrderSide.BUY:
        return order.limit_price >= quote.ask_price and quote.ask_size > 0
    return order.limit_price <= quote.bid_price and quote.bid_size > 0


def compute_fill(order, quote):
    """Return one top-of-book fill or None."""
    if not is_marketable(order, quote):
        return None

    if order.side == OrderSide.BUY:
        fill_price = quote.ask_price
        available_qty = quote.ask_size
    else:
        fill_price = quote.bid_price
        available_qty = quote.bid_size

    fill_qty = min(order.get_remaining_qty(), available_qty)

    return Fill(
        order_row_key=order.get_row_key(),
        fill_price=fill_price,
        fill_qty=fill_qty,
    )


def determine_post_fill_status(order, fill):
    """Return status after applying a fill."""
    new_filled = order.filled_qty + fill.fill_qty
    if new_filled >= order.qty:
        return OrderStatus.FILLED
    return OrderStatus.PARTIALLY_FILLED

class TradingEngine:
    # Assuming market data and order store clients are implemented by other teams
    def __init__(self, market_data_client, order_store_client):
        self.market_data = market_data_client
        self.order_store = order_store_client

    def process_new_order(self, order):
        logger.info("New order received: %s", order.get_row_key())

        rejection = self._validate(order)
        if rejection:
            logger.warning("Order rejected: %s – %s", order.get_row_key(), rejection)
            return make_report(order, [], order.qty, OrderStatus.CANCELLED, rejection)

        order.status = OrderStatus.PENDING
        self.order_store.put_order(order)
        return self._attempt_fill(order)

    def reconcile_resting(self, ticker):
        """
        Re-evaluate all PENDING and PARTIALLY_FILLED orders for *ticker*
        against the current quote.  Call this on each new quote tick.
        """
        resting_statuses = [OrderStatus.PENDING, OrderStatus.PARTIALLY_FILLED]
        reports = []

        for status in resting_statuses:
            for order in self.order_store.scan_orders(ticker, status):
                report = self._attempt_fill(order)
                if report["fills"]:
                    reports.append(report)

        return reports

    def _attempt_fill(self, order):
        """Attempt one fill cycle for an order."""
        try:
            quote = self.market_data.get_quote(order.ticker)
        except LookupError as exc:
            logger.error("Market data unavailable for %s: %s", order.ticker, exc)
            return make_report(order, [], order.get_remaining_qty(), order.status)

        logger.debug(
            "Quote for %s – bid: %s x %s  ask: %s x %s",
            order.ticker, quote.bid_price, quote.bid_size,
            quote.ask_price, quote.ask_size,
        )
        fill = compute_fill(order, quote)

        if fill is None:
            logger.info(
                "Order %s is not marketable at current quote (limit=%s, ask=%s, bid=%s)",
                order.get_row_key(), order.limit_price, quote.ask_price, quote.bid_price,
            )
            return make_report(order, [], order.get_remaining_qty(), order.status)

        new_status = determine_post_fill_status(order, fill)
        self._apply_fill(order, fill, new_status)

        residual = order.get_remaining_qty()
        logger.info(
            "Filled %s @ %s  (status=%s, residual=%s)",
            fill.fill_qty, fill.fill_price, new_status, residual,
        )

        return make_report(order, [fill], residual, new_status)

    def _apply_fill(self, order, fill, new_status):
        """Apply fill, update VWAP, and transition status in store."""
        prev_filled = order.filled_qty

        total_value = (
            (order.avg_fill_price or 0) * prev_filled
            + fill.fill_price * fill.fill_qty
        )
        order.filled_qty += fill.fill_qty
        order.avg_fill_price = total_value / order.filled_qty

        self.order_store.update_order_status(order, new_status)

        if order.acc_id is not None:
            fill_value = fill.fill_price * fill.fill_qty

            # Update portfolio holdings
            self.order_store.update_holdings(
                acc_id=order.acc_id,
                ticker=order.ticker,
                quantity=order.filled_qty if order.side == OrderSide.BUY else -order.filled_qty,
                cost_basis=order.avg_fill_price,
            )

            # Fetch current balance version then adjust cash (negative for buys, positive for sells)
            balance_delta = -fill_value if order.side == OrderSide.BUY else fill_value
            try:
                balance_data = self.order_store.get_balance(order.acc_id)
                self.order_store.update_balance(order.acc_id, balance_delta, balance_data["version"])
            except Exception as exc:
                logger.error("Balance update failed for account %s: %s", order.acc_id, exc)

            # Record transaction in ledger
            self.order_store.post_transaction(
                account_id=order.acc_id,
                type="TRADE",
                amount=fill_value,
                transaction_id=fill.order_row_key,
            )
        else:
            logger.warning(
                "Order %s has no acc_id — skipping holdings, balance, and transaction updates.",
                order.get_row_key(),
            )

    def _validate(self, order):
        """Return rejection reason string, or None when valid."""
        if order.qty <= 0:
            return "Quantity must be positive."
        if order.order_type == OrderType.LIMIT:
            if order.limit_price is None:
                return "Limit order requires limit price."
            if order.limit_price <= 0:
                return "Limit price must be positive."
        return None
