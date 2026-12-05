import re
import secrets
import socket
from http.cookiejar import CookieJar
from threading import Thread
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

import psycopg
import pytest
import uvicorn
from psycopg import sql
from psycopg.types.json import Jsonb

from app import db as web_db
from app.main import app
from migrate import install
from test_db import fn

WEB_PASSWORD = secrets.token_urlsafe(24)


@pytest.fixture
def access_data(db):
    db.execute("INSERT INTO warehouse(code,name,address) VALUES ('W2','Склад 2','другой адрес')")
    db.execute("INSERT INTO employee(id_warehouse,full_name,role) VALUES (2,'Другой сотрудник','employee')")
    db.execute("""
        INSERT INTO warehouse_db_principal(login_role,id_employee,id_store) VALUES
            ('warehouse_test_employee',1,NULL), ('warehouse_test_manager',2,NULL),
            ('warehouse_test_shop_a',NULL,1), ('warehouse_test_shop_b',NULL,2)
    """)
    docs = []
    for employee, warehouse, product, store in ((1, 1, 1, 1), (3, 2, 4, 2)):
        items = Jsonb([{"product_id": product, "qty": 10}])
        receipt = fn(db, "fn_create_supply(%s,%s,%s,'Поставщик',current_date,%s)", employee, store, warehouse, items)
        fn(db, "fn_accept_supply(%s,%s,%s)", employee, receipt,
           Jsonb([{"product_id": product, "accepted_qty": 10}]))
        pick = fn(db, "fn_create_request(%s,%s,%s)", employee, store,
                  Jsonb([{"product_id": product, "qty": 5}]))
        fn(db, "fn_validate_request(%s,%s,true)", employee, pick)
        reserve, stock = db.execute(
            "SELECT id_reservation,id_stock FROM reservation WHERE id_request=%s", (pick,)
        ).fetchone()
        shipment = fn(db, "fn_create_shipment_manual(%s,1,%s)", employee, Jsonb([reserve]))
        fn(db, "fn_shipment_collect(%s,%s)", employee, shipment)
        docs.append(dict(receipt=receipt, pick=pick, reserve=reserve, stock=stock, shipment=shipment, product=product))
    return docs


def create_web_accounts(db):
    for ident, login in ((1, "clerk-a"), (2, "manager-a"), (3, "clerk-b")):
        db.execute("SELECT warehouse_set_password(%s,%s,%s)", (ident, login, WEB_PASSWORD))


def test_fresh_migration_as_separate_migrator(empty_test_dsn, restricted_dsn):
    with psycopg.connect(restricted_dsn(empty_test_dsn, "migrator"), autocommit=True) as conn:
        install(conn, demo=True)
        install(conn, demo=True)
        assert conn.execute("SELECT session_user").fetchone()[0] == "warehouse_migrator"
        assert conn.execute("""
            SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class
            WHERE relnamespace=current_schema()::regnamespace AND relkind IN ('r','v','S')
        """).fetchall() == [("warehouse_owner",)]
        assert conn.execute("""
            SELECT DISTINCT pg_get_userbyid(proowner) FROM pg_proc WHERE pronamespace=current_schema()::regnamespace
        """).fetchall() == [("warehouse_owner",)]
        assert conn.execute("SELECT count(*) FROM warehouse_schema_migration").fetchone()[0] == 7
        assert conn.execute("SELECT count(*) FROM v_stock_reconciliation WHERE mismatch").fetchone()[0] == 0


