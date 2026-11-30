"""Внутренний контур склада: простой серверный веб-интерфейс.
Вся бизнес-логика — в хранимых процедурах БД (db/03_functions.sql);
здесь только вызовы функций и отображение. Store API пока не реализован.
"""
import json
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import psycopg
from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.types.json import Jsonb

from .db import row, rows, run

BASE = Path(__file__).parent
app = FastAPI(title="Складской учёт")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


class NeedLogin(Exception):
    pass


@app.exception_handler(NeedLogin)
async def _need_login(request: Request, exc: NeedLogin):
    return RedirectResponse("/login", 303)


def current(request: Request) -> dict:
    eid = request.cookies.get("emp", "")
    e = row("SELECT e.*, w.name AS warehouse_name FROM employee e "
            "JOIN warehouse w ON w.id_warehouse = e.id_warehouse "
            "WHERE e.id_employee = %s AND e.is_active", (int(eid),)) if eid.isdigit() else None
    if not e:
        raise NeedLogin
    return e


def page(request, tpl, emp, **ctx):
    ctx.update(emp=emp, msg=request.query_params.get("msg"), err=request.query_params.get("err"))
    return templates.TemplateResponse(request, tpl, ctx)


def go(url: str, msg: str | None = None, err: str | None = None):
    q = urlencode({k: v for k, v in (("msg", msg), ("err", err)) if v})
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}{q}" if q else url, 303)


def act(ok_url, fail_url, fn, ok_msg):
    """Выполнить действие; ошибки БД (RAISE EXCEPTION, CHECK, триггеры) показать пользователю."""
    try:
        fn()
        return go(ok_url, msg=ok_msg)
    except psycopg.Error as e:
        return go(fail_url, err=(e.diag.message_primary or str(e)))
    except (ValueError, KeyError) as e:
        return go(fail_url, err=f"Некорректные данные: {e}")


def items_from_form(form, prefix: str, key: str):
    out = []
    for k, v in form.items():
        if k.startswith(prefix) and str(v).strip() != "":
            n = int(v)
            if n > 0 or key == "accepted_qty":
                out.append({"product_id": int(k[len(prefix):]), key: n})
    return out


def pretty(rs):
    for r in rs:
        if isinstance(r.get("content"), (dict, list)):
            r["content"] = json.dumps(r["content"], ensure_ascii=False)
    return rs


# ------------------------------ вход ------------------------------
@app.get("/login")
def login_form(request: Request):
    emps = rows("SELECT e.id_employee, e.full_name, e.role, w.name AS wh FROM employee e "
                "JOIN warehouse w USING (id_warehouse) WHERE e.is_active ORDER BY e.id_employee")
    return templates.TemplateResponse(request, "login.html", {"emps": emps, "emp": None,
                                                              "msg": None, "err": None})


@app.post("/login")
def login(id_employee: int = Form(...)):
    r = go("/")
    r.set_cookie("emp", str(id_employee), httponly=True)
    return r


@app.get("/logout")
def logout():
    r = go("/login")
    r.delete_cookie("emp")
    return r


# ------------------------------ главная ------------------------------
@app.get("/")
def home(request: Request):
    emp = current(request)
    stock = rows("""SELECT w.code AS wh, st.name AS store, p.sku, p.name, sa.qty, sa.reserved, sa.available
                    FROM stock_available sa
                    JOIN stock s ON s.id_stock = sa.id_stock
                    JOIN warehouse w ON w.id_warehouse = sa.id_warehouse
                    JOIN product p ON p.id_product = sa.id_product
                    JOIN store st ON st.id_store = p.id_store
                    ORDER BY w.code, st.name, p.sku""")
    counts = row("""SELECT
        (SELECT count(*) FROM supply_notice WHERE status = 'Пришло') AS supplies,
        (SELECT count(*) FROM request WHERE req_type = 'pick' AND status = 'В работе') AS requests,
        (SELECT count(*) FROM v_ship_tasks) AS ship_tasks,
        (SELECT count(*) FROM shipment WHERE status IN ('Сформирована','Собрана')) AS shipments,
        (SELECT count(*) FROM v_overdue_reservations) AS overdue""")
    return page(request, "home.html", emp, stock=stock, counts=counts)


# ------------------------------ поставки ------------------------------
@app.get("/supplies")
def supplies(request: Request):
    emp = current(request)
    rs = rows("""SELECT n.id_notice, st.name AS store, w.code AS wh, n.supplier_name, n.expected_date,
                        n.status, n.accepted_at FROM supply_notice n
                 JOIN store st USING (id_store) JOIN warehouse w USING (id_warehouse)
                 ORDER BY n.id_notice DESC""")
    return page(request, "supplies.html", emp, supplies=rs)


