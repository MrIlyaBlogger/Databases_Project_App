import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


Identifier = Annotated[int, Field(gt=0, le=2**63 - 1)]
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Quantity = Annotated[int, Field(strict=True, gt=0, le=1_000_000)]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Channel = Literal["store", "web", "marketplace"]
Fulfillment = Literal["store", "pickup", "delivery"]
OrderStatus = Literal["new", "assembling", "ready", "in_transit", "completed", "cancelled"]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def reject_null_byte(cls, value):
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Недопустимый символ в тексте")
        return value


class Contact(Form):
    phone: str

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str) -> str:
        number = re.sub(r"[\s()\-]", "", value)
        if not re.fullmatch(r"(?:\+7|7|8)[0-9]{10}", number):
            raise ValueError("Укажите телефон в формате +7XXXXXXXXXX")
        return "+7" + number[-10:]


class Customer(Contact):
    name: Name


class Product(Form):
    name: Name
    price: Money
    active: bool = True


class Ingredient(Form):
    flower_id: Identifier
    quantity: Quantity


class Bouquet(Product):
    composition: list[Ingredient] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_flowers(self) -> Self:
        if len({item.flower_id for item in self.composition}) != len(self.composition):
            raise ValueError("Для каждого цветка укажите общее количество в букете")
        return self


class OrderLine(Form):
    flower_id: Identifier | None = None
    bouquet_id: Identifier | None = None
    quantity: Quantity

    @model_validator(mode="after")
    def one_product(self) -> Self:
        if (self.flower_id is None) == (self.bouquet_id is None):
            raise ValueError("Позиция заказа должна содержать один цветок или один букет")
        return self


class Delivery(Contact):
    recipient: Name
    address: str = Field(min_length=1, max_length=300)
    until_at: datetime


class OrderFields(Form):
    expected_total: Money | None = None
    note: str | None = Field(default=None, max_length=500)
    items: list[OrderLine] = Field(min_length=1, max_length=100)
    delivery: Delivery | None = None


class Order(OrderFields):
    channel: Literal["web", "store"] = "web"
    fulfillment: Fulfillment
    customer: Customer | None = None
    employee_id: Identifier | None = None
    partner_id: Identifier | None = None
    scheduled_at: datetime | None = None
    method: Literal["cash", "card"] = "card"


class MarketplaceOrder(OrderFields):
    channel: Literal["marketplace"] = "marketplace"
    method: Literal["card"] = "card"
    fulfillment: Literal["pickup", "delivery"]
    partner_id: Identifier
    external_id: str | None = Field(default=None, min_length=1, max_length=100)
    customer: Customer
    scheduled_at: datetime


class StatusChange(Form):
    status: OrderStatus
    employee_id: Identifier


class SupplyLine(Ingredient):
    unit_cost: Money
    expires_at: datetime


class Supply(Form):
    supplier_id: Identifier
    items: list[SupplyLine] = Field(min_length=1, max_length=1000)


class WriteOff(Form):
    batch_id: Identifier
    quantity: Quantity
    reason: str = Field(min_length=1, max_length=250)
