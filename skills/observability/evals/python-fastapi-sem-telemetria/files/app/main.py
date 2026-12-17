import logging
import os

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("checkout")

app = FastAPI(title="checkout")
DB_DSN = os.environ.get("DATABASE_URL", "postgresql://localhost/checkout")
PAYMENTS_URL = os.environ.get("PAYMENTS_URL", "https://payments.internal.example.com")


class Order(BaseModel):
    user_id: str
    items: list[str]
    amount: float
    payment_method: str  # card | pix | boleto


@app.post("/checkout")
async def checkout(order: Order):
    if not order.items:
        raise HTTPException(status_code=400, detail="empty cart")
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            resp = await client.post(f"{PAYMENTS_URL}/v1/charges",
                                     json={"amount": order.amount, "method": order.payment_method})
        except Exception as e:
            log.error(f"payment call failed for user {order.user_id}: {e}")
            raise HTTPException(status_code=502, detail="payment unavailable")
    if resp.status_code == 402:
        log.info(f"payment declined for user {order.user_id}")
        raise HTTPException(status_code=402, detail="payment declined")
    resp.raise_for_status()
    with psycopg.connect(DB_DSN) as conn:
        row = conn.execute(
            "INSERT INTO orders (user_id, amount, method) VALUES (%s, %s, %s) RETURNING id",
            (order.user_id, order.amount, order.payment_method),
        ).fetchone()
    log.info(f"order {row[0]} created for user {order.user_id}")
    return {"order_id": row[0]}


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    with psycopg.connect(DB_DSN) as conn:
        row = conn.execute("SELECT id, user_id, amount FROM orders WHERE id = %s", (order_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return {"id": row[0], "user_id": row[1], "amount": row[2]}


@app.get("/healthz")
def healthz():
    return {"ok": True}
