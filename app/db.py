import os
from secrets import compare_digest
from typing import Annotated

import psycopg
from fastapi import HTTPException, Query, Security
from fastapi.security import APIKeyHeader
from psycopg import sql
from psycopg.rows import dict_row


staff_header = APIKeyHeader(name="X-Staff-Key", auto_error=False)
StaffKey = Annotated[str | None, Security(staff_header)]


def require_staff(key: StaffKey) -> None:
    expected = os.getenv("STAFF_KEY")
    if not expected:
        raise HTTPException(503, "Доступ для сотрудников не настроен")
    if not key or not compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, "Укажите действующий ключ сотрудника")


def connect():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "Подключение к базе не настроено")
    db = psycopg.connect(
        dsn,
        row_factory=dict_row,
        connect_timeout=5,
        options="-c timezone=Europe/Moscow -c statement_timeout=15000",
    )
    if db.info.user != "flower_app":
        db.close()
        raise HTTPException(503, "Для приложения необходима роль flower_app")
    return db


class Page:
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
        sort: Annotated[str | None, Query(description="Поле или -поле для убывания")] = None,
        q: Annotated[str, Query(max_length=150)] = "",
    ):
        self.limit = limit
        self.offset = offset
        self.sort = sort
        self.q = q.strip()
        if "\x00" in q:
            raise HTTPException(422, "Недопустимый символ в поиске")

    def read(
        self,
        db,
        query: str,
        *,
        search: tuple[str, ...],
        fields: tuple[str, ...],
        params: tuple = (),
        default_sort: str = "id",
    ):
        sort = self.sort or default_sort
        column = sort.removeprefix("-")
        if column not in fields:
            raise HTTPException(422, "Поля сортировки — " + ", ".join(fields))
        order = sql.SQL("{} {} NULLS LAST, id").format(
            sql.Identifier(column), sql.SQL("DESC" if sort.startswith("-") else "ASC")
        )
        where = sql.SQL("")
        if self.q:
            where = sql.SQL("WHERE strpos(lower(concat_ws(' ', {})), lower(%s)) > 0").format(
                sql.SQL(", ").join(map(sql.Identifier, search))
            )
            params = (*params, self.q)
        statement = sql.SQL("""
            WITH filtered AS (
                SELECT * FROM ({source}) AS rows {where}
            )
            SELECT (SELECT count(*) FROM filtered) AS total,
                   coalesce(json_agg(page), '[]'::json) AS items
            FROM (SELECT * FROM filtered ORDER BY {order} LIMIT %s OFFSET %s) AS page
        """).format(source=sql.SQL(query), where=where, order=order)
        return db.execute(statement, (*params, self.limit, self.offset)).fetchone()


def db_error(exc: psycopg.Error) -> HTTPException:
    if exc.sqlstate == "P0001":
        return HTTPException(409, exc.diag.message_primary)
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return HTTPException(409, "Запись с такими данными уже существует")
    if isinstance(exc, psycopg.errors.ForeignKeyViolation):
        return HTTPException(409, "Проверьте связанные записи и ссылки на этот объект")
    if isinstance(exc, (psycopg.IntegrityError, psycopg.DataError)):
        return HTTPException(422, "Значения не соответствуют ограничениям базы данных")
    if isinstance(exc, (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure)):
        return HTTPException(409, "Данные одновременно изменил другой пользователь. Повторите операцию")
    if isinstance(exc, psycopg.OperationalError):
        return HTTPException(503, "База данных временно недоступна")
    return HTTPException(500, "Ошибка при выполнении операции с базой данных")
