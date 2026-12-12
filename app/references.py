import re
from dataclasses import dataclass

from .collections import Collection
from .web_ui import field, integer, invalid, option


@dataclass(frozen=True)
class Field:
    key: str
    title: str
    limit: int = 0
    mode: str = "text"
    default: str = ""
    required: bool = True


@dataclass(frozen=True)
class Reference:
    listing: Collection
    fields: tuple[Field, ...]


REFERENCES = {
    "store": Reference(Collection("Магазины", (
        ("id_store", "№"), ("name", "Название"), ("inn", "ИНН"), ("email", "Эл. почта"),
        ("phone", "Телефон"), ("min_ship_qty", "Мин. отгрузка"), ("ship_deadline_h", "Срок, ч"),
    ), """SELECT s.* FROM store s""", "concat_ws(' ',s.id_store,s.name,s.inn,s.email)", "id_store"), (
        Field("name", "Название", 150), Field("inn", "ИНН", 12), Field("email", "Электронная почта", 150, "email"),
        Field("phone", "Телефон", 30, "tel", required=False),
        Field("min_ship_qty", "Минимум для отгрузки", mode="number", default="1"),
        Field("ship_deadline_h", "Срок отгрузки, ч", mode="number", default="48"),
    )),
    "product": Reference(Collection("Товары", (
        ("id_product", "№"), ("store", "Магазин"), ("sku", "Артикул"), ("name", "Наименование"), ("unit", "Ед."),
    ), """SELECT p.*, s.name AS store FROM product p JOIN store s USING (id_store)""",
        "concat_ws(' ',p.id_product,p.name,p.sku,s.name)", "id_product", store="p.id_store"), (
        Field("id_store", "Магазин", mode="store"), Field("sku", "Артикул", 50),
        Field("name", "Наименование", 200), Field("unit", "Единица измерения", 10, default="шт"),
    )),
    "warehouse": Reference(Collection("Склады", (
        ("id_warehouse", "№"), ("code", "Код"), ("name", "Название"), ("address", "Адрес"),
    ), """SELECT w.* FROM warehouse w""", "concat_ws(' ',w.id_warehouse,w.code,w.name,w.address)",
        "id_warehouse"), (
        Field("code", "Код склада", 20), Field("name", "Название", 100), Field("address", "Адрес", 255),
    )),
    "employee": Reference(Collection("Сотрудники", (
        ("id_employee", "№"), ("name", "ФИО"), ("role", "Роль"), ("wh", "Склад"), ("is_active", "Активен"),
    ), """SELECT e.id_employee, e.full_name AS name, e.role, e.is_active, w.code AS wh
          FROM employee e JOIN warehouse w USING (id_warehouse)""",
        "concat_ws(' ',e.id_employee,e.full_name,w.code)", "id_employee", warehouse="e.id_warehouse",
        state="e.is_active::text", states=("true", "false")), (
        Field("name", "ФИО", 150),
    )),
    "destination": Reference(Collection("Пункты назначения", (
        ("id_destination", "№"), ("dest_type", "Тип"), ("name", "Название"), ("address", "Адрес"),
    ), """SELECT d.* FROM destination d""", "concat_ws(' ',d.id_destination,d.name,d.address)",
        "id_destination", state="d.dest_type", states=("ПВЗ", "Склад")), (
        Field("dest_type", "Тип", mode="destination"), Field("name", "Название", 150), Field("address", "Адрес", 255),
    )),
}


def reference_values(reference, form, existing):
    values = {}
    for spec in reference.fields:
        if spec.mode == "store" and existing:
            continue
        if spec.mode in ("store", "number"):
            values[spec.key] = integer(form.get(spec.key, spec.default), spec.title)
        elif spec.mode == "destination":
            values[spec.key] = option(form.get(spec.key), ("ПВЗ", "Склад"), spec.title)
        else:
            values[spec.key] = field({spec.key: form.get(spec.key, spec.default)},
                                     spec.key, spec.title, spec.limit, required=spec.required)
    if "inn" in values and not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", values["inn"]):
        invalid("ИНН должен состоять из 10 или 12 цифр.")
    if "email" in values and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["email"]):
        invalid("Укажите корректный адрес электронной почты.")
    return values