def test_role_and_definer_privileges(db, restricted):
    with restricted("app") as conn:
        assert conn.execute("""
            SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb,
                pg_has_role(session_user,'warehouse_owner','MEMBER'),
                has_schema_privilege(current_schema(),'CREATE'),
                has_table_privilege('stock','UPDATE'),
                has_function_privilege('fn_adjust_stock(integer,integer,integer,text)','EXECUTE'),
                has_function_privilege('warehouse_set_password(integer,text,text)','EXECUTE'),
                pg_has_role(session_user,'warehouse_manager','SET')
            FROM pg_roles WHERE rolname=session_user
        """).fetchone() == (False,) * 10
    defs = db.execute("""
        SELECT p.proconfig, pg_get_userbyid(p.proowner),
            EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                    WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
        FROM pg_proc p WHERE p.pronamespace=current_schema()::regnamespace AND p.prosecdef
    """).fetchall()
    assert defs
    assert all(config[0].startswith("search_path=pg_catalog, stage1_") and config[0].endswith(", pg_temp")
               and owner == "warehouse_owner" and not public_execute for config, owner, public_execute in defs)


@pytest.mark.parametrize(("shop", "index"), [("shop_a", 0), ("shop_b", 1)])
def test_store_rls_on_all_operational_objects(access_data, restricted, shop, index):
    own = access_data[index]
    with restricted(shop) as conn:
        conn.execute("SELECT set_config('app.store_id', %s, false)", (str(2 - index),))
        assert fn(conn, "fn_current_store()") == index + 1
        expected = {
            "store": ("id_store", index + 1),
            "product": ("id_product", own["product"]),
            "supply_notice": ("id_notice", own["receipt"]),
            "supply_item": ("id_notice", own["receipt"]),
            "request": ("id_request", own["pick"]),
            "request_item": ("id_request", own["pick"]),
            "reservation": ("id_reservation", own["reserve"]),
            "shipment": ("id_shipment", own["shipment"]),
            "shipment_item": ("id_shipment", own["shipment"]),
            "stock": ("id_stock", own["stock"]),
            "report": ("id_store", index + 1),
            "stock_operation": ("id_stock", own["stock"]),
            "stock_available": ("id_stock", own["stock"]),
            "v_reservation_state": ("id_reservation", own["reserve"]),
        }
        for relation, (column, identity) in expected.items():
            query = sql.SQL("SELECT DISTINCT {} FROM {}").format(sql.Identifier(column), sql.Identifier(relation))
            found = conn.execute(query).fetchall()
            if relation == "product" and shop == "shop_a":
                assert set(found) == {(1,), (2,), (3,)}
            else:
                assert found == [(identity,)], relation
        for query in (
            "SELECT * FROM v_ship_tasks",
            "SELECT * FROM v_stock_reconciliation",
            "SELECT * FROM audit_log",
            "SELECT fn_ship_condition(1)",
            "SELECT * FROM warehouse_current_staff()",
            "UPDATE stock SET qty=qty",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)


def test_unmapped_store_cannot_choose_its_identity(db, restricted):
    db.execute("INSERT INTO warehouse_db_principal(login_role,id_store) VALUES ('warehouse_test_shop_a',1)")
    with restricted("shop_b") as conn:
        conn.execute("SET app.store_id = '1'")
        assert fn(conn, "fn_current_store()") is None
        assert conn.execute("SELECT count(*) FROM product").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM stock_available").fetchone()[0] == 0


