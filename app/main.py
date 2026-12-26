import logging
from typing import Annotated
from uuid import uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg import sql
from psycopg.types.json import Jsonb

from . import accounts, catalog
from .db import Page, StaffKey, connect, db_error, require_staff
from .models import (
    Channel, Fulfillment, Identifier, MarketplaceOrder, Order, OrderStatus, StatusChange, Supply, WriteOff,
)
from .swagger import ShopAPI


app = ShopAPI(
    title="Лепесток · API цветочного магазина",
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
    swagger_ui_parameters={"filter": True, "defaultModelsExpandDepth": -1},
    description=(
        "1. Проверьте остатки в `GET /api/bouquets`. Для операций сотрудника "
        "нажмите **Authorize** и введите значение `STAFF_KEY` из `.env`.\n"
        "2. Откройте `POST /api/orders`, выберите пример, нажмите **Try it out** и **Execute**. "
        "Для заказа партнёра используйте `POST /api/marketplace/orders`.\n"
        "3. Скопируйте `id` из чека в `PATCH /api/orders/{order_id}/status`.\n\n"
        "Время без часового пояса интерпретируется по Москве. Цены в рублях. "
        "Оплата учебная. Заказы и изменения склада сохраняются в базе."
    ),
)
app.include_router(catalog.catalog)
app.include_router(catalog.staff)
app.include_router(accounts.router)
staff = APIRouter(prefix="/api", dependencies=[Depends(require_staff)])
Paging = Annotated[Page, Depends()]


@app.exception_handler(psycopg.Error)
async def handle_db_error(request: Request, exc: psycopg.Error):
    error = db_error(exc)
    if error.status_code >= 500:
        logging.error("Ошибка PostgreSQL при запросе %s (%s)", request.url.path, exc.sqlstate)
    return JSONResponse({"detail": error.detail}, status_code=error.status_code)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError):
    errors = []
    for error in exc.errors():
        field = ".".join(map(str, error["loc"][1:])) or "запрос"
        if error["type"] == "value_error":
            message = error["msg"].removeprefix("Value error, ")
        else:
            message = {
                "missing": "Обязательное поле",
                "extra_forbidden": "Неизвестное поле",
                "too_short": "Недостаточно элементов",
                "greater_than": "Значение слишком мало",
                "string_too_long": "Слишком длинное значение",
            }.get(error["type"], "Проверьте значение")
        errors.append(f"{field} — {message}")
    return JSONResponse({"detail": ". ".join(errors)}, status_code=422)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url=app.docs_url)


@app.get("/api/health", tags=["Система"], summary="Готовность базы и приложения")
def health():
    with connect() as db:
        db.execute("SELECT id FROM flowers LIMIT 1")
    return {"status": "ok"}


ORDER_QUERY = """
    SELECT o.*, c.name AS customer_name, c.phone AS customer_phone,
           e.name AS employee_name, p.name AS partner_name,
           pay.amount AS total, pay.method, pay.status AS payment_status,
           to_json(d) AS delivery, lines.items
    FROM orders o
    JOIN payments pay ON pay.order_id = o.id
    LEFT JOIN customers c ON c.id = o.customer_id
    LEFT JOIN employees e ON e.id = o.employee_id
    LEFT JOIN delivery_partners p ON p.id = o.partner_id
    LEFT JOIN deliveries d ON d.order_id = o.id
    LEFT JOIN (
        SELECT oi.order_id,
               json_agg(to_jsonb(oi) || jsonb_build_object('name', coalesce(f.name, b.name))
                        ORDER BY oi.id) AS items
        FROM order_items oi
        LEFT JOIN flowers f ON f.id = oi.flower_id
        LEFT JOIN bouquets b ON b.id = oi.bouquet_id
        GROUP BY oi.order_id
    ) AS lines ON lines.order_id = o.id
"""


@app.post("/api/orders", status_code=201, tags=["Заказы"], summary="Оформить и оплатить заказ")
def create_order(order: Order, key: StaffKey, buyer_session: accounts.Session = None):
    """Прямые заказы (`web`) доступны без ключа. Для кассы (`store`) нужен ключ сотрудника.

    Оплата и вызов партнёра моделируются локально. Позиции с flower_id позволяют
    собрать собственный букет. Сумму, комиссию и резерв вычисляет PostgreSQL.
    """
    if order.channel == "store" or order.employee_id is not None:
        require_staff(key)
    return _place_order(order, buyer_session)


@staff.post("/marketplace/orders", status_code=201, tags=["Маркетплейс"],
            summary="Имитировать входящий заказ с маркетплейса")
def marketplace_order(order: MarketplaceOrder):
    """Принимает оплаченный предзаказ. Если внешний номер не указан, создаёт его для демонстрации."""
    return _place_order(order)


def _place_order(order: Order | MarketplaceOrder, buyer_session: accounts.Session = None):
    payload = order.model_dump(mode="json", exclude_none=True, exclude={"expected_total"})
    if order.channel == "marketplace" and order.external_id is None:
        payload["external_id"] = "MP-" + uuid4().hex
    with connect() as db:
        order_id = db.execute(
            "SELECT create_order(%s) AS id", (Jsonb(payload),)
        ).fetchone()["id"]
        receipt = db.execute("""
            SELECT o.id, o.status, o.channel, o.fulfillment, o.subtotal, o.external_id,
                   o.scheduled_at, p.amount AS total, p.method, p.status AS payment_status
            FROM orders o JOIN payments p ON p.order_id = o.id WHERE o.id = %s
        """, (order_id,)).fetchone()
        if order.expected_total is not None and receipt["total"] != order.expected_total:
            raise HTTPException(409, "Цена изменилась. Проверьте сумму заказа и повторите запрос.")
        if order.channel != "web":
            receipt["claim_code"] = accounts.issue_code(db, order_id)
        else:
            accounts.attach_receipt(db, receipt, buyer_session, order.customer.phone)
        return receipt


