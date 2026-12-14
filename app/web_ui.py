import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlencode

from fastapi import HTTPException
from psycopg import sql

from .db import rows

PAGE_SIZES = (10, 25, 50, 100)
INT_MAX = 2_147_483_647
REQUEST_TYPES = {"pick": "Сборка", "ship": "Отгрузить", "wait": "Ожидать", "cancel": "Отменить резерв"}
REPORT_TYPES = {
    "supply": "Приёмка поставки", "supply_overdue": "Просрочка поставки",
    "reservation": "Резервирование", "request_rejected": "Отклонение запроса",
    "cancel": "Отмена резерва", "ready_to_ship": "Накладная собрана",
    "shipment": "Отгрузка", "shipment_cancelled": "Отмена накладной",
}
OP_TYPES = {
    "ACCEPT": "Приёмка", "RESERVE": "Резервирование", "AUTO_RESERVE": "Дорезервирование",
    "RELEASE": "Снятие резерва", "RELEASE_EXPIRED": "Освобождение просроченного резерва",
    "SHIP": "Отгрузка", "ADJUST": "Инвентаризация",
}


def invalid(message):
    raise HTTPException(422, message)


def integer(raw, label, minimum=1, maximum=INT_MAX):
    value = str(raw if raw is not None else "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", value) or not minimum <= int(value) <= maximum:
        invalid(f"Поле «{label}» должно содержать целое число от {minimum} до {maximum}.")
    return int(value)


def field(form, key, label, limit, required=True):
    raw = form.get(key, "")
    value = raw.strip() if isinstance(raw, str) else ""
    if not value and required:
        invalid(f"Заполните поле «{label}».")
    if len(value) > limit or "\x00" in value:
        invalid(f"Проверьте поле «{label}». Допустимо до {limit} символов.")
    return value


def day(raw, label, required=False):
    if not raw and not required:
        return None
    try:
        if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        invalid(f"Укажите корректную дату в поле «{label}».")


def option(value, allowed, label):
    if value not in allowed:
        invalid(f"Выберите допустимое значение в поле «{label}».")
    return value


def positions(form, prefix, key, minimum=1):
    items = {}
    for name, value in form.multi_items():
        if name.startswith(prefix) and isinstance(value, str) and value.strip():
            product_id = integer(name[len(prefix):], "Товар")
            if product_id in items:
                invalid("Один и тот же товар указан дважды.")
            items[product_id] = integer(value, "Количество", minimum)
    if not items:
        invalid("Укажите некоторое количество хотя бы для одной позиции.")
    return [{"product_id": product, key: quantity} for product, quantity in items.items()]


def display(value, key=""):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    labels = {"req_type": REQUEST_TYPES, "op_type": OP_TYPES, "report_type": REPORT_TYPES,
              "role": {"employee": "Сотрудник", "manager": "Менеджер"},
              "operation": {"INSERT": "Создание", "UPDATE": "Изменение", "DELETE": "Удаление"}}
    return labels.get(key, {}).get(str(value), value)


DB_ERRORS = {
    "23505": (409, "Запись с такими данными уже существует."),
    "23503": (409, "Связанная запись отсутствует или уже используется в другом документе."),
    "23502": (422, "Заполните обязательные поля."),
    "23514": (422, "Проверьте допустимые значения и количества."),
    "42501": (403, "Операция недоступна с вашими правами."),
    "P0002": (404, "Запрашиваемая запись не найдена."),
    "55000": (409, "Состояние документа не разрешает выполнить это действие."),
    "55P03": (409, "Запись сейчас изменяется. Проверьте её состояние и повторите действие."),
    "40001": (409, "Возник конфликт транзакций. Обновите страницу и повторите действие."),
    "40P01": (409, "Возник конфликт транзакций. Обновите страницу и повторите действие."),
}
BUSINESS_ERRORS = (
    (("повторная обработка", "уже в статусе", "уже оформлена", "уже есть незавершённая",
      "уже включён", "уже включена"), 409, "Действие уже выполнено. Обновите страницу и проверьте документ."),
    (("условие отгрузки не выполнено",), 409, "Условие отгрузки не выполнено. Проверьте объём резерва и срок магазина (BR-7)."),
    (("меньше резерва",), 409, "Фактическое количество должно быть не меньше действующего резерва."),
    (("нечего отгружать", "нет активных резервов", "нет зарезервированных", "резервов недоступна"), 409,
     "Недостаточно доступных резервов для этого действия."),
    (("не найдена", "не найден"), 404, "Запрашиваемая запись не найдена."),
    (("приёмка невозможна", "можно только", "инструкция возможна только", "изменять нельзя"), 409,
     "Статус документа не разрешает выполнить это действие."),
    (("для всех позиций", "список приёмки", "целое неотрицательное", "непринадлежит", "не принадлежит",
      "только одного магазина", "выберите конечный пункт", "состав поставки пуст", "нет позиций", "причину корректировки"),
     422, "Проверьте состав документа, принадлежность товаров магазину и обязательные поля."),
)


