from dataclasses import dataclass

from .web_ui import OP_TYPES, REPORT_TYPES, day, integer, invalid, option, paginate


@dataclass(frozen=True)
class Collection:
    title: str
    columns: tuple
    statement: str
    search: str
    key: str
    store: str = ""
    warehouse: str = ""
    date_column: str = ""
    state: str = ""
    states: tuple = ()
    date_label: str = "Дата"


SUPPLY = Collection("Поставки", (
    ("id_notice", "№"), ("store", "Магазин"), ("wh", "Склад"), ("supplier_name", "Поставщик"),
    ("expected_date", "Ожидается"), ("status", "Статус"), ("accepted_at", "Принято"),
), """SELECT n.id_notice, st.name AS store, w.code AS wh, n.supplier_name, n.expected_date,
  n.status, n.accepted_at FROM supply_notice n JOIN store st USING (id_store) JOIN warehouse w USING (id_warehouse)""",
    "concat_ws(' ', n.id_notice, n.supplier_name, st.name, n.external_reference)", "id_notice",
    "n.id_store", "n.id_warehouse", "n.expected_date", "n.status", ("Пришло", "Выполнено", "Просрочено"), "Ожидаемая дата")

REQUESTS = Collection("Запросы и инструкции", (
    ("id_request", "№"), ("store", "Магазин"), ("wh", "Склад"), ("req_type", "Тип"),
    ("id_parent_request", "Запрос-основание"), ("status", "Статус"), ("created_at", "Создан"),
), """SELECT q.id_request, st.name AS store, w.code AS wh, q.req_type, q.id_parent_request, q.status, q.created_at
  FROM request q JOIN store st USING (id_store) LEFT JOIN warehouse w USING (id_warehouse)""",
    "concat_ws(' ', q.id_request, q.id_parent_request, st.name)", "id_request", "q.id_store", "q.id_warehouse",
    "(q.created_at AT TIME ZONE 'UTC')::date", "q.status", ("В работе", "Выполнен", "Отклонён"), "Дата создания")

SHIPMENTS = Collection("Накладные", (
    ("id_shipment", "№"), ("store", "Магазин"), ("wh", "Склад"), ("dest_address", "Адрес"),
    ("status", "Статус"), ("created_at", "Создана"), ("shipped_at", "Отгружена"),
), """SELECT sh.id_shipment, sh.id_request, st.name AS store, w.code AS wh, sh.dest_address,
  sh.status, sh.created_at, sh.shipped_at FROM shipment sh JOIN store st USING (id_store)
  JOIN warehouse w USING (id_warehouse)""", "concat_ws(' ', sh.id_shipment, sh.id_request, sh.dest_address, st.name)",
    "id_shipment", "sh.id_store", "sh.id_warehouse", "(sh.created_at AT TIME ZONE 'UTC')::date",
    "sh.status", ("Сформирована", "Собрана", "Отгружена", "Отменена"), "Дата оформления")

SHIP_TASKS = Collection("Готовые инструкции", (
    ("id_instruction", "Инструкция"), ("id_pick_request", "Запрос"), ("store", "Магазин"),
    ("warehouse_name", "Склад"), ("reserved_total", "В резерве"), ("created_at", "Создана"),
), """SELECT t.id_instruction, t.id_pick_request, st.name AS store, w.code AS warehouse_name,
  t.reserved_total, t.created_at FROM v_ship_tasks t JOIN store st USING (id_store)
  JOIN request i ON i.id_request=t.id_instruction JOIN warehouse w ON w.id_warehouse=i.id_warehouse""",
    "concat_ws(' ', t.id_instruction, t.id_pick_request, st.name)",
    "id_instruction", "t.id_store", "i.id_warehouse", "(t.created_at AT TIME ZONE 'UTC')::date", date_label="Дата инструкции")

SHIP_RESERVES = Collection("Доступные резервы", (
    ("id_reservation", "Резерв"), ("id_request", "Запрос"), ("store", "Магазин"),
    ("sku", "Артикул"), ("product_name", "Товар"), ("reserved_qty", "В резерве"), ("created_at", "Создан"),
), """SELECT v.id_reservation, v.id_request, st.name AS store, v.sku, v.product_name,
    v.reserved_qty, v.created_at FROM v_reservation_state v JOIN store st ON st.id_store=v.id_store""",
    "concat_ws(' ', v.id_reservation, v.id_request, st.name, v.sku, v.product_name)", "id_reservation",
    "v.id_store", "v.id_warehouse", "(v.created_at AT TIME ZONE 'UTC')::date", date_label="Дата резерва")

AVAILABLE = """v.status = 'Зарезервировано' AND v.reserved_qty > 0
    AND NOT EXISTS (SELECT 1 FROM shipment_item si WHERE si.id_reservation=v.id_reservation AND si.is_active)"""

STOCK = Collection("Инвентаризация", (
    ("id_stock", "№"), ("wh", "Склад"), ("store", "Магазин"), ("sku", "Артикул"), ("name", "Товар"),
    ("qty", "На складе"), ("reserved", "В резерве"), ("available", "Доступно"),
), """SELECT s.id_stock, w.code AS wh, st.name AS store, p.sku, p.name, s.qty, s.reserved,
    s.qty-s.reserved AS available FROM stock s JOIN warehouse w USING (id_warehouse)
    JOIN product p USING (id_product) JOIN store st ON st.id_store=p.id_store""",
    "concat_ws(' ', s.id_stock, p.sku, p.name, st.name)", "id_stock", "p.id_store", "s.id_warehouse")

