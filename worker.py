import argparse
import logging
import time

from clients import MarketDataClient, OrderStoreClient
from engine import TradingEngine


logger = logging.getLogger(__name__)


def build_engine():
    return TradingEngine(MarketDataClient(), OrderStoreClient())


def run_poll_loop(engine=None, interval_seconds=1.0, once=False):
    engine = engine or build_engine()

    while True:
        reports = engine.poll_once()
        if reports:
            logger.info("Processed %s fills in this polling cycle.", len(reports))

        if once:
            return reports

        time.sleep(interval_seconds)


def main():
    parser = argparse.ArgumentParser(description="Trading engine polling worker")
    parser.add_argument("--interval", type=float, default=1.0, help="Polling interval in seconds")
    parser.add_argument("--once", action="store_true", help="Run a single polling cycle and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    run_poll_loop(interval_seconds=args.interval, once=args.once)


if __name__ == "__main__":
    main()