@staff.post("/orders/{order_id}/code", tags=["Заказы"], summary="Заменить код привязки чека")
def issue_receipt_code(order_id: Identifier):
    with connect() as db:
        return {"claim_code": accounts.issue_code(db, order_id)}


@staff.get("/orders", tags=["Заказы"], summary="Найти заказы по номеру, имени или телефону")
def list_orders(
    page: Paging,
    status: OrderStatus | None = None,
    channel: Channel | None = None,
    fulfillment: Fulfillment | None = None,
):
    with connect() as db:
        return page.read(
            db,
            ORDER_QUERY + """
                WHERE (%s::text IS NULL OR o.status = %s)
                  AND (%s::text IS NULL OR o.channel = %s)
                  AND (%s::text IS NULL OR o.fulfillment = %s)
            """,
            params=(status, status, channel, channel, fulfillment, fulfillment),
            search=("id", "customer_name", "customer_phone", "external_id"),
            fields=("id", "created_at", "scheduled_at", "total", "status", "customer_name"),
            default_sort="-id",
        )


@staff.get("/orders/{order_id}", tags=["Заказы"], summary="Получить карточку заказа")
def get_order(order_id: Identifier):
    with connect() as db:
        return catalog.existing(db.execute(ORDER_QUERY + " WHERE o.id = %s", (order_id,)).fetchone())


@staff.patch("/orders/{order_id}/status", tags=["Заказы"], summary="Изменить статус или отменить заказ")
def change_status(order_id: Identifier, change: StatusChange):
    """Самовывоз проходит этапы `new → assembling → ready → completed`.
    Для доставки после `ready` нужен `in_transit`. Отмена возможна только из `new`.
    Идентификаторы сотрудников доступны в `GET /api/employees`.
    """
    with connect() as db:
        db.execute(
            "SELECT advance_order(%s, %s, %s)", (order_id, change.status, change.employee_id)
        )
        return db.execute(ORDER_QUERY + " WHERE o.id = %s", (order_id,)).fetchone()


@staff.get("/inventory", tags=["Склад"], summary="Партии цветов и резервы")
def inventory(page: Paging):
    with connect() as db:
        return page.read(
            db,
            """
                SELECT ib.id, si.flower_id, f.name AS flower_name, ib.quantity, ib.reserved,
                       ib.expires_at, si.unit_cost, s.received_at, p.name AS supplier_name,
                       CASE WHEN ib.expires_at > CURRENT_TIMESTAMP
                            THEN ib.quantity - ib.reserved ELSE 0 END AS available
                FROM inventory_batches ib
                JOIN supply_items si ON si.id = ib.supply_item_id
                JOIN supplies s ON s.id = si.supply_id
                JOIN suppliers p ON p.id = s.supplier_id
                JOIN flowers f ON f.id = si.flower_id
            """,
            search=("flower_name", "supplier_name"),
            fields=("id", "flower_name", "quantity", "reserved", "expires_at", "available"),
            default_sort="-id",
        )


@staff.post("/supplies", status_code=201, tags=["Склад"], summary="Принять поставку целиком")
def receive_supply(supply: Supply):
    """Загрузка до 1000 позиций одной транзакцией. Ошибка в любой строке отменяет всю поставку."""
    data = supply.model_dump(mode="json")
    with connect() as db:
        return db.execute(
            "SELECT receive_supply(%s, %s) AS id", (supply.supplier_id, Jsonb(data["items"]))
        ).fetchone()


@staff.post("/write-offs", tags=["Склад"], summary="Списать цветы из партии")
def write_off(entry: WriteOff):
    """Подставьте batch_id из GET /api/inventory. Списать можно только свободный остаток партии."""
    with connect() as db:
        db.execute(
            "SELECT write_off(%s, %s, %s)", (entry.batch_id, entry.quantity, entry.reason)
        )
        return db.execute(
            "SELECT id, quantity, reserved FROM inventory_batches WHERE id = %s", (entry.batch_id,)
        ).fetchone()


@staff.get("/reports/{number}", tags=["Отчёты"], summary="Результаты одного из восьми отчётов")
def report(
    number: int,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
):
    """1 — недельные продажи, 2 — сроки доставки, 3 — популярность букетов,
    4 — расход цветов, 5 — остатки, 6 — ближайшие выдачи, 7 — постоянные клиенты,
    8 — цветы без продаж за сутки. Перед просмотром отчёта 1 выполните
    `POST /api/reports/refresh`.
    """
    if number not in range(1, 9):
        raise HTTPException(404, "Нет такого отчёта")
    order = sql.SQL('ORDER BY "Неделя" DESC, "Канал"') if number == 1 else sql.SQL("")
    query = sql.SQL("""
        WITH results AS (SELECT * FROM {report} {order})
        SELECT (SELECT count(*) FROM results) AS total,
               coalesce(json_agg(page), '[]'::json) AS items
        FROM (SELECT * FROM results LIMIT %s OFFSET %s) AS page
    """).format(report=sql.Identifier(f"report_{number}"), order=order)
    with connect() as db:
        return db.execute(query, (limit, offset)).fetchone()


@staff.post("/reports/refresh", tags=["Отчёты"], summary="Обновить материализованный отчёт продаж")
def refresh_reports():
    with connect() as db:
        db.execute("SELECT refresh_sales()")
    return {"status": "ok"}


app.include_router(staff)