OPERATIONS = Collection("Складские операции", (
    ("id_operation", "№"), ("created_at", "Дата"), ("wh", "Склад"), ("sku", "Артикул"), ("op_type", "Операция"),
    ("qty_delta", "Кол-во Δ"), ("reserved_delta", "Резерв Δ"), ("employee", "Сотрудник"),
    ("id_notice", "Поставка"), ("id_reservation", "Резерв"), ("id_shipment", "Накладная"), ("reason", "Причина"),
), """SELECT o.id_operation, o.created_at, w.code AS wh, p.sku, o.op_type, o.qty_delta, o.reserved_delta,
    e.full_name AS employee, o.id_notice, o.id_reservation, o.id_shipment, o.reason
    FROM stock_operation o JOIN stock s USING (id_stock) JOIN warehouse w USING (id_warehouse)
    JOIN product p USING (id_product) LEFT JOIN employee e ON e.id_employee=o.id_employee""",
    "concat_ws(' ', o.id_operation, p.sku, p.name, e.full_name, o.id_notice, o.id_shipment, o.reason)",
    "id_operation", "p.id_store", "s.id_warehouse", "(o.created_at AT TIME ZONE 'UTC')::date", "o.op_type",
    tuple(OP_TYPES), "Дата операции")

AUDIT = Collection("Аудит изменений", (
    ("id_audit", "№"), ("changed_at", "Дата"), ("table_name", "Сущность"), ("operation", "Действие"),
    ("row_id", "Запись"), ("employee", "Сотрудник"), ("new_status", "Новый статус"),
), """SELECT a.id_audit, a.changed_at, a.table_name, a.operation, a.row_id, e.full_name AS employee,
    a.new_data->>'status' AS new_status FROM audit_log a LEFT JOIN employee e ON e.id_employee=a.changed_by""",
    "concat_ws(' ', a.id_audit, a.table_name, a.row_id, e.full_name)", "id_audit", warehouse="e.id_warehouse",
    date_column="(a.changed_at AT TIME ZONE 'UTC')::date", state="a.operation", states=("INSERT", "UPDATE", "DELETE"))

OVERDUE = Collection("Просроченные резервы", (
    ("id_reservation", "Резерв"), ("id_request", "Запрос"), ("store_name", "Магазин"), ("sku", "Артикул"),
    ("reserved_qty", "В резерве"), ("deadline", "Срок истёк"),
), """SELECT v.* FROM v_overdue_reservations v JOIN request q ON q.id_request=v.id_request""",
    "concat_ws(' ',v.id_reservation,v.id_request,v.sku,v.store_name)", "id_reservation",
    "q.id_store", "q.id_warehouse", "(v.deadline AT TIME ZONE 'UTC')::date", date_label="Дата истечения")

RECONCILIATION = Collection("Расхождения с журналом", (
    ("id_stock", "Остаток"), ("sku", "Артикул"), ("qty", "Количество"), ("qty_by_journal", "По журналу"),
    ("reserved", "Резерв"), ("reserved_by_journal", "Резерв по журналу"),
), """SELECT v.*,p.sku FROM v_stock_reconciliation v JOIN product p USING (id_product)""",
    "concat_ws(' ',v.id_stock,p.sku,p.name)", "id_stock", "p.id_store", "v.id_warehouse")

REPORTS_LIST = Collection("Отчёты магазинам", (
    ("id_report", "№"), ("created_at", "Дата"), ("store", "Магазин"), ("report_type", "Тип"),
    ("id_request", "Запрос"), ("id_notice", "Поставка"),
), """SELECT r.id_report, r.created_at, st.name AS store, r.report_type, r.id_request, r.id_notice
    FROM report r JOIN store st USING (id_store)
    LEFT JOIN request q ON q.id_request=r.id_request
    LEFT JOIN supply_notice n ON n.id_notice=r.id_notice
    LEFT JOIN shipment sh ON sh.id_shipment::text=r.content->>'shipment_id'""",
    "concat_ws(' ', r.id_report, r.id_request, r.id_notice, r.content->>'shipment_id', st.name)", "id_report",
    "r.id_store", "coalesce(q.id_warehouse,n.id_warehouse,sh.id_warehouse)", "(r.created_at AT TIME ZONE 'UTC')::date",
    "r.report_type", tuple(REPORT_TYPES), "Дата отчёта")


def load_collection(request, collection, *, preset="", identities=None):
    query = request.query_params
    params, conditions = {}, [preset] if preset else []
    search = query.get("q", "").strip()
    if len(search) > 120 or "\x00" in search:
        invalid("Поисковый запрос должен содержать не более 120 символов.")
    if search:
        conditions.append(f"strpos(lower({collection.search}), lower(%(q)s)) > 0")
        params["q"] = search
    for key, column in (identities or {}).items():
        if query.get(key):
            params[key] = integer(query[key], "Номер связанной записи")
            conditions.append(f"{column} = %({key})s")
    for key, column in (("store_id", collection.store), ("warehouse_id", collection.warehouse)):
        if column and query.get(key):
            params[key] = integer(query[key], "Магазин" if key == "store_id" else "Склад")
            conditions.append(f"{column} = %({key})s")
    if collection.state and query.get("status"):
        params["status"] = option(query["status"], collection.states, "Статус или тип")
        conditions.append(f"{collection.state} = %(status)s")
    if collection.date_column:
        beginning, ending = day(query.get("date_from"), "С"), day(query.get("date_to"), "До")
        if beginning and ending and beginning > ending:
            invalid("Дата начала не может быть позже даты окончания.")
        if beginning is not None:
            params["date_from"] = beginning
            conditions.append(f"{collection.date_column} >= %(date_from)s")
        if ending is not None:
            params["date_to"] = ending
            conditions.append(f"{collection.date_column} <= %(date_to)s")
    statement = collection.statement + (" WHERE " + " AND ".join(conditions) if conditions else "")
    return paginate(request, statement, params, collection.columns, collection.key, tie=(collection.key,))
