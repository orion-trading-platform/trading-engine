import logging
import math
import time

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


def market_order_liquidity_rejection(order, quote):
    if order.order_type != OrderType.MARKET:
        return None
    if order.side == OrderSide.BUY and quote.ask_size <= 0:
        return "Market buy rejected: ask size is 0."
    if order.side == OrderSide.SELL and quote.bid_size <= 0:
        return "Market sell rejected: bid size is 0."
    return None


def _price_step(quote):
    spread = quote.get_spread()
    if spread > 0:
        return spread
    return max(abs(quote.get_mid_price()) * 0.001, 0.01)


def _impact_distance_for_qty(base_qty, target_qty):
    if target_qty <= base_qty:
        return 0.0
    return math.sqrt(target_qty / base_qty) - 1.0


def _cumulative_volume_at_distance(base_qty, distance):
    if distance <= 0:
        return base_qty
    return base_qty * (1.0 + distance) ** 2


def _average_buy_price(best_ask, price_step, base_qty, fill_qty):
    if fill_qty <= base_qty:
        return best_ask

    distance = _impact_distance_for_qty(base_qty, fill_qty)
    impact_cost = base_qty * price_step * (
        distance ** 2 + (2.0 * distance ** 3) / 3.0
    )
    total_cost = (best_ask * fill_qty) + impact_cost
    return total_cost / fill_qty


def _average_sell_price(best_bid, price_step, base_qty, fill_qty):
    if fill_qty <= base_qty:
        return best_bid

    distance = _impact_distance_for_qty(base_qty, fill_qty)
    impact_discount = base_qty * price_step * (
        distance ** 2 + (2.0 * distance ** 3) / 3.0
    )
    total_proceeds = (best_bid * fill_qty) - impact_discount
    return total_proceeds / fill_qty


def compute_fill(order, quote):
    """Return one impacted fill or None."""
    if not is_marketable(order, quote):
        return None

    if order.side == OrderSide.BUY:
        best_price = quote.ask_price
        base_qty = quote.ask_size
        average_price_fn = _average_buy_price
    else:
        best_price = quote.bid_price
        base_qty = quote.bid_size
        average_price_fn = _average_sell_price

    if base_qty <= 0:
        return None

    remaining_qty = order.get_remaining_qty()
    price_step = _price_step(quote)

    if order.order_type == OrderType.MARKET:
        fill_qty = remaining_qty
    else:
        if order.side == OrderSide.BUY:
            max_distance = max(0.0, (order.limit_price - best_price) / price_step)
        else:
            max_distance = max(0.0, (best_price - order.limit_price) / price_step)

        max_fill_qty = _cumulative_volume_at_distance(base_qty, max_distance)
        fill_qty = min(remaining_qty, max_fill_qty)

    if fill_qty <= 0:
        return None

    fill_price = average_price_fn(best_price, price_step, base_qty, fill_qty)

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


def build_transaction_id(order, fill):
    return f"{order.ticker}-{order.created_us}-{fill.timestamp_us}"


def build_order_id(order):
    return f"{order.ticker}-{order.created_us}"


