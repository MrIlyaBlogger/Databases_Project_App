import hashlib
import secrets
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from .db import Page, connect
from .models import Contact, Form, Name

router = APIRouter(prefix="/api/account", tags=["Покупатель"])
Session = Annotated[str | None, Cookie(alias="buyer_session", include_in_schema=False)]
SESSION_DAYS = 14


class Login(Contact):
    password: SecretStr

    @field_validator("password")
    @classmethod
    def check_password(cls, value: SecretStr) -> SecretStr:
        password = value.get_secret_value()
        if not 8 <= len(password) <= 128 or not password.strip():
            raise ValueError("Пароль должен содержать от 8 до 128 символов")
        return value


class Registration(Login):
    name: Name


class Claim(Form):
    code: str = Field(min_length=1, max_length=100)


class Profile(BaseModel):
    name: str
    phone: str


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def password_hash(password: SecretStr, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.get_secret_value().encode(), salt, 600_000)


def current_buyer(db, token: str | None):
    if not token:
        return None
    return db.execute("""
        SELECT a.id, a.name, a.phone
        FROM buyer_sessions s JOIN buyer_accounts a ON a.id = s.account_id
        WHERE s.token_hash = %s AND s.expires_at > now()
    """, (digest(token),)).fetchone()


def require_buyer(db, token):
    buyer = current_buyer(db, token)
    if not buyer:
        raise HTTPException(401, "Войдите в личный кабинет")
    return buyer


def start_session(db, account_id, previous, request, response):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM buyer_sessions WHERE token_hash = %s OR expires_at <= now()",
               (digest(previous or ""),))
    db.execute("""
        INSERT INTO buyer_sessions(token_hash, account_id, expires_at)
        VALUES (%s, %s, now() + make_interval(days => %s))
    """, (digest(token), account_id, SESSION_DAYS))
    response.set_cookie(
        "buyer_session", token, max_age=SESSION_DAYS * 86400, path="/api",
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )


@router.post("/register", status_code=201, summary="Создать кабинет и войти")
def register(data: Registration, request: Request, response: Response, buyer_session: Session = None) -> Profile:
    salt = secrets.token_bytes(16)
    hashed = password_hash(data.password, salt)
    with connect() as db:
        account = db.execute("""
            INSERT INTO buyer_accounts(name, phone, password_salt, password_hash)
            VALUES (%s, %s, %s, %s) ON CONFLICT (phone) DO NOTHING RETURNING id
        """, (data.name, data.phone, salt, hashed)).fetchone()
        if not account:
            raise HTTPException(409, "Этот номер уже зарегистрирован. Войдите с паролем.")
        start_session(db, account["id"], buyer_session, request, response)
    return Profile(name=data.name, phone=data.phone)


@router.post("/login", summary="Войти по телефону и паролю")
def login(data: Login, request: Request, response: Response, buyer_session: Session = None) -> Profile:
    """После входа или регистрации браузер отправляет cookie сессии автоматически.
    Для просмотра покупок выполните `GET /api/account/orders` в той же сессии.
    """
    with connect() as db:
        account = db.execute("SELECT * FROM buyer_accounts WHERE phone = %s", (data.phone,)).fetchone()
        hashed = password_hash(data.password, account["password_salt"] if account else bytes(16))
        if not account or not secrets.compare_digest(hashed, account["password_hash"]):
            raise HTTPException(401, "Неверный телефон или пароль")
        start_session(db, account["id"], buyer_session, request, response)
    return Profile(name=account["name"], phone=account["phone"])


@router.post("/logout", summary="Выйти на этом устройстве")
def logout(response: Response, buyer_session: Session = None):
    if buyer_session:
        with connect() as db:
            db.execute("DELETE FROM buyer_sessions WHERE token_hash = %s", (digest(buyer_session),))
    response.delete_cookie("buyer_session", path="/api")
    return {"status": "ok"}


@router.get("/me", summary="Контакты для оформления заказа")
def profile(response: Response, buyer_session: Session = None) -> Profile | None:
    response.headers["Cache-Control"] = "no-store"
    with connect() as db:
        buyer = current_buyer(db, buyer_session)
        return Profile(**buyer) if buyer else None


def issue_code(db, order_id):
    code = secrets.token_urlsafe(18)
    issued = db.execute("""
        INSERT INTO order_access(order_id, claim_hash)
        SELECT id, %s FROM orders WHERE id = %s
        ON CONFLICT (order_id) DO UPDATE SET claim_hash = excluded.claim_hash
        WHERE order_access.account_id IS NULL
        RETURNING order_id
    """, (digest(code), order_id)).fetchone()
    if not issued:
        raise HTTPException(409, "Заказ уже привязан к кабинету или не найден")
    return code


def attach_receipt(db, receipt, token, phone):
    buyer = current_buyer(db, token)
    if buyer and buyer["phone"] == phone:
        db.execute("INSERT INTO order_access(order_id, account_id) VALUES (%s, %s)",
                   (receipt["id"], buyer["id"]))
    else:
        receipt["claim_code"] = issue_code(db, receipt["id"])


@router.post("/claim", summary="Добавить заказ по одноразовому коду из чека")
def claim(data: Claim, buyer_session: Session = None):
    with connect() as db:
        buyer = require_buyer(db, buyer_session)
        claimed = db.execute("""
            UPDATE order_access SET account_id = %s, claim_hash = NULL
            WHERE claim_hash = %s AND account_id IS NULL RETURNING order_id
        """, (buyer["id"], digest(data.code))).fetchone()
        if not claimed:
            raise HTTPException(404, "Проверьте код. Возможно, заказ уже добавлен.")
        return claimed


@router.get("/orders", summary="Мои заказы с составом и текущим статусом")
def history(response: Response, page: Annotated[Page, Depends()], buyer_session: Session = None):
    response.headers["Cache-Control"] = "no-store"
    with connect() as db:
        buyer = require_buyer(db, buyer_session)
        return page.read(
            db, """
                SELECT o.id, o.created_at, o.status, o.fulfillment, o.channel, o.scheduled_at,
                       o.note, o.external_id, partner.name AS partner_name,
                       p.amount AS total, p.status AS payment_status, p.method,
                       d.address, d.recipient, d.fee, d.until_at, d.delivered_at,
                       (SELECT json_agg(json_build_object(
                            'name', coalesce(f.name, b.name), 'flower_id', i.flower_id,
                            'bouquet_id', i.bouquet_id, 'quantity', i.quantity,
                            'unit_price', i.unit_price) ORDER BY i.id)
                        FROM order_items i
                        LEFT JOIN flowers f ON f.id = i.flower_id
                        LEFT JOIN bouquets b ON b.id = i.bouquet_id
                        WHERE i.order_id = o.id) AS items
                FROM order_access a JOIN orders o ON o.id = a.order_id
                JOIN payments p ON p.order_id = o.id
                LEFT JOIN deliveries d ON d.order_id = o.id
                LEFT JOIN delivery_partners partner ON partner.id = o.partner_id
                WHERE a.account_id = %s
            """,
            params=(buyer["id"],), search=("id", "external_id"),
            fields=("id", "created_at", "total"), default_sort="-created_at",
        )
