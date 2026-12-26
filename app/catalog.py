from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from .db import Page, StaffKey, connect, require_staff
from .models import Bouquet, Customer, Identifier, Product


catalog = APIRouter(prefix="/api", tags=["Каталог"])
staff = APIRouter(prefix="/api", dependencies=[Depends(require_staff)], tags=["Справочники"])
Paging = Annotated[Page, Depends()]


FLOWERS = """
    SELECT f.id, f.name, f.price, f.active,
           CASE WHEN f.active THEN coalesce(stock.available, 0) ELSE 0 END AS available
    FROM flowers f
    LEFT JOIN (
        SELECT si.flower_id, sum(ib.quantity - ib.reserved) AS available
        FROM inventory_batches ib
        JOIN supply_items si ON si.id = ib.supply_item_id
        WHERE ib.expires_at > CURRENT_TIMESTAMP
        GROUP BY si.flower_id
    ) AS stock ON stock.flower_id = f.id
"""

BOUQUETS = f"""
    SELECT b.id, b.name, b.price, b.active,
           CASE WHEN b.active THEN coalesce(min(f.available / bi.quantity), 0)
                ELSE 0 END AS available,
           coalesce(json_agg(json_build_object(
               'flower_id', f.id, 'name', f.name, 'quantity', bi.quantity
           ) ORDER BY f.id) FILTER (WHERE f.id IS NOT NULL), '[]'::json) AS composition
    FROM bouquets b
    LEFT JOIN bouquet_items bi ON bi.bouquet_id = b.id
    LEFT JOIN ({FLOWERS}) f ON f.id = bi.flower_id
    GROUP BY b.id
"""


def products(query: str, page: Page, include_inactive: bool, key: str | None):
    if include_inactive:
        require_staff(key)
    with connect() as db:
        return page.read(
            db,
            f"SELECT * FROM ({query}) AS products WHERE active OR %s",
            search=("name",),
            fields=("id", "name", "price", "available"),
            params=(include_inactive,),
        )


@catalog.get("/flowers", summary="Цветы и доступное количество стеблей")
def flowers(page: Paging, key: StaffKey, include_inactive: bool = False):
    return products(FLOWERS, page, include_inactive, key)


@catalog.get("/bouquets", summary="Готовые букеты с составом и доступным количеством")
def bouquets(page: Paging, key: StaffKey, include_inactive: bool = False):
    return products(BOUQUETS, page, include_inactive, key)


def existing(row):
    if row is None:
        raise HTTPException(404, "Запись не найдена")
    return row


@staff.post("/flowers", status_code=201, summary="Добавить цветок")
def create_flower(product: Product):
    with connect() as db:
        return db.execute(
            "INSERT INTO flowers(name, price, active) VALUES (%s, %s, %s) RETURNING *",
            (product.name, product.price, product.active),
        ).fetchone()


@staff.put("/flowers/{flower_id}", summary="Изменить цветок")
def update_flower(flower_id: Identifier, product: Product):
    with connect() as db:
        return existing(db.execute(
            "UPDATE flowers SET name = %s, price = %s, active = %s WHERE id = %s RETURNING *",
            (product.name, product.price, product.active, flower_id),
        ).fetchone())


@staff.delete("/flowers/{flower_id}", summary="Убрать цветок из продажи")
def archive_flower(flower_id: Identifier):
    with connect() as db:
        return existing(db.execute(
            "UPDATE flowers SET active = false WHERE id = %s RETURNING id, active", (flower_id,)
        ).fetchone())


def save_bouquet(product: Bouquet, bouquet_id: int | None):
    with connect() as db:
        values = (product.name, product.price, product.active)
        if bouquet_id is None:
            row = db.execute(
                "INSERT INTO bouquets(name, price, active) VALUES (%s, %s, %s) RETURNING id",
                values,
            ).fetchone()
            bouquet_id = row["id"]
        else:
            existing(db.execute(
                "UPDATE bouquets SET name = %s, price = %s, active = %s WHERE id = %s RETURNING id",
                (*values, bouquet_id),
            ).fetchone())
            db.execute("DELETE FROM bouquet_items WHERE bouquet_id = %s", (bouquet_id,))
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO bouquet_items(bouquet_id, flower_id, quantity) VALUES (%s, %s, %s)",
                [(bouquet_id, item.flower_id, item.quantity) for item in product.composition],
            )
        return db.execute(BOUQUETS + " HAVING b.id = %s", (bouquet_id,)).fetchone()


@staff.post("/bouquets", status_code=201, summary="Создать букет и рецепт")
def create_bouquet(product: Bouquet):
    return save_bouquet(product, None)


@staff.put("/bouquets/{bouquet_id}", summary="Заменить параметры и состав букета")
def update_bouquet(bouquet_id: Identifier, product: Bouquet):
    return save_bouquet(product, bouquet_id)


@staff.delete("/bouquets/{bouquet_id}", summary="Убрать букет из продажи")
def archive_bouquet(bouquet_id: Identifier):
    with connect() as db:
        return existing(db.execute(
            "UPDATE bouquets SET active = false WHERE id = %s RETURNING id, active", (bouquet_id,)
        ).fetchone())


@staff.get("/customers", summary="Клиенты магазина")
def customers(page: Paging):
    with connect() as db:
        return page.read(db, "SELECT id, name, phone FROM customers",
                         search=("name", "phone"), fields=("id", "name", "phone"))


@staff.post("/customers", status_code=201, summary="Создать клиента")
def create_customer(customer: Customer):
    with connect() as db:
        return db.execute(
            "INSERT INTO customers(name, phone) VALUES (%s, %s) RETURNING *",
            (customer.name, customer.phone),
        ).fetchone()


@staff.put("/customers/{customer_id}", summary="Изменить данные клиента")
def update_customer(customer_id: Identifier, customer: Customer):
    with connect() as db:
        return existing(db.execute(
            "UPDATE customers SET name = %s, phone = %s WHERE id = %s RETURNING *",
            (customer.name, customer.phone, customer_id),
        ).fetchone())


@staff.delete("/customers/{customer_id}", summary="Удалить клиента без заказов")
def delete_customer(customer_id: Identifier):
    with connect() as db:
        return existing(db.execute(
            "DELETE FROM customers WHERE id = %s RETURNING id", (customer_id,)
        ).fetchone())


@catalog.get("/partners", summary="Партнёры доставки и маркетплейсы")
def partners(page: Paging):
    with connect() as db:
        return page.read(db, "SELECT id, name, commission_pct, delivery_fee FROM delivery_partners",
                         search=("name",), fields=("id", "name", "delivery_fee", "commission_pct"))


@staff.get("/employees", summary="Сотрудники")
def employees(page: Paging):
    with connect() as db:
        return page.read(db, "SELECT id, name FROM employees", search=("name",), fields=("id", "name"))


@staff.get("/suppliers", summary="Поставщики цветов")
def suppliers(page: Paging):
    with connect() as db:
        return page.read(db, "SELECT id, name FROM suppliers", search=("name",), fields=("id", "name"))
