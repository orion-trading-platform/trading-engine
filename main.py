from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from models import Order, OrderStatus, OrderType
from worker import build_engine

app = FastAPI(title="Trading Engine API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class FrontendOrderRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=10)
    user_id: str
    account_id: str
    side: str
    type: str
    qty: float = Field(..., gt=0)
    limit_price: float | None = Field(default=None, ge=0)


def _status_for_frontend(report):
    final_status = report["final_status"]
    if final_status == OrderStatus.FILLED:
        return "filled"
    if final_status == OrderStatus.PARTIALLY_FILLED:
        return "partially_filled"
    if report["rejection_reason"]:
        return "rejected"
    return "pending"


def _serialize_report(report):
    order = report["order"]
    fills = report["fills"]
    filled_value = sum(fill.fill_price * fill.fill_qty for fill in fills)
    executed_price = order.avg_fill_price or (fills[0].fill_price if fills else 0.0)
    timestamp = datetime.fromtimestamp(order.created_us / 1_000_000, tz=timezone.utc).isoformat()

    return {
        "orderId": order.get_row_key(),
        "status": _status_for_frontend(report),
        "symbol": order.ticker,
        "side": order.side,
        "type": order.order_type.lower(),
        "qty": order.qty,
        "executedPrice": executed_price,
        "totalAmount": filled_value,
        "timestamp": timestamp,
        "residualQty": report["residual_qty"],
        "rejectionReason": report["rejection_reason"],
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.delete("/api/orders/{ticker}/{timestamp}")
def cancel_order(ticker: str, timestamp: int):
    engine = build_engine()
    order = engine.order_store.get_order(ticker, None, timestamp)

    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    if order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED):
        raise HTTPException(
            status_code=409,
            detail=f"Order cannot be cancelled — current status: {order.status}",
        )

    engine._reject_order(order)
    engine._post_failed_transaction(order, "Order cancelled.")

    return {
        "orderId": order.get_row_key(),
        "status": "cancelled",
        "symbol": order.ticker,
        "timestamp": timestamp,
    }


@app.post("/api/orders")
def create_order(payload: FrontendOrderRequest):
    order_type = payload.type.upper()
    limit_price = payload.limit_price if order_type == OrderType.LIMIT else None

    order = Order(
        ticker=payload.symbol.upper(),
        u_id=payload.user_id,
        acc_id=payload.account_id,
        side=payload.side.upper(),
        order_type=order_type,
        qty=payload.qty,
        limit_price=limit_price,
    )

    report = build_engine().process_new_order(order)
    return _serialize_report(report)
