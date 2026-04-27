import argparse
import logging
import time

from dotenv import load_dotenv

load_dotenv()

from clients import MarketDataClient, OrderStoreClient
from engine import TradingEngine

logger = logging.getLogger(__name__)


def build_engine():
    return TradingEngine(MarketDataClient(), OrderStoreClient())


def _active_tickers(engine):
    active_orders = engine.order_store.scan_orders()
    order_tickers = {order.ticker.upper() for order in active_orders}

    held_tickers: set[str] = set()
    try:
        held_tickers = set(engine.order_store.list_held_tickers())
    except Exception as exc:
        # Degrade to open-orders-only if the held-tickers endpoint is unavailable
        # so the worker keeps reconciling fills instead of crashing.
        logger.warning("list_held_tickers failed, falling back to active orders: %s", exc)

    # /api/stream caps at 50 symbols per connection; trim deterministically.
    return sorted(order_tickers | held_tickers)[:50]


def _tickers_from_stream_event(event):
    payload = event.get("payload", {})
    snapshots = payload.get("snapshots", {})
    if not isinstance(snapshots, dict):
        return []
    return sorted({ticker.upper() for ticker in snapshots.keys()})


def run_stream_loop(engine=None, interval_seconds=1.0, once=False, refresh_every_events=5):
    engine = engine or build_engine()
    reports = []

    while True:
        tickers = _active_tickers(engine)
        if not tickers:
            if once:
                return reports
            time.sleep(interval_seconds)
            continue

        logger.info("Subscribing to market stream for %s ticker(s).", len(tickers))
        reconnect_requested = False
        events_seen = 0

        try:
            for event in engine.market_data.stream_snapshots(tickers):
                if event.get("event") == "error":
                    logger.warning("Market stream returned error event: %s", event.get("payload"))
                    break

                stream_tickers = _tickers_from_stream_event(event)
                cycle_reports = []
                for ticker in stream_tickers:
                    cycle_reports.extend(engine.reconcile_resting(ticker))

                if cycle_reports:
                    reports.extend(cycle_reports)
                    logger.info("Processed %s fills from market stream event.", len(cycle_reports))

                events_seen += 1
                if once:
                    return reports

                if events_seen % refresh_every_events == 0:
                    latest_tickers = _active_tickers(engine)
                    if latest_tickers != tickers:
                        reconnect_requested = True
                        break
        except Exception as exc:
            logger.exception("Market stream loop error: %s", exc)

        if once:
            return reports

        if not reconnect_requested:
            logger.info("Stream disconnected, reconnecting in %s second(s).", interval_seconds)

        time.sleep(interval_seconds)


def main():
    parser = argparse.ArgumentParser(description="Trading engine market-stream worker")
    parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Reconnect delay in seconds when stream is disconnected",
    )
    parser.add_argument("--once", action="store_true", help="Process one stream event and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    run_stream_loop(interval_seconds=args.interval, once=args.once)


if __name__ == "__main__":
    main()