@app.get("/supplies/new")
def supply_new(request: Request, store: int | None = None):
    emp = current(request)
    return page(request, "new_doc.html", emp, kind="supply", store_id=store,
                stores=rows("SELECT id_store, name FROM store ORDER BY name"),
                warehouses=rows("SELECT id_warehouse, name FROM warehouse ORDER BY name"),
                products=rows("SELECT id_product, sku, name FROM product WHERE id_store = %s ORDER BY sku",
                              (store,)) if store else [], today=date.today().isoformat())


@app.post("/supplies/new")
async def supply_create(request: Request):
    emp = current(request)
    f = await request.form()

    def do():
        items = items_from_form(f, "qty_", "qty")
        run("SELECT fn_create_supply(%s::int, %s::int, %s::int, %s, %s::date, %s)",
            (emp["id_employee"], int(f["store"]), int(f["warehouse"]), f["supplier"], f["expected"], Jsonb(items)))
    return act("/supplies", f"/supplies/new?store={f.get('store', '')}", do, "Поставка зарегистрирована")


@app.get("/supplies/{id_notice}")
def supply_detail(request: Request, id_notice: int):
    emp = current(request)
    n = row("""SELECT n.*, st.name AS store, w.name AS wh FROM supply_notice n
               JOIN store st USING (id_store) JOIN warehouse w USING (id_warehouse)
               WHERE id_notice = %s""", (id_notice,))
    items = rows("""SELECT si.*, p.sku, p.name FROM supply_item si JOIN product p USING (id_product)
                    WHERE id_notice = %s ORDER BY p.sku""", (id_notice,))
    return page(request, "supply_detail.html", emp, n=n, items=items)


@app.post("/supplies/{id_notice}/accept")
async def supply_accept(request: Request, id_notice: int):
    emp = current(request)
    f = await request.form()
    return act(f"/supplies/{id_notice}", f"/supplies/{id_notice}",
               lambda: run("SELECT fn_accept_supply(%s::int, %s::int, %s)",
                           (emp["id_employee"], id_notice, Jsonb(items_from_form(f, "acc_", "accepted_qty")))),
               "Поставка принята, дорезервирование выполнено")


# ------------------------------ запросы ------------------------------
@app.get("/requests")
def requests_list(request: Request):
    emp = current(request)
    rs = rows("""SELECT q.id_request, st.name AS store, q.req_type, q.id_parent_request, q.status, q.created_at
                 FROM request q JOIN store st USING (id_store) ORDER BY q.id_request DESC""")
    return page(request, "requests.html", emp, reqs=rs)


@app.get("/requests/new")
def request_new(request: Request, store: int | None = None):
    emp = current(request)
    return page(request, "new_doc.html", emp, kind="request", store_id=store,
                stores=rows("SELECT id_store, name FROM store ORDER BY name"),
                products=rows("SELECT id_product, sku, name FROM product WHERE id_store = %s ORDER BY sku",
                              (store,)) if store else [])


@app.post("/requests/new")
async def request_create(request: Request):
    emp = current(request)
    f = await request.form()
    return act("/requests", f"/requests/new?store={f.get('store', '')}",
               lambda: run("SELECT fn_create_request(%s::int, %s::int, %s)",
                           (emp["id_employee"], int(f["store"]), Jsonb(items_from_form(f, "qty_", "qty")))),
               "Запрос зарегистрирован")


@app.get("/requests/{id_request}")
def request_detail(request: Request, id_request: int):
    emp = current(request)
    q = row("SELECT q.*, st.name AS store FROM request q JOIN store st USING (id_store) WHERE id_request = %s",
            (id_request,))
    items = rows("""SELECT p.sku, p.name, ri.ordered_qty FROM request_item ri
                    JOIN product p USING (id_product) WHERE id_request = %s ORDER BY p.sku""", (id_request,))
    res = rows("SELECT * FROM v_reservation_state WHERE id_request = %s ORDER BY sku", (id_request,))
    instr = rows("""SELECT r.id_request, r.req_type, r.status, d.name AS destination, r.created_at,
                           (SELECT string_agg(sh.id_shipment || ' (' || sh.status || ')', ', ')
                              FROM shipment sh WHERE sh.id_request = r.id_request) AS shipments
                    FROM request r LEFT JOIN destination d USING (id_destination)
                    WHERE r.id_parent_request = %s ORDER BY r.id_request""", (id_request,))
    cond = row("SELECT fn_ship_condition(%s) AS ok", (id_request,))["ok"] if q["req_type"] == "pick" else None
    dests = rows("SELECT id_destination, dest_type, name FROM destination ORDER BY name")
    return page(request, "request_detail.html", emp, q=q, items=items, res=res, instr=instr,
                ship_ok=cond, dests=dests)


