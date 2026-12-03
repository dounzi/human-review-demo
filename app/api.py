"""API HTTP des commandes."""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.db import connect
from app.models import OrderStatus
from app.service import InvalidTransition, OrderNotFound, OrderService


class CreateOrder(BaseModel):
    customer: str = Field(min_length=1)
    amount_cts: int = Field(gt=0)


class ChangeStatus(BaseModel):
    status: OrderStatus


def create_app(db_path: str = ":memory:") -> FastAPI:
    app = FastAPI(title="Orders")
    service = OrderService(connect(db_path))

    @app.post("/orders", status_code=201)
    def create_order(body: CreateOrder):
        return service.create_order(body.customer, body.amount_cts)

    @app.get("/orders/{order_id}")
    def get_order(order_id: int):
        try:
            return service.get_order(order_id)
        except OrderNotFound:
            raise HTTPException(404, "commande introuvable")

    @app.post("/orders/{order_id}/status")
    def change_status(order_id: int, body: ChangeStatus):
        try:
            return service.change_status(order_id, body.status)
        except OrderNotFound:
            raise HTTPException(404, "commande introuvable")
        except InvalidTransition as e:
            raise HTTPException(409, str(e))

    return app