def database_error(error):
    code = error.sqlstate or ""
    if code in DB_ERRORS:
        return DB_ERRORS[code]
    if code == "P0001":
        message = (error.diag.message_primary or "").lower()
        return next(((status, text) for phrases, status, text in BUSINESS_ERRORS
                     if any(phrase in message for phrase in phrases)),
                    (409, "Действие отклонено правилами склада. Проверьте данные и состояние документа."))
    if code.startswith("22"):
        return 422, "Проверьте формат и диапазон введённых значений."
    if not code or code.startswith("08") or code in ("57014", "57P01"):
        return 503, "База данных временно недоступна. Повторите попытку позже."
    return 500, "Не удалось выполнить операцию. Обратитесь к администратору."


@dataclass
class Page:
    items: list
    total: int
    number: int
    size: int
    url: str
    query: dict
    sort: str
    direction: str

    @property
    def pages(self):
        return max(1, (self.total + self.size - 1) // self.size)

    def link(self, number):
        return self.url + "?" + urlencode(self.query | {"page": number})

    def order_link(self, key):
        direction = "desc" if self.sort == key and self.direction == "asc" else "asc"
        return self.url + "?" + urlencode(self.query | {"sort": key, "direction": direction, "page": 1})


def paginate(request, statement, params, columns, default_key, *, default_direction="desc", tie=()):
    query = request.query_params
    sizes = integer(query.get("size", "25"), "На странице", 1, 100)
    option(sizes, PAGE_SIZES, "На странице")
    number = integer(query.get("page", "1"), "Страница")
    key = option(query.get("sort", default_key), [name for name, _ in columns], "Сортировка")
    direction = option(query.get("direction", default_direction), ("asc", "desc"), "Направление")
    order = sql.SQL(", ").join([
        sql.SQL("{} {} NULLS LAST").format(sql.Identifier(key), sql.SQL(direction.upper())),
        *(sql.SQL("{} ASC NULLS LAST").format(sql.Identifier(name)) for name in tie if name != key),
    ])
    # Вычисление коллекции и её размера согласовано внутри одного снимка PostgreSQL.
    # LATERAL ограничивает слишком большой номер последней существующей страницей.
    statement = sql.SQL("""
        WITH matched AS MATERIALIZED ({}),
        total AS (
            SELECT count(*) AS _total,
                   least(%(_page)s::bigint, greatest(1,(count(*) + %(_size)s - 1) / %(_size)s)) AS _page
            FROM matched
        )
        SELECT total._total, total._page, data.* FROM total
        LEFT JOIN LATERAL (
            SELECT * FROM matched ORDER BY {} LIMIT %(_size)s OFFSET ((total._page - 1) * %(_size)s)
        ) data ON true ORDER BY {}
    """).format(sql.SQL(statement), order, order)
    results = rows(statement, params | {"_page": number, "_size": sizes})
    total, number = results[0]["_total"], results[0]["_page"]
    kept = {k: v for k, v in query.items() if k not in {"page", "msg", "err"}}
    return Page([{k: v for k, v in item.items() if k not in {"_total", "_page"}} for item in results] if total else [],
                total, number, sizes, request.url.path, kept, key, direction)