@app.post("/requests/{id_request}/validate")
def request_validate(request: Request, id_request: int, decision: str = Form(...), reason: str = Form("")):
    emp = current(request)
    return act(f"/requests/{id_request}", f"/requests/{id_request}",
               lambda: run("SELECT fn_validate_request(%s::int, %s::int, %s::boolean, %s)",
                           (emp["id_employee"], id_request, decision == "approve", reason or None)),
               "Запрос обработан")


@app.post("/requests/{id_request}/instruction")
def request_instruction(request: Request, id_request: int, itype: str = Form(...),
                        destination: str = Form("")):
    emp = current(request)
    dest = int(destination) if itype == "ship" and destination.strip() else None
    return act(f"/requests/{id_request}", f"/requests/{id_request}",
               lambda: run("SELECT fn_register_instruction(%s::int, %s::int, %s, %s::int)",
                           (emp["id_employee"], id_request, itype, dest)),
               "Инструкция магазина зарегистрирована")


# ------------------------------ накладные ------------------------------
@app.get("/shipments")
def shipments(request: Request):
    emp = current(request)
    tasks = rows("SELECT * FROM v_ship_tasks ORDER BY created_at")
    rs = rows("""SELECT sh.id_shipment, sh.id_request, st.name AS store, sh.dest_address, sh.status,
                        sh.created_at, sh.shipped_at,
                        (SELECT string_agg(p.sku || ' × ' || si.qty, ', ') FROM shipment_item si
                           JOIN reservation r USING (id_reservation) JOIN stock s USING (id_stock)
                           JOIN product p ON p.id_product = s.id_product
                          WHERE si.id_shipment = sh.id_shipment) AS items
                 FROM shipment sh JOIN store st ON st.id_store = sh.id_store
                 ORDER BY sh.id_shipment DESC""")
    avail = rows("""SELECT v.id_reservation, st.name AS store, v.sku, v.product_name, v.reserved_qty, v.id_request
                    FROM v_reservation_state v JOIN store st ON st.id_store = v.id_store
                    WHERE v.status = 'Зарезервировано' AND v.reserved_qty > 0 AND v.id_warehouse = %s
                      AND NOT EXISTS (SELECT 1 FROM shipment_item si JOIN shipment s ON s.id_shipment = si.id_shipment
                                      WHERE si.id_reservation = v.id_reservation
                                        AND s.status IN ('Сформирована','Собрана'))
                    ORDER BY st.name, v.id_reservation""", (emp["id_warehouse"],))
    dests = rows("SELECT id_destination, dest_type, name FROM destination ORDER BY name")
    return page(request, "shipments.html", emp, tasks=tasks, shipments=rs, avail=avail, dests=dests)


@app.post("/shipments/manual")
async def shipment_manual(request: Request):
    emp = current(request)
    f = await request.form()

    def do():
        ids = [int(k[4:]) for k in f.keys() if k.startswith("res_")]
        run("SELECT fn_create_shipment_manual(%s::int, %s::int, %s)",
            (emp["id_employee"], int(f.get("destination") or 0) or None, Jsonb(ids)))
    return act("/shipments", "/shipments", do, "Накладная оформлена из выбранных резервов")


@app.post("/shipments/create")
def shipment_create(request: Request, instruction: int = Form(...)):
    emp = current(request)
    return act("/shipments", "/shipments",
               lambda: run("SELECT fn_create_shipment(%s::int, %s::int)", (emp["id_employee"], instruction)),
               "Накладная оформлена")


@app.post("/shipments/{id_shipment}/{action}")
def shipment_action(request: Request, id_shipment: int, action: str):
    emp = current(request)
    fn = {"collect": "fn_shipment_collect", "ship": "fn_shipment_ship",
          "cancel": "fn_shipment_cancel"}.get(action)
    if not fn:
        return go("/shipments", err="Неизвестное действие")
    return act("/shipments", "/shipments",
               lambda: run(f"SELECT {fn}(%s::int, %s::int)", (emp["id_employee"], id_shipment)),
               {"collect": "Накладная собрана", "ship": "Товар отгружен и списан со склада",
                "cancel": "Накладная отменена, резерв сохранён"}[action])


# ------------------------------ остатки и журналы ------------------------------
@app.get("/stock")
def stock_page(request: Request):
    emp = current(request)
    rs = rows("""SELECT s.id_stock, w.code AS wh, st.name AS store, p.sku, p.name, s.qty, s.reserved,
                        s.qty - s.reserved AS available
                 FROM stock s JOIN warehouse w USING (id_warehouse) JOIN product p USING (id_product)
                 JOIN store st ON st.id_store = p.id_store ORDER BY w.code, p.sku""")
    return page(request, "stock.html", emp, stock=rs)


@app.post("/stock/{id_stock}/adjust")
def stock_adjust(request: Request, id_stock: int, qty_fact: int = Form(...), reason: str = Form("")):
    emp = current(request)
    return act("/stock", "/stock",
               lambda: run("SELECT fn_adjust_stock(%s::int, %s::int, %s::int, %s)",
                           (emp["id_employee"], id_stock, qty_fact, reason)),
               "Остаток скорректирован")


