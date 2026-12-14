"""Внутренний контур склада: простой серверный веб-интерфейс.
Вся бизнес-логика — в хранимых процедурах БД (db/03_functions.sql);
здесь только вызовы функций и отображение. Store API пока не реализован.
"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import psycopg
from psycopg import sql
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.types.json import Jsonb
from starlette.exceptions import HTTPException as StarletteHTTPException

from .analytics import REPORTS, report_statement
from .auth import LOGIN_CSRF_COOKIE, SESSION_COOKIE, SESSION_SECONDS
from .auth import cookie_options, login_nonce, read_session, require_csrf, session_csrf
from .db import row, rows, run, session_token
from . import collections as lists
from .references import REFERENCES, reference_values
from .web_ui import PAGE_SIZES, database_error, day, display, field, integer, invalid, option, paginate, positions

BASE = Path(__file__).parent
app = FastAPI(title="Складской учёт")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.filters["show"] = display
templates.env.globals["page_sizes"] = PAGE_SIZES
protected = [Depends(require_csrf)]


@app.get("/health", include_in_schema=False)
def health():
    try:
        ready = row("SELECT to_regclass('stock') IS NOT NULL AS ready")["ready"]
    except (RuntimeError, psycopg.Error):
        ready = False
    return JSONResponse({"ready": ready}, status_code=200 if ready else 503)


@app.middleware("http")
async def bind_session(request: Request, call_next):
    binding = session_token.set(read_session(request))
    try:
        response = await call_next(request)
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        session_token.reset(binding)


class NeedLogin(Exception):
    pass


@app.exception_handler(NeedLogin)
async def _need_login(request: Request, exc: NeedLogin):
    return RedirectResponse("/login", 303)


def current(request: Request) -> dict:
    e = row("SELECT * FROM warehouse_current_staff()") if read_session(request) else None
    if not e:
        raise NeedLogin
    request.state.emp = e
    return e


def page(request, tpl, emp, **ctx):
    ctx.update(emp=emp, msg=request.query_params.get("msg"), err=request.query_params.get("err"),
               csrf_token=session_csrf(read_session(request)))
    return templates.TemplateResponse(request, tpl, ctx)


def go(url: str, msg: str | None = None):
    q = urlencode({"msg": msg}) if msg else ""
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}{q}" if q else url, 303)


def error_page(request, status, message, headers=None):
    origin = f"{request.url.scheme}://{request.url.netloc}"
    referer = request.headers.get("referer", "")
    back = referer[len(origin):] if referer.startswith(origin + "/") else "/"
    if back.startswith("//") or "\\" in back:
        back = "/"
    return templates.TemplateResponse(request, "error.html", {
        "message": message, "back": getattr(request.state, "back", back), "emp": getattr(request.state, "emp", None),
        "csrf_token": session_csrf(read_session(request)),
    }, status_code=status, headers=headers)


@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    messages = {"Not Found": "Запрашиваемая страница не найдена.", "Method Not Allowed": "Действие недоступно."}
    return error_page(request, exc.status_code, messages.get(exc.detail, exc.detail), exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    missing = any(error["type"] == "missing" for error in exc.errors())
    return error_page(request, 422, "Заполните обязательные поля." if missing else
                      "Проверьте формат номера, даты или параметров формы.")


@app.exception_handler(psycopg.Error)
async def postgres_error(request, exc):
    return error_page(request, *database_error(exc))


async def form_data(request: Request):
    return await request.form()


def mutate(request, url, statement, params, message, *, created=None):
    request.state.back = url
    result = run(statement, params)
    return go(created.format(result["id"]) if created else url, msg=message)


def warehouse_options():
    return rows("SELECT id_warehouse, name FROM warehouse ORDER BY name,id_warehouse")


def store_options():
    return rows("SELECT id_store, name FROM store ORDER BY name,id_store")


def list_page(request, emp, collection, *, template="collection.html", preset="", fixed=None, identities=None, **extra):
    results = lists.load_collection(request, collection, preset=preset, identities=identities)
    return page(request, template, emp, col=collection, result=results,
                warehouses=warehouse_options() if collection.warehouse else (),
                stores=store_options() if collection.store else (), fixed=fixed or {}, **extra)


# ------------------------------ вход ------------------------------
@app.get("/login")
def login_form(request: Request):
    return login_page(request)


def login_page(request: Request, error: str | None = None):
    nonce = login_nonce()
    response = templates.TemplateResponse(request, "login.html", {
        "emp": None, "msg": None, "err": error, "csrf_token": nonce,
    }, status_code=401 if error else 200)
    response.set_cookie(LOGIN_CSRF_COOKIE, nonce, max_age=600, **cookie_options(request))
    return response


@app.post("/login", dependencies=protected)
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    token = row("SELECT warehouse_login(%s, %s) AS token", (username, password))["token"]
    if not token:
        return login_page(request, "Вход не выполнен. Проверьте логин и пароль или попробуйте чуть позже.")
    if read_session(request):
        run("SELECT warehouse_logout()")
    response = go("/")
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, **cookie_options(request))
    response.delete_cookie(LOGIN_CSRF_COOKIE, **cookie_options(request))
    return response


@app.post("/logout", dependencies=protected)
def logout(request: Request):
    run("SELECT warehouse_logout()")
    response = go("/login")
    response.delete_cookie(SESSION_COOKIE, **cookie_options(request))
    return response


# ------------------------------ главная ------------------------------
@app.get("/")
def home(request: Request):
    emp = current(request)
    counts = row("""SELECT
        (SELECT count(*) FROM supply_notice WHERE status = 'Пришло') AS supplies,
        (SELECT count(*) FROM request WHERE req_type = 'pick' AND status = 'В работе') AS requests,
        (SELECT count(*) FROM v_ship_tasks) AS ship_tasks,
        (SELECT count(*) FROM shipment WHERE status IN ('Сформирована','Собрана')) AS shipments,
        (SELECT count(*) FROM v_overdue_reservations) AS overdue""")
    stock_totals = row("""SELECT count(*) AS positions, coalesce(sum(qty),0) AS qty,
        coalesce(sum(reserved),0) AS reserved, coalesce(sum(available),0) AS available FROM stock_available""")
    latest = rows("""SELECT o.id_operation,o.created_at,p.sku,o.op_type,o.qty_delta,o.reserved_delta
        FROM stock_operation o JOIN stock s USING (id_stock) JOIN product p USING (id_product)
        ORDER BY o.id_operation DESC LIMIT 8""")
    return page(request, "home.html", emp, counts=counts, stock_totals=stock_totals, latest=latest)


# ------------------------------ поставки ------------------------------
@app.get("/supplies")
def supplies(request: Request):
    emp = current(request)
    return list_page(request, emp, lists.SUPPLY, template="supplies.html")


def product_options(store, text, warehouse, selected=None):
    if len(text) > 120 or "\x00" in text:
        invalid("Поисковый запрос должен содержать не более 120 символов.")
    return rows("""SELECT p.id_product, p.sku, p.name, coalesce(s.qty-s.reserved,0) AS available
        FROM product p LEFT JOIN stock s ON s.id_product=p.id_product AND s.id_warehouse=%(warehouse)s
        WHERE (p.id_product=%(selected)s::int OR (
            (%(store)s::int IS NULL OR p.id_store=%(store)s)
            AND strpos(lower(concat_ws(' ',p.sku,p.name)),lower(%(text)s))>0))
        ORDER BY (p.id_product=%(selected)s::int) DESC NULLS LAST, p.sku,p.id_product LIMIT 30""",
        dict(store=store, text=text, warehouse=warehouse, selected=selected))


@app.get("/products/options")
def products_options(request: Request, store: int | None = None, q: str = ""):
    emp = current(request)
    return product_options(store, q.strip(), emp["id_warehouse"])


def document_form(request, emp, kind, store, document=None, items=()):
    return page(request, "new_doc.html", emp, kind=kind, store_id=store, document=document, items=items,
                stores=store_options(), products=product_options(store, "", emp["id_warehouse"]) if store else (),
                today=date.today().isoformat())


@app.get("/supplies/new")
def supply_new(request: Request, store: int | None = None):
    emp = current(request)
    return document_form(request, emp, "supply", store)


@app.post("/supplies/new", dependencies=protected)
def supply_create(request: Request, form=Depends(form_data)):
    emp = current(request)
    store = integer(form.get("store"), "Магазин")
    warehouse = integer(form.get("warehouse", emp["id_warehouse"]), "Склад")
    return mutate(request, f"/supplies/new?store={store}",
                  "SELECT warehouse_create_supply(%s,%s,%s,%s,%s) AS id",
                  (store, warehouse, field(form, "supplier", "Поставщик", 150),
                   day(form.get("expected"), "Ожидаемая дата", required=True), Jsonb(positions(form, "qty_", "qty"))),
                  "Поставка зарегистрирована", created="/supplies/{}")


def supply_data(id_notice):
    record = row("""SELECT n.*, st.name AS store, w.name AS wh FROM supply_notice n
        JOIN store st USING (id_store) JOIN warehouse w USING (id_warehouse) WHERE id_notice=%s""", (id_notice,))
    if record is None:
        raise HTTPException(404, "Поставка не найдена.")
    return record


@app.get("/supplies/{id_notice}")
def supply_detail(request: Request, id_notice: int):
    emp = current(request)
    n = supply_data(id_notice)
    items = rows("""SELECT si.*, p.sku, p.name, si.accepted_qty-si.expected_qty AS difference
                    FROM supply_item si JOIN product p USING (id_product)
                    WHERE id_notice = %s ORDER BY p.sku""", (id_notice,))
    return page(request, "supply_detail.html", emp, n=n, items=items)


@app.post("/supplies/{id_notice}/accept", dependencies=protected)
def supply_accept(request: Request, id_notice: int, form=Depends(form_data)):
    current(request)
    return mutate(request, f"/supplies/{id_notice}", "SELECT warehouse_accept_supply(%s,%s)",
                  (id_notice, Jsonb(positions(form, "acc_", "accepted_qty", minimum=0))),
                  "Поставка принята. Движения записаны в журнал.")


@app.get("/supplies/{id_notice}/edit")
def supply_edit(request: Request, id_notice: int):
    emp = current(request)
    n = supply_data(id_notice)
    if n["status"] != "Пришло" or n["external_reference"] is not None:
        raise HTTPException(409, "Поставка недоступна для редактирования.")
    items = rows("""SELECT i.id_product,i.expected_qty AS qty,p.name,p.sku
        FROM supply_item i JOIN product p USING (id_product) WHERE i.id_notice=%s ORDER BY p.sku""", (id_notice,))
    return document_form(request, emp, "supply", n["id_store"], n, items)


@app.post("/supplies/{id_notice}/edit", dependencies=protected)
def supply_update(request: Request, id_notice: int, form=Depends(form_data)):
    current(request)
    request.state.back = f"/supplies/{id_notice}/edit"
    run("SELECT warehouse_edit_draft('supply',%s,%s,%s,%s)",
        (id_notice, field(form, "supplier", "Поставщик", 150),
         day(form.get("expected"), "Ожидаемая дата", required=True), Jsonb(positions(form, "qty_", "qty"))))
    return go(f"/supplies/{id_notice}", msg="Поставка изменена.")


# ------------------------------ запросы ------------------------------
@app.get("/requests")
def requests_list(request: Request):
    emp = current(request)
    return list_page(request, emp, lists.REQUESTS, template="requests.html",
                     links={"id_request": "/requests/", "id_parent_request": "/requests/"},
                     new_url="/requests/new", new_title="Создать запрос")


@app.get("/requests/new")
def request_new(request: Request, store: int | None = None):
    emp = current(request)
    return document_form(request, emp, "request", store)


@app.post("/requests/new", dependencies=protected)
def request_create(request: Request, form=Depends(form_data)):
    current(request)
    store = integer(form.get("store"), "Магазин")
    return mutate(request, f"/requests/new?store={store}", "SELECT warehouse_create_request(%s,%s) AS id",
                  (store, Jsonb(positions(form, "qty_", "qty"))), "Запрос зарегистрирован.", created="/requests/{}")


def request_data(id_request):
    q = row("SELECT q.*, st.name AS store FROM request q JOIN store st USING (id_store) WHERE id_request=%s",
            (id_request,))
    if q is None:
        raise HTTPException(404, "Запрос не найден.")
    return q


@app.get("/requests/{id_request}")
def request_detail(request: Request, id_request: int):
    emp = current(request)
    q = request_data(id_request)
    items = rows("""SELECT p.sku,p.name,ri.ordered_qty,coalesce(s.qty-s.reserved,0) AS available
        FROM request_item ri JOIN product p USING (id_product)
        LEFT JOIN stock s ON s.id_product=ri.id_product AND s.id_warehouse=%s
        WHERE ri.id_request=%s ORDER BY p.sku""", (emp["id_warehouse"], id_request))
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


@app.get("/requests/{id_request}/edit")
def request_edit(request: Request, id_request: int):
    emp = current(request)
    q = request_data(id_request)
    if q["req_type"] != "pick" or q["status"] != "В работе":
        raise HTTPException(409, "Запрос недоступен для редактирования.")
    items = rows("""SELECT i.id_product,i.ordered_qty AS qty,p.name,p.sku
        FROM request_item i JOIN product p USING (id_product) WHERE i.id_request=%s ORDER BY p.sku""", (id_request,))
    return document_form(request, emp, "request", q["id_store"], q, items)


@app.post("/requests/{id_request}/edit", dependencies=protected)
def request_update(request: Request, id_request: int, form=Depends(form_data)):
    current(request)
    request.state.back = f"/requests/{id_request}/edit"
    run("SELECT warehouse_edit_draft('request',%s,NULL,NULL,%s)",
        (id_request, Jsonb(positions(form, "qty_", "qty"))))
    return go(f"/requests/{id_request}", msg="Запрос изменён.")


@app.post("/requests/{id_request}/validate", dependencies=protected)
def request_validate(request: Request, id_request: int, decision: str = Form(...), reason: str = Form("")):
    current(request)
    decision = option(decision, ("approve", "reject"), "Решение")
    reason = field({"reason": reason}, "reason", "Причина отклонения", 500, required=False)
    return mutate(request, f"/requests/{id_request}", "SELECT warehouse_validate_request(%s,%s,%s)",
                  (id_request, decision == "approve", reason or None),
                  "Резервирование выполнено." if decision == "approve" else "Запрос отклонён.")


@app.post("/requests/{id_request}/instruction", dependencies=protected)
def request_instruction(request: Request, id_request: int, itype: str = Form(...),
                        destination: str = Form("")):
    current(request)
    action = option(itype, ("ship", "wait", "cancel"), "Инструкция")
    dest = integer(destination, "Конечный пункт") if action == "ship" else None
    return mutate(request, f"/requests/{id_request}", "SELECT warehouse_register_instruction(%s,%s,%s)",
                  (id_request, action, dest),
                  "Резерв отменён и доступное количество пересчитано." if action == "cancel" else
                  "Инструкция магазина зарегистрирована.")


# ------------------------------ накладные ------------------------------
@app.get("/shipments")
def shipments(request: Request, tab: str = "invoices"):
    emp = current(request)
    collections = {"invoices": lists.SHIPMENTS, "tasks": lists.SHIP_TASKS, "reserves": lists.SHIP_RESERVES}
    option(tab, collections, "Раздел отгрузки")
    dests = rows("SELECT id_destination,dest_type,name FROM destination ORDER BY name,id_destination") if tab == "reserves" else ()
    return list_page(request, emp, collections[tab], template="shipments.html", tab=tab, tabs=collections,
                     dests=dests, fixed={"tab": tab}, preset=lists.AVAILABLE if tab == "reserves" else "")


@app.post("/shipments/manual", dependencies=protected)
def shipment_manual(request: Request, form=Depends(form_data)):
    current(request)
    selected = [integer(key[4:], "Резерв") for key in form.keys() if key.startswith("res_")]
    if not selected:
        invalid("Выберите хотя бы один резерв.")
    return mutate(request, "/shipments?tab=reserves", "SELECT warehouse_create_shipment_manual(%s,%s) AS id",
                  (integer(form.get("destination"), "Конечный пункт"), Jsonb(selected)),
                  "Накладная оформлена из выбранных резервов.", created="/shipments/{}")


@app.post("/shipments/create", dependencies=protected)
def shipment_create(request: Request, instruction: int = Form(...)):
    current(request)
    return mutate(request, "/shipments?tab=tasks", "SELECT warehouse_create_shipment(%s) AS id",
                  (integer(instruction, "Инструкция"),), "Накладная оформлена.", created="/shipments/{}")


@app.get("/shipments/{id_shipment}")
def shipment_detail(request: Request, id_shipment: int):
    emp = current(request)
    shipment = row("""SELECT sh.*, st.name AS store, w.name AS warehouse,d.name AS destination
        FROM shipment sh JOIN store st USING (id_store) JOIN warehouse w USING (id_warehouse)
        JOIN destination d USING (id_destination) WHERE sh.id_shipment=%s""", (id_shipment,))
    if shipment is None:
        raise HTTPException(404, "Накладная не найдена.")
    items = rows("""SELECT p.sku,p.name,r.id_request,si.id_reservation,si.qty
        FROM shipment_item si JOIN reservation r USING (id_reservation) JOIN stock s USING (id_stock)
        JOIN product p USING (id_product) WHERE si.id_shipment=%s ORDER BY p.sku,si.id_reservation""", (id_shipment,))
    return page(request, "shipment_detail.html", emp, shipment=shipment, items=items)


@app.post("/shipments/{id_shipment}/{action}", dependencies=protected)
def shipment_action(request: Request, id_shipment: int, action: str):
    current(request)
    messages = {"collect": "Накладная собрана.", "ship": "Товар отгружен и списан со склада.",
                "cancel": "Накладная отменена, резерв сохранён."}
    option(action, messages, "Действие с накладной")
    return mutate(request, f"/shipments/{id_shipment}", "SELECT warehouse_shipment_action(%s,%s)",
                  (id_shipment, action), messages[action])


# ------------------------------ остатки и журналы ------------------------------
@app.get("/stock")
def stock_page(request: Request):
    emp = current(request)
    return list_page(request, emp, lists.STOCK, template="stock.html")


@app.post("/stock/{id_stock}/adjust", dependencies=protected)
def stock_adjust(request: Request, id_stock: int, qty_fact: int = Form(...), reason: str = Form("")):
    require_manager(request)
    return mutate(request, "/stock", "SELECT warehouse_adjust_stock(%s,%s,%s)",
                  (id_stock, integer(qty_fact, "Фактическое количество", minimum=0),
                   field({"reason": reason}, "reason", "Причина", 500)),
                  "Остаток скорректирован. Движение доступно в журнале.")


@app.post("/maintenance/expire", dependencies=protected)
def expire(request: Request):
    require_manager(request)
    return mutate(request, "/supplies", "SELECT warehouse_expire_supplies()", None, "Просроченные поставки отмечены.")


@app.get("/journal")
def journal(request: Request, tab: str = "operations"):
    emp = current(request)
    parts = {"operations": lists.OPERATIONS, "audit": lists.AUDIT,
             "reconciliation": lists.RECONCILIATION, "overdue": lists.OVERDUE}
    option(tab, parts, "Раздел журнала")
    identity_columns = {"id_notice": "o.id_notice", "id_shipment": "o.id_shipment", "id_stock": "o.id_stock"}
    identity_filters = {key: request.query_params[key] for key in identity_columns if request.query_params.get(key)}
    return list_page(request, emp, parts[tab], template="journal.html", tabs=parts, tab=tab, fixed={"tab": tab},
                     identities=identity_columns if tab == "operations" else None, identity_filters=identity_filters,
                     preset="v.mismatch" if tab == "reconciliation" else "",
                     links={"id_notice": "/supplies/", "id_shipment": "/shipments/", "id_request": "/requests/"})


@app.get("/reports")
def reports(request: Request):
    emp = current(request)
    return list_page(request, emp, lists.REPORTS_LIST, template="reports.html",
                     links={"id_report": "/reports/", "id_request": "/requests/", "id_notice": "/supplies/"})


@app.get("/reports/{id_report}")
def report_detail(request: Request, id_report: int):
    emp = current(request)
    report = row("""SELECT r.*,s.name AS store FROM report r JOIN store s USING (id_store)
        WHERE r.id_report=%s""", (id_report,))
    if report is None:
        raise HTTPException(404, "Отчёт не найден.")
    return page(request, "report_detail.html", emp, report=report)


# ------------------------------ аналитика ------------------------------
@app.get("/analytics")
def analytics(
    request: Request, report: int = 1, date_from: str = "", date_to: str = "",
    warehouse_id: str = "", store_id: str = "", product_id: str = "", source: str = "live", product_q: str = "",
):
    emp = current(request)
    if report not in REPORTS or source not in ("live", "snapshot"):
        raise HTTPException(400, "Выберите отчёт и источник данных.")
    today = datetime.now(timezone.utc).date()
    start = day(date_from, "С") or today - timedelta(days=30)
    end = day(date_to, "До") or today + timedelta(days=1)
    if start >= end:
        raise HTTPException(400, "Дата начала должна быть раньше даты окончания.")
    wh, store, product = (integer(value, label) if value else None
                          for value, label in ((warehouse_id, "Склад"), (store_id, "Магазин"), (product_id, "Товар")))
    warehouses, stores = warehouse_options(), store_options()
    if wh is not None and wh not in {w["id_warehouse"] for w in warehouses}:
        raise HTTPException(403, "Склад недоступен.")
    if store is not None and store not in {s["id_store"] for s in stores}:
        raise HTTPException(404, "Магазин не найден.")
    if product is not None and not row("""SELECT id_product FROM product
        WHERE id_product=%s AND (%s::int IS NULL OR id_store=%s)""", (product, store, store)):
        raise HTTPException(404, "Товар не найден в выбранном магазине.")

    use_snapshot = report == 8 and source == "snapshot"
    refreshed_at = row("SELECT warehouse_analytics_refreshed_at() AS value")["value"] if report == 8 else None
    filters = dict(date_from=start, date_to=end, warehouse_id=wh, store_id=store,
                   product_id=product, use_snapshot=use_snapshot)
    order = {
        1: ("warehouse", "store", "sku"), 2: ("queue_position",), 3: ("expected_date", "id_notice"),
        4: ("warehouse", "store", "sku"), 5: ("instructed_at", "id_instruction", "id_reservation"),
        6: ("warehouse", "store", "place", "sku"), 7: ("warehouse", "place", "store"),
        8: ("warehouse", "store", "movement_day"),
    }[report]
    columns = REPORTS[report].columns
    ties = tuple(dict.fromkeys((*order, *(key for key, _ in columns))))
    result = paginate(request, report_statement(report), filters, columns, order[0],
                      default_direction="asc", tie=ties)
    return page(request, "analytics.html", emp, selected=report, reports=REPORTS, report=REPORTS[report],
                filters=filters, warehouses=warehouses, stores=stores,
                products=product_options(store, product_q.strip(), emp["id_warehouse"], product),
                product_q=product_q, result=result, refreshed_at=refreshed_at)


# ------------------------------ справочники ------------------------------
@app.get("/refs")
def refs(request: Request, kind: str = "store"):
    emp = current(request)
    ref = get_reference(kind)
    return list_page(request, emp, ref.listing, template="refs.html", kind=kind,
                     tabs={k: v.listing for k, v in REFERENCES.items()}, fixed={"kind": kind})


def require_manager(request: Request):
    emp = current(request)
    if emp["role"] != "manager":
        raise HTTPException(403, "Операция доступна только менеджеру.")
    return emp


def get_reference(kind):
    if kind not in REFERENCES:
        raise HTTPException(404, "Справочник не найден.")
    return REFERENCES[kind]


@app.get("/refs/{kind}/new")
def reference_new(request: Request, kind: str):
    emp = require_manager(request)
    return page(request, "reference_form.html", emp, kind=kind, ref=get_reference(kind), item=None,
                stores=store_options() if kind == "product" else ())


@app.get("/refs/{kind}/{ident}")
def reference_edit(request: Request, kind: str, ident: int):
    emp = require_manager(request)
    ref = get_reference(kind)
    item = row(sql.SQL("SELECT * FROM ({}) records WHERE {}=%s").format(
        sql.SQL(ref.listing.statement), sql.Identifier(ref.listing.key)), (ident,))
    if item is None:
        raise HTTPException(404, "Запись не найдена.")
    if kind == "employee" and not (item["role"] == "employee" or item["id_employee"] == emp["id_employee"]):
        raise HTTPException(403, "Этот сотрудник недоступен для редактирования.")
    return page(request, "reference_form.html", emp, kind=kind, ref=ref, item=item, stores=())


@app.post("/refs/{kind}", dependencies=protected)
def reference_create(request: Request, kind: str, form=Depends(form_data)):
    require_manager(request)
    values = reference_values(get_reference(kind), form, existing=False)
    return mutate(request, f"/refs?kind={kind}", "SELECT warehouse_save_reference(%s,NULL,%s)",
                  (kind, Jsonb(values)), "Запись создана.")


@app.post("/refs/{kind}/{ident}", dependencies=protected)
def reference_update(request: Request, kind: str, ident: int, form=Depends(form_data)):
    require_manager(request)
    values = reference_values(get_reference(kind), form, existing=True)
    return mutate(request, f"/refs?kind={kind}", "SELECT warehouse_save_reference(%s,%s,%s)",
                  (kind, ident, Jsonb(values)), "Изменения сохранены.")


@app.post("/refs/employee/{ident}/active", dependencies=protected)
def employee_active(request: Request, ident: int, active: str = Form(...)):
    require_manager(request)
    active = option(active, ("true", "false"), "Состояние") == "true"
    return mutate(request, "/refs?kind=employee", "SELECT warehouse_set_employee_active(%s,%s)",
                  (ident, active), "Сотрудник активирован." if active else "Сотрудник деактивирован.")


@app.post("/refs/destination/{ident}/delete", dependencies=protected)
def destination_delete(request: Request, ident: int):
    require_manager(request)
    return mutate(request, "/refs?kind=destination", "SELECT warehouse_remove_destination(%s)",
                  (ident,), "Пункт назначения удалён.")