def test_employee_and_manager_sql_permissions(db, access_data, restricted):
    own, foreign = access_data
    with restricted("employee") as conn:
        assert conn.execute("SELECT id_warehouse FROM warehouse").fetchall() == [(1,)]
        assert conn.execute("SELECT id_request FROM request").fetchall() == [(own["pick"],)]
        assert conn.execute("SELECT id_shipment FROM shipment").fetchall() == [(own["shipment"],)]
        assert conn.execute("SELECT count(*) FROM report").fetchone()[0] == 3
        for query in (
            "UPDATE stock SET qty=qty",
            "INSERT INTO store(name,inn,email) VALUES ('test','123','test@example.invalid')",
            "SELECT fn_shipment_ship(1,1)",
            "SELECT warehouse_adjust_stock(1,20,'test')",
            "SELECT warehouse_expire_supplies()",
            "SELECT warehouse_add_product(1,'X','X','шт')",
            "SELECT * FROM warehouse_auth_account",
            "SELECT * FROM warehouse_web_session",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            fn(conn, "warehouse_shipment_action(%s,'ship')", foreign["shipment"])
        conn.execute("SET app.employee_id = '2'")
        fn(conn, "warehouse_shipment_action(%s,'ship')", own["shipment"])
    assert db.execute("SELECT id_employee FROM stock_operation WHERE op_type='SHIP'").fetchall() == [(1,)]
    with restricted("manager") as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            fn(conn, "warehouse_adjust_stock(%s,20,'test')", foreign["stock"])
        fn(conn, "warehouse_adjust_stock(%s,6,'Инвентаризация')", own["stock"])
        fn(conn, "warehouse_add_product(1,'MGR-1','Добавлено менеджером','шт')")
    assert db.execute("SELECT id_employee FROM stock_operation WHERE op_type='ADJUST'").fetchall() == [(2,)]
    assert db.execute("SELECT changed_by FROM audit_log WHERE new_data->>'sku'='MGR-1'").fetchall() == [(2,)]


def test_manager_expiry_is_scoped_and_audited(db, access_data, restricted):
    ids = []
    for employee, warehouse, product, store in ((1, 1, 1, 1), (3, 2, 4, 2)):
        ids.append(fn(db, "fn_create_supply(%s,%s,%s,'Поставщик',current_date-1,%s)", employee, store, warehouse,
                      Jsonb([{"product_id": product, "qty": 1}])))
    with restricted("manager") as conn:
        assert fn(conn, "warehouse_expire_supplies()") == 1
    assert db.execute("SELECT id_employee,id_notice FROM report WHERE report_type='supply_overdue'").fetchall() == [
        (2, ids[0])
    ]
    assert db.execute("SELECT status FROM supply_notice WHERE id_notice=%s", (ids[1],)).fetchone()[0] == "Пришло"


def test_web_sql_session_is_required_and_actor_parameters_are_not_trusted(db, access_data, restricted):
    create_web_accounts(db)
    with restricted("app") as conn:
        assert conn.execute("SELECT count(*) FROM stock").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            fn(conn, "warehouse_create_request(1,%s)", Jsonb([{"product_id": 1, "qty": 2}]))
        assert fn(conn, "warehouse_login('unknown-login',%s)", WEB_PASSWORD) is None
        assert fn(conn, "warehouse_login('clerk-a','incorrect password')") is None
        token = fn(conn, "warehouse_login('clerk-a',%s)", WEB_PASSWORD)
        assert re.fullmatch(r"[a-f0-9]{64}", token)
        conn.execute("SELECT set_config('app.session_token', %s, false)", (token,))
        conn.execute("SET app.employee_id = '2'")
        assert conn.execute("SELECT id_employee FROM warehouse_current_staff()").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            fn(conn, "warehouse_add_product(1,'X','X','шт')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            fn(conn, "warehouse_create_supply(2,2,'X',current_date,%s)", Jsonb([{"product_id": 4, "qty": 2}]))
        pick = fn(conn, "warehouse_create_request(1,%s)", Jsonb([{"product_id": 1, "qty": 2}]))
        assert db.execute("SELECT id_warehouse FROM request WHERE id_request=%s", (pick,)).fetchone()[0] == 1
        assert db.execute("SELECT changed_by FROM audit_log WHERE table_name='request' AND row_id=%s",
                          (str(pick),)).fetchall() == [(1,)]
        digest = db.execute("SELECT encode(token_digest,'hex') FROM warehouse_web_session").fetchone()[0]
        assert token != digest
        assert len(digest) == 64


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Browser:
    def __init__(self, base):
        self.base = base
        self.cookies = CookieJar()
        self.client = build_opener(HTTPCookieProcessor(self.cookies), NoRedirect())

    def call(self, path, form=None, headers=None):
        data = urlencode(form, doseq=True).encode() if form is not None else None
        try:
            response = self.client.open(Request(self.base + path, data=data, headers=headers or {}), timeout=8)
        except HTTPError as error:
            response = error
        with response:
            return response.status, response.read().decode("utf-8"), response.headers

    def csrf(self, path):
        status, content, _ = self.call(path)
        assert status == 200
        return re.search(r'name="csrf_token" value="([a-f0-9]{64})"', content).group(1)

    def login(self, username, password=WEB_PASSWORD):
        token = self.csrf("/login")
        return self.call("/login", {"username": username, "password": password, "csrf_token": token})


@pytest.fixture
def web(db, test_dsn, restricted_dsn, access_data, monkeypatch):
    create_web_accounts(db)
    monkeypatch.setattr(web_db, "DSN", restricted_dsn(test_dsn, "app"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                sleep(0.03)
            assert server.started
            yield lambda: Browser(f"http://127.0.0.1:{port}")
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            assert not thread.is_alive()


def test_http_login_wrong_password_and_valid_cookie(web):
    browser = web()
    status, _, _ = browser.call("/login", {"username": "clerk-a", "password": WEB_PASSWORD})
    assert status == 403
    status, content, _ = browser.login("clerk-a", "incorrect password")
    assert status == 401
    assert "Вход не выполнен" in content
    assert browser.call("/")[2]["Location"] == "/login"
    status, _, headers = browser.login("clerk-a")
    assert status == 303
    cookie = next(value for value in headers.get_all("Set-Cookie") if value.startswith("warehouse_session="))
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Max-Age=28800" in cookie
    status, content, headers = browser.call("/")
    assert status == 200 and "Сотр" in content
    assert headers["Cache-Control"] == "no-store"
    assert all(browser.call(path)[0] == 200 for path in
               ("/stock", "/supplies", "/requests", "/shipments", "/journal", "/reports", "/refs"))


def test_http_identity_logout_and_deactivation(db, web):
    browser = web()
    assert browser.call("/", headers={"Cookie": "emp=2"})[0] == 303
    assert browser.call("/", headers={"Cookie": "warehouse_session=" + secrets.token_hex(32)})[0] == 303
    assert browser.login("clerk-a")[0] == 303
    csrf = browser.csrf("/")
    raw = next(cookie.value for cookie in browser.cookies if cookie.name == "warehouse_session")
    status, page, _ = browser.call("/", headers={"Cookie": f"emp=2; warehouse_session={raw}"})
    assert status == 200 and "Сотр" in page and "· менеджер ·" not in page
    assert browser.call("/logout")[0] == 405
    assert browser.call("/logout", {"csrf_token": csrf})[0] == 303
    assert browser.call("/", headers={"Cookie": f"warehouse_session={raw}"})[0] == 303
    assert browser.login("clerk-a")[0] == 303
    db.execute("UPDATE employee SET is_active=false WHERE id_employee=1")
    assert browser.call("/")[0] == 303
    assert browser.login("clerk-a")[0] == 401
    db.execute("UPDATE employee SET is_active=true WHERE id_employee=1")
    assert browser.call("/")[0] == 303


def test_http_session_expiry_and_password_change(db, web):
    browser = web()
    assert browser.login("clerk-a")[0] == 303
    db.execute("UPDATE warehouse_web_session SET expires_at=now()-interval '1 second' WHERE id_employee=1")
    assert browser.call("/")[0] == 303
    assert browser.login("clerk-a")[0] == 303
    new_password = "Stage2 changed in test only"
    db.execute("SELECT warehouse_set_password(1,'clerk-a',%s)", (new_password,))
    assert browser.call("/")[0] == 303
    assert browser.login("clerk-a")[0] == 401
    assert browser.login("clerk-a", new_password)[0] == 303


def test_http_employee_role_and_foreign_warehouse_checks(web, access_data):
    browser = web()
    assert browser.login("clerk-a")[0] == 303
    csrf = browser.csrf("/")
    own, foreign = access_data
    assert browser.call(f"/supplies/{foreign['receipt']}")[0] == 404
    assert browser.call(f"/requests/{foreign['pick']}")[0] == 404
    assert browser.call(f"/supplies/{own['receipt']}")[0] == 200
    assert browser.call(f"/shipments/{foreign['shipment']}/ship", {"csrf_token": csrf})[0] == 403
    assert browser.call("/maintenance/expire", {"csrf_token": csrf})[0] == 403
    assert browser.call(f"/stock/{own['stock']}/adjust",
                        {"csrf_token": csrf, "qty_fact": 20, "reason": "test"})[0] == 403
    assert browser.call("/refs/product",
                        {"csrf_token": csrf, "id_store": 1, "sku": "HTTP-T", "name": "test"})[0] == 403
    assert browser.call(f"/shipments/{own['shipment']}/ship", {})[0] == 403
    assert browser.call(f"/shipments/{own['shipment']}/ship", {"csrf_token": csrf})[0] == 303


def test_http_manager_edits_only_with_csrf(db, web, access_data):
    browser = web()
    assert browser.login("manager-a")[0] == 303
    data = {"id_store": 1, "sku": "HTTP-M", "name": "Менеджер"}
    assert browser.call("/refs/product", data)[0] == 403
    assert browser.call("/refs/product", {**data, "csrf_token": "0" * 64})[0] == 403
    csrf = browser.csrf("/refs")
    assert browser.call("/refs/product", {**data, "csrf_token": csrf},
                        headers={"Origin": "https://unrelated.example"})[0] == 403
    assert browser.call("/refs/product", {**data, "csrf_token": csrf})[0] == 303
    assert db.execute("SELECT changed_by FROM audit_log WHERE new_data->>'sku'='HTTP-M'").fetchone()[0] == 2
    own, foreign = access_data
    form = {"qty_fact": 20, "reason": "Проверка", "csrf_token": csrf}
    assert browser.call(f"/stock/{foreign['stock']}/adjust", form)[0] == 403
    assert browser.call(f"/stock/{own['stock']}/adjust", form)[0] == 303
    assert db.execute("SELECT id_employee FROM stock_operation WHERE op_type='ADJUST'").fetchone()[0] == 2


def test_http_employee_full_business_flow(db, web):
    browser = web()
    assert browser.login("clerk-a")[0] == 303
    csrf = browser.csrf("/")

    def submit(path, **form):
        status, _, headers = browser.call(path, {"csrf_token": csrf, **form})
        assert status == 303 and "err=" not in headers["Location"], (path, status, headers["Location"])

    submit("/supplies/new", store=1, warehouse=1, supplier="Stage 2 HTTP", expected="2026-12-14", qty_1=7)
    notice = db.execute("SELECT id_notice FROM supply_notice WHERE supplier_name='Stage 2 HTTP'").fetchone()[0]
    submit(f"/supplies/{notice}/accept", acc_1=3)
    submit("/requests/new", store=1, qty_1=5)
    pick = db.execute("SELECT max(id_request) FROM request WHERE req_type='pick'").fetchone()[0]
    submit(f"/requests/{pick}/validate", decision="approve")
    submit(f"/requests/{pick}/instruction", itype="ship", destination=1)
    instruction = db.execute("SELECT id_request FROM request WHERE id_parent_request=%s", (pick,)).fetchone()[0]
    submit("/shipments/create", instruction=instruction)
    shipment = db.execute("SELECT id_shipment FROM shipment WHERE id_request=%s", (instruction,)).fetchone()[0]
    submit(f"/shipments/{shipment}/collect")
    submit(f"/shipments/{shipment}/ship")
    assert db.execute("SELECT qty,reserved FROM stock WHERE id_product=1 AND id_warehouse=1").fetchone() == (8, 5)
    assert db.execute("SELECT status FROM shipment WHERE id_shipment=%s", (shipment,)).fetchone()[0] == "Отгружена"
    assert db.execute("SELECT count(*) FROM v_stock_reconciliation WHERE mismatch").fetchone()[0] == 0
    assert db.execute("SELECT id_employee FROM report WHERE id_request=%s AND report_type='shipment'",
                      (instruction,)).fetchall() == [(1,)]