def build_ledger_transaction_id(order):
    return build_order_id(order)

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
            self._post_failed_transaction(order, rejection)
            return make_report(order, [], order.qty, OrderStatus.CANCELLED, rejection)

        precheck_report = self._precheck_rejection(order)
        if precheck_report is not None:
            return precheck_report

        order.status = OrderStatus.PENDING
        self.order_store.put_order(order)
        self._post_pending_transaction(order)
        return self._attempt_fill(order)

    def _precheck_rejection(self, order):
        """
        Reject marketable orders before persistence when account constraints fail.
        If quote is unavailable or not marketable, order proceeds to normal flow.
        """
        try:
            quote = self.market_data.get_quote(order.ticker)
        except LookupError:
            return None

        liquidity_rejection = market_order_liquidity_rejection(order, quote)
        if liquidity_rejection is not None:
            logger.warning("Order %s rejected before persistence: %s", order.get_row_key(), liquidity_rejection)
            order.status = OrderStatus.CANCELLED
            self._post_failed_transaction(order, liquidity_rejection)
            return make_report(order, [], order.qty, OrderStatus.CANCELLED, liquidity_rejection)

        fill = compute_fill(order, quote)
        if fill is None:
            return None

        rejection = self._validate_fill(order, fill)
        if rejection is None:
            return None

        logger.warning("Order %s rejected before persistence: %s", order.get_row_key(), rejection)
        order.status = OrderStatus.CANCELLED
        self._post_failed_transaction(order, rejection)
        return make_report(order, [], order.qty, OrderStatus.CANCELLED, rejection)

    def poll_once(self):
        """Run one matching cycle across all active tickers."""
        reports = []
        active_orders = self.order_store.scan_orders()
        tickers = sorted({order.ticker for order in active_orders})

        for ticker in tickers:
            reports.extend(self.reconcile_resting(ticker))

        return reports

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
        liquidity_rejection = market_order_liquidity_rejection(order, quote)
        if liquidity_rejection is not None:
            logger.warning("Order %s cannot be filled: %s", order.get_row_key(), liquidity_rejection)
            self._reject_order(order)
            self._post_failed_transaction(order, liquidity_rejection)
            return make_report(order, [], order.get_remaining_qty(), order.status, liquidity_rejection)

        fill = compute_fill(order, quote)

        if fill is None:
            logger.info(
                "Order %s is not marketable at current quote (limit=%s, ask=%s, bid=%s)",
                order.get_row_key(), order.limit_price, quote.ask_price, quote.bid_price,
            )
            return make_report(order, [], order.get_remaining_qty(), order.status)

        rejection = self._validate_fill(order, fill)
        if rejection:
            logger.warning("Order %s cannot be filled: %s", order.get_row_key(), rejection)
            self._reject_order(order)
            self._post_failed_transaction(order, rejection)
            return make_report(order, [], order.get_remaining_qty(), order.status, rejection)

        new_status = determine_post_fill_status(order, fill)
        settlement_error = self._apply_fill(order, fill, new_status)

        residual = order.get_remaining_qty()
        logger.info(
            "Filled %s @ %s  (status=%s, residual=%s)",
            fill.fill_qty, fill.fill_price, new_status, residual,
        )

        return make_report(order, [fill], residual, new_status, settlement_error)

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
            current_holding = self.order_store.get_holding(order.acc_id, order.ticker)
            current_qty = current_holding.get("quantity", 0.0)
            current_cost_basis = current_holding.get("cost_basis", 0.0)

            if order.side == OrderSide.BUY:
                new_quantity = current_qty + fill.fill_qty
                total_position_cost = (current_qty * current_cost_basis) + fill_value
                new_cost_basis = total_position_cost / new_quantity if new_quantity else 0.0
            else:
                new_quantity = max(0.0, current_qty - fill.fill_qty)
                new_cost_basis = current_cost_basis if new_quantity > 0 else 0.0

            try:
                self.order_store.update_holdings(
                    acc_id=order.acc_id,
                    ticker=order.ticker,
                    quantity=new_quantity,
                    cost_basis=new_cost_basis,
                )

                # Fetch current balance version then adjust cash (negative for buys, positive for sells)
                balance_delta = -fill_value if order.side == OrderSide.BUY else fill_value
                self._update_balance_with_retry(order.acc_id, balance_delta)
                if new_status == OrderStatus.FILLED:
                    total_amount = order.avg_fill_price * order.filled_qty
                    if order.side == OrderSide.BUY:
                        total_amount = -total_amount
                    try:
                        self._settle_transaction(
                            order,
                            status="COMPLETED",
                            price=order.avg_fill_price,
                            amount=total_amount,
                        )
                    except LookupError:
                        self.order_store.post_transaction(
                            account_id=order.acc_id,
                            type="TRADE",
                            amount=total_amount,
                            transaction_id=build_ledger_transaction_id(order),
                            status="COMPLETED",
                            symbol=order.ticker,
                            quantity=order.qty,
                            price=order.avg_fill_price,
                            order_id=build_order_id(order),
                            order_type=order.order_type,
                        )
            except Exception as exc:
                failure_reason = f"Settlement failed: {exc}"
                logger.error(
                    "Settlement failed for account %s on order %s: %s",
                    order.acc_id,
                    order.get_row_key(),
                    exc,
                )
                self._post_failed_transaction(order, failure_reason)
                return failure_reason
        else:
            logger.warning(
                "Order %s has no acc_id — skipping holdings, balance, and transaction updates.",
                order.get_row_key(),
            )

        return None

    def _post_failed_transaction(self, order, rejection_reason):
        """Settle a pending ledger row as rejected, or create a rejected row when none exists."""
        if order.acc_id is None:
            return
        try:
            self._settle_transaction(
                order,
                status="REJECTED",
                failure_reason=rejection_reason,
            )
            return
        except Exception:
            pass

        try:
            self.order_store.post_failed_transaction(
                account_id=order.acc_id,
                transaction_id=build_ledger_transaction_id(order),
                failure_reason=rejection_reason,
                ticker=order.ticker,
                quantity=order.qty,
                price=order.limit_price,
                order_id=build_order_id(order),
                order_type=order.order_type,
            )
        except Exception as exc:
            logger.warning("Could not post failed transaction for %s: %s", order.get_row_key(), exc)

    def _pending_price(self, order):
        if order.order_type == OrderType.LIMIT:
            return order.limit_price
        return None

    def _pending_amount(self, order):
        price = self._pending_price(order)
        if price is None:
            return 0.0
        gross = price * order.qty
        return -gross if order.side == OrderSide.BUY else gross

    def _post_pending_transaction(self, order):
        if order.acc_id is None:
            return
        try:
            self.order_store.post_transaction(
                account_id=order.acc_id,
                type="TRADE",
                amount=self._pending_amount(order),
                transaction_id=build_ledger_transaction_id(order),
                status="PENDING",
                symbol=order.ticker,
                quantity=order.qty,
                price=self._pending_price(order),
                order_id=build_order_id(order),
                order_type=order.order_type,
            )
        except Exception as exc:
            logger.warning("Could not post pending transaction for %s: %s", order.get_row_key(), exc)

    def _settle_transaction(self, order, status, price=None, amount=None, failure_reason=None):
        if order.acc_id is None:
            return None
        return self.order_store.settle_transaction(
            account_id=order.acc_id,
            order_id=build_order_id(order),
            status=status,
            price=price,
            amount=amount,
            failure_reason=failure_reason,
        )

    def _reject_order(self, order):
        """Mark an order as cancelled so it is no longer treated as active."""
        old_status = order.status

        if old_status == OrderStatus.CANCELLED:
            return

        try:
            self.order_store.update_order_status(order, OrderStatus.CANCELLED)
            return
        except Exception:
            # Some backends may not support CANCELLED transitions yet.
            pass

        order.status = OrderStatus.CANCELLED
        try:
            self.order_store.delete_order(order.ticker, old_status, order.created_us)
        except Exception:
            # Best effort: preserve cancelled status locally.
            pass

    def _validate(self, order):
        """Return rejection reason string, or None when valid."""
        if order.qty <= 0:
            return "Quantity must be positive."
        if order.order_type not in (OrderType.MARKET, OrderType.LIMIT):
            return f"Unsupported order type: {order.order_type}"
        if order.order_type == OrderType.LIMIT:
            if order.limit_price is None:
                return "Limit order requires limit price."
            if order.limit_price <= 0:
                return "Limit price must be positive."
        return None

    def _validate_fill(self, order, fill):
        if order.acc_id is None:
            return "Account ID is required."

        if order.side == OrderSide.BUY:
            try:
                balance = self.order_store.get_balance(order.acc_id)
            except LookupError as exc:
                return str(exc)

            required_cash = fill.fill_price * fill.fill_qty
            if float(balance["balance"]) + 1e-9 < required_cash:
                return "Insufficient funds."
            return None

        holding = self.order_store.get_holding(order.acc_id, order.ticker)
        if holding.get("quantity", 0.0) + 1e-9 < fill.fill_qty:
            return "Insufficient shares."
        return None

    def _update_balance_with_retry(self, account_id, balance_delta, max_attempts=3):
        last_error = None
        for _ in range(max_attempts):
            balance_data = self.order_store.get_balance(account_id)
            try:
                return self.order_store.update_balance(
                    account_id,
                    balance_delta,
                    balance_data["version"],
                )
            except RuntimeError as exc:
                last_error = exc
                if "Version conflict" not in str(exc):
                    raise
            except Exception as exc:
                response = getattr(exc, "response", None)
                if response is None or response.status_code != 409:
                    raise
                last_error = exc

        if last_error is not None:
            raise last_error
