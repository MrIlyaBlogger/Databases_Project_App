from copy import deepcopy
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI


def examples(**values):
    return {key: {"summary": label, "value": data} for key, (label, data) in values.items()}


class ShopAPI(FastAPI):
    def openapi(self):
        schema = deepcopy(super().openapi())
        paths = schema["paths"]
        now = datetime.now(timezone(timedelta(hours=3))).replace(second=0, microsecond=0)

        def after(hours):
            return (now + timedelta(hours=hours)).isoformat()

        def body(path, method="post"):
            return paths["/api/" + path][method]["requestBody"]["content"]["application/json"]

        for path, method in [("orders", "post"), ("flowers", "get"), ("bouquets", "get")]:
            paths["/api/" + path][method]["security"].append({})

        customer = {"name": "Анна", "phone": "+70000000042"}
        items = [{"bouquet_id": 1, "quantity": 1}]
        pickup = {
            "customer": customer, "items": items, "fulfillment": "pickup", "scheduled_at": after(3),
        }
        delivery = {
            **pickup, "fulfillment": "delivery", "partner_id": 1,
            "delivery": {
                "recipient": customer["name"], "phone": customer["phone"],
                "address": "Москва, ул. Цветочная, 12", "until_at": after(5),
            },
        }
        body("orders")["examples"] = examples(
            pickup=("Самовывоз", {"channel": "web", **pickup}),
            delivery=("Доставка без комиссии", {"channel": "web", **delivery}),
            store=("Касса · наличные", {
                "channel": "store", "fulfillment": "store", "employee_id": 1,
                "method": "cash", "items": [{"flower_id": 1, "quantity": 3}],
            }),
        )
        body("marketplace/orders")["examples"] = examples(
            delivery=("Маркетплейс · доставка", delivery),
            pickup=("Маркетплейс · самовывоз", {**pickup, "partner_id": 1}),
        )
        body("orders/{order_id}/status", "patch")["examples"] = {
            status: {"summary": label, "value": {"status": status, "employee_id": 1}}
            for status, label in [
                ("assembling", "Начать сборку"), ("ready", "Завершить сборку"),
                ("in_transit", "Передать курьеру"), ("completed", "Подтвердить получение"),
                ("cancelled", "Отменить новый заказ"),
            ]
        }
        body("supplies")["example"] = {
            "supplier_id": 1,
            "items": [
                {"flower_id": flower, "quantity": 50, "unit_cost": cost, "expires_at": after(168)}
                for flower, cost in [(1, 200), (2, 100)]
            ],
        }
        body("write-offs")["example"] = {"batch_id": 1, "quantity": 1, "reason": "Повреждение"}
        login = {"phone": customer["phone"], "password": "demo-password"}
        body("account/register")["example"] = {"name": customer["name"], **login}
        body("account/login")["example"] = login
        for method, suffix in [("post", ""), ("put", "/{customer_id}")]:
            body("customers" + suffix, method)["example"] = customer
        return schema