@app.post("/maintenance/expire")
def expire(request: Request):
    emp = current(request)
    return act("/supplies", "/supplies", lambda: run("SELECT fn_expire_supplies()"),
               "Просроченные поставки отмечены")


@app.get("/journal")
def journal(request: Request):
    emp = current(request)
    ops = rows("""SELECT o.id_operation, o.created_at, w.code AS wh, p.sku, o.op_type, o.qty_delta,
                         o.reserved_delta, e.full_name AS employee, o.id_notice, o.id_reservation,
                         o.id_shipment, o.reason
                  FROM stock_operation o JOIN stock s USING (id_stock) JOIN warehouse w USING (id_warehouse)
                  JOIN product p ON p.id_product = s.id_product
                  LEFT JOIN employee e ON e.id_employee = o.id_employee
                  ORDER BY o.id_operation DESC LIMIT 200""")
    audit = rows("""SELECT a.id_audit, a.changed_at, a.table_name, a.operation, a.row_id, e.full_name AS employee,
                           a.new_data->>'status' AS new_status
                    FROM audit_log a LEFT JOIN employee e ON e.id_employee = a.changed_by
                    ORDER BY a.id_audit DESC LIMIT 200""")
    recon = rows("SELECT * FROM v_stock_reconciliation WHERE mismatch")
    overdue = rows("SELECT * FROM v_overdue_reservations")
    return page(request, "journal.html", emp, ops=ops, audit=audit, recon=recon, overdue=overdue)


@app.get("/reports")
def reports(request: Request):
    emp = current(request)
    rs = rows("""SELECT r.id_report, r.created_at, st.name AS store, r.report_type, r.id_request,
                        r.id_notice, r.content FROM report r JOIN store st USING (id_store)
                 ORDER BY r.id_report DESC LIMIT 200""")
    return page(request, "reports.html", emp, reports=pretty(rs))


# ------------------------------ справочники ------------------------------
@app.get("/refs")
def refs(request: Request):
    emp = current(request)
    return page(request, "refs.html", emp,
                stores=rows("SELECT * FROM store ORDER BY id_store"),
                warehouses=rows("SELECT * FROM warehouse ORDER BY id_warehouse"),
                employees=rows("SELECT e.*, w.code AS wh FROM employee e JOIN warehouse w USING (id_warehouse) ORDER BY id_employee"),
                products=rows("SELECT p.*, st.name AS store FROM product p JOIN store st USING (id_store) ORDER BY id_product"),
                dests=rows("SELECT * FROM destination ORDER BY id_destination"))


def manager_only(emp):
    return emp["role"] == "manager"


@app.post("/refs/store")
def add_store(request: Request, name: str = Form(...), inn: str = Form(...), email: str = Form(...),
              phone: str = Form(""), min_ship_qty: int = Form(1), ship_deadline_h: int = Form(48)):
    emp = current(request)
    if not manager_only(emp):
        return go("/refs", err="Справочники ведёт менеджер склада")
    return act("/refs", "/refs", lambda: run(
        "WITH a AS (SELECT set_config('app.employee_id', %s, true)) "
        "INSERT INTO store(name, inn, email, phone, min_ship_qty, ship_deadline_h) "
        "SELECT %s, %s, %s, %s, %s, %s FROM a",
        (str(emp["id_employee"]), name, inn, email, phone or None, min_ship_qty, ship_deadline_h)),
        "Магазин добавлен")


@app.post("/refs/product")
def add_product(request: Request, id_store: int = Form(...), sku: str = Form(...), name: str = Form(...),
                unit: str = Form("шт")):
    emp = current(request)
    if not manager_only(emp):
        return go("/refs", err="Справочники ведёт менеджер склада")
    return act("/refs", "/refs", lambda: run(
        "WITH a AS (SELECT set_config('app.employee_id', %s, true)) "
        "INSERT INTO product(id_store, sku, name, unit) SELECT %s, %s, %s, %s FROM a",
        (str(emp["id_employee"]), id_store, sku, name, unit)), "Товар добавлен")


@app.post("/refs/destination")
def add_destination(request: Request, dest_type: str = Form(...), name: str = Form(...), address: str = Form(...)):
    emp = current(request)
    if not manager_only(emp):
        return go("/refs", err="Справочники ведёт менеджер склада")
    return act("/refs", "/refs", lambda: run(
        "WITH a AS (SELECT set_config('app.employee_id', %s, true)) "
        "INSERT INTO destination(dest_type, name, address) SELECT %s, %s, %s FROM a",
        (str(emp["id_employee"]), dest_type, name, address)), "Конечный пункт добавлен")
