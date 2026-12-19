import logging
import os
import time

import httpx
from fastapi import FastAPI, HTTPException
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from app.telemetry import orders_created, orders_started, payment_duration, payments_declined

log = logging.getLogger("checkout")
app = FastAPI(title="checkout")
pool = ConnectionPool(os.environ.get("DATABASE_URL", "postgresql://localhost/checkout"), max_size=10)
PAYMENTS_URL = os.environ.get("PAYMENTS_URL", "https://payments.internal.example.com")
DECLINE_REASONS = {"insufficient_funds", "fraud_suspected", "card_expired"}


class Order(BaseModel):
    user_id: str
    items: list[str]
    amount: float
    payment_method: str  # card | pix | boleto


@app.post("/checkout")
async def checkout(order: Order):
    if not order.items:
        raise HTTPException(status_code=400, detail="empty cart")
    attrs = {"checkout.payment.method": order.payment_method}
    orders_started.add(1, attrs)
    start = time.perf_counter()
    error_type = None
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.post(f"{PAYMENTS_URL}/v1/charges",
                                     json={"amount": order.amount, "method": order.payment_method})
    except httpx.HTTPError as e:
        error_type = type(e).__name__
        raise HTTPException(status_code=502, detail="payment unavailable")
    finally:
        extra = {"error.type": error_type} if error_type else {}
        payment_duration.record(time.perf_counter() - start, {**attrs, **extra})
    if resp.status_code == 402:
        reason = resp.json().get("reason")
        payments_declined.add(1, {**attrs, "checkout.decline.reason": reason if reason in DECLINE_REASONS else "other"})
        raise HTTPException(status_code=402, detail="payment declined")
    resp.raise_for_status()
    with pool.connection() as conn:
        row = conn.execute("INSERT INTO orders (user_id, amount, method) VALUES (%s, %s, %s) RETURNING id",
                           (order.user_id, order.amount, order.payment_method)).fetchone()
    orders_created.add(1, attrs)
    log.info("order created", extra={"order.id": row[0]})
    return {"order_id": row[0]}


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    with pool.connection() as conn:
        row = conn.execute("SELECT id, amount FROM orders WHERE id = %s", (order_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return {"id": row[0], "amount": row[1]}


@app.get("/healthz")
def healthz():
    return {"ok": True}
