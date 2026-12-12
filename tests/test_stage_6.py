import re
from urllib.parse import urlencode

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

import migrate
from app import db as web_db
from performance.run import DOMAIN
from test_stage_2 import access_data, web


def signed_in(web, role="clerk-a"):
    browser = web()
    assert browser.login(role)[0] == 303
    csrf = browser.csrf("/")

    def submit(path, **values):
        return browser.call(path, {"csrf_token": csrf, **values})

    return browser, submit


def first(conn, statement, params=None):
    return conn.execute(statement, params).fetchone()[0]


def test_reference_crud_audit_and_foreign_key(web, db):
    browser, submit = signed_in(web, "manager-a")
    store = dict(name="Контрольный магазин", inn="1270000001", email="test@example.org", min_ship_qty=3, ship_deadline_h=48)
    assert submit("/refs/store", **store)[0] == 303
    ident = first(db, "SELECT id_store FROM store WHERE inn=%s", (store["inn"],))
    assert browser.call(f"/refs/store/{ident}")[0] == 200
    assert submit(f"/refs/store/{ident}", **(store | {"name": "Переименованный магазин"}))[0] == 303
    assert "Переименованный магазин" in browser.call("/refs?" + urlencode({"q": "Переименованный"}))[1]
    status, content, _ = submit("/refs/store", **store)
    assert status == 409 and "уже существует" in content and "23505" not in content
    assert submit("/refs/product", id_store=999999, sku="FK-1", name="Новый товар")[0] == 409
    assert submit("/refs/product", id_store=ident, sku="CRUD-1", name="Новый товар")[0] == 303
    product = first(db, "SELECT id_product FROM product WHERE sku='CRUD-1'")
    assert submit(f"/refs/product/{product}", id_store=1, sku="CRUD-2", name="Исправленный товар", unit="шт")[0] == 303
    assert db.execute("SELECT id_store,sku FROM product WHERE id_product=%s", (product,)).fetchone() == (ident, "CRUD-2")
    assert submit("/refs/destination", name="Временный пункт", dest_type="ПВЗ", address="Учебный адрес")[0] == 303
    destination = first(db, "SELECT id_destination FROM destination WHERE name='Временный пункт'")
    assert submit(f"/refs/destination/{destination}", name="Пункт", dest_type="Склад", address="Улица 2")[0] == 303
    assert submit(f"/refs/destination/{destination}/delete")[0] == 303
    assert submit("/refs/destination/1/delete")[0] == 409
    assert first(db, "SELECT count(*) FROM destination WHERE id_destination=%s", (destination,)) == 0
    assert db.execute("""SELECT operation, changed_by FROM audit_log
        WHERE table_name='destination' AND row_id=%s ORDER BY id_audit""", (str(destination),)).fetchall() == [
        ("INSERT", 2), ("UPDATE", 2), ("DELETE", 2)]


def test_employee_activation_and_reference_scope(web, db, restricted):
    clerk, clerk_submit = signed_in(web)
    _, manager = signed_in(web, "manager-a")
    assert clerk_submit("/refs/warehouse", name="Новый", code="W9", address="Улица 1")[0] == 403
    assert manager("/refs/warehouse", name="Новый", code="W9", address="Улица 1")[0] == 303
    assert manager("/refs/warehouse/1", name="Склад 1 обновлён", code="W1", address="Улица 2")[0] == 303
    assert manager("/refs/warehouse/2", name="Чужой", code="W2", address="Улица 3")[0] == 403
    assert manager("/refs/employee", name="Новый сотрудник", role="manager", id_warehouse=2)[0] == 303
    assert db.execute("SELECT role,id_warehouse FROM employee WHERE full_name='Новый сотрудник'").fetchone() == ("employee", 1)
    assert manager("/refs/employee/3/active", active="false")[0] == 403
    assert manager("/refs/employee/2/active", active="false")[0] == 403
    assert manager("/refs/employee/1", name="Сотрудник после правки")[0] == 303
    assert manager("/refs/employee/1/active", active="false")[0] == 303
    assert clerk.call("/")[2]["Location"] == "/login"
    assert manager("/refs/employee/1/active", active="true")[0] == 303
    assert clerk.login("clerk-a")[0] == 303
    with restricted("employee") as conn:
        assert not first(conn, "SELECT has_function_privilege('warehouse_save_reference(text,int,jsonb)','EXECUTE')")
        assert not first(conn, "SELECT has_table_privilege('employee','UPDATE')")
    with restricted("shop_a") as conn:
        assert not first(conn, "SELECT has_function_privilege('warehouse_edit_draft(text,int,text,date,jsonb)','EXECUTE')")


def test_failed_forms_are_localized_and_leave_no_documents(web, db):
    browser, submit = signed_in(web)
    counts = first(db, "SELECT count(*) FROM request")
    for form in ({"qty_1": 2}, {"store": 1, "qty_1": -3}, {"store": 1, "qty_1": "3.2"},
                 {"store": 1, "qty_1": 0}, {"store": 1}, {"store": 1, "qty_1": [1, 2]},
                 {"store": 1, "qty_1": 2147483648}):
        status, content, _ = submit("/requests/new", **form)
        assert status == 422 and "Действие не выполнено" in content
        assert "Traceback" not in content and "SELECT warehouse" not in content
    assert first(db, "SELECT count(*) FROM request") == counts
    assert submit("/supplies/new", store=1, supplier="Контроль", expected="2026-02-30", qty_1=1)[0] == 422
    assert browser.call("/requests/999999")[0] == 404
    assert browser.call("/stock?sort=not_a_column")[0] == 422
    assert browser.call("/stock?size=9")[0] == 422


def test_supply_draft_receipt_and_reports(web, db):
    browser, submit = signed_in(web)
    assert submit("/supplies/new", store=1, supplier="ООО Контроль", expected="2026-12-17", qty_2=7)[0] == 303
    notice = first(db, "SELECT max(id_notice) FROM supply_notice")
    path = f"/supplies/{notice}"
    assert browser.call(path + "/edit")[0] == 200
    assert submit(path + "/edit", supplier="ООО Контроль", expected="2026-12-18", qty_2=7, qty_3=2)[0] == 303
    assert submit(path + "/accept", acc_2=4)[0] == 422
    assert first(db, "SELECT status FROM supply_notice WHERE id_notice=%s", (notice,)) == "Пришло"
    assert submit(path + "/accept", acc_2=4, acc_3=3)[0] == 303
    assert submit(path + "/accept", acc_2=4, acc_3=3)[0] == 409
    assert submit(path + "/edit", supplier="Поздно", expected="2026-12-19", qty_2=1)[0] == 409
    assert db.execute("""SELECT p.sku,s.qty FROM stock s JOIN product p USING (id_product)
        WHERE p.sku IN ('A2','A3') ORDER BY p.sku""").fetchall() == [("A2", 4), ("A3", 3)]
    assert db.execute("""SELECT qty_delta FROM stock_operation WHERE id_notice=%s ORDER BY qty_delta""",
                      (notice,)).fetchall() == [(3,), (4,)]
    assert 'data-total="2"' in browser.call(f"/journal?id_notice={notice}&status=ACCEPT")[1]
    report = first(db, "SELECT id_report FROM report WHERE id_notice=%s", (notice,))
    status, content, _ = browser.call(f"/reports/{report}")
    assert status == 200 and "Позиции поставки" in content and "A2" in content
    assert "expected_qty" not in content and "Ожидалось" in content


def test_pick_edit_partial_reserve_and_cancel(web, db):
    browser, submit = signed_in(web)
    assert submit("/requests/new", store=1, qty_1=5)[0] == 303
    pick = first(db, "SELECT max(id_request) FROM request")
    target = f"/requests/{pick}"
    assert browser.call(target + "/edit")[0] == 200
    assert submit(target + "/edit", qty_1=7, qty_4=2)[0] == 409
    assert db.execute("SELECT id_product,ordered_qty FROM request_item WHERE id_request=%s", (pick,)).fetchall() == [(1, 5)]
    assert submit(target + "/edit", qty_1=7)[0] == 303
    assert submit(target + "/validate", decision="unknown")[0] == 422
    assert submit(target + "/validate", decision="approve")[0] == 303
    assert submit(target + "/validate", decision="approve")[0] == 409
    assert "Не хватает" in browser.call(target)[1]
    assert db.execute("SELECT ordered_qty,reserved_qty FROM reservation WHERE id_request=%s", (pick,)).fetchone() == (7, 5)
    assert submit(target + "/instruction", itype="cancel")[0] == 303
    assert first(db, "SELECT status FROM reservation WHERE id_request=%s", (pick,)) == "Отменено"
    assert first(db, "SELECT reserved FROM stock WHERE id_product=1 AND id_warehouse=1") == 5


def test_shipment_confirmation_inventory_and_scope(web, db, access_data):
    browser, submit = signed_in(web)
    other_shipment = access_data[1]["shipment"]
    assert browser.call(f"/shipments/{other_shipment}")[0] == 404
    assert submit(f"/shipments/{other_shipment}/ship")[0] == 403
    assert submit("/requests/new", store=1, qty_1=5)[0] == 303
    pick = first(db, "SELECT max(id_request) FROM request")
    assert submit(f"/requests/{pick}/validate", decision="approve")[0] == 303
    assert submit(f"/requests/{pick}/instruction", itype="ship", destination=1)[0] == 303
    instruction = first(db, "SELECT id_request FROM request WHERE id_parent_request=%s", (pick,))
    assert str(instruction) in browser.call("/shipments?tab=tasks")[1]
    status, _, headers = submit("/shipments/create", instruction=instruction)
    assert status == 303
    path = headers["Location"].split("?")[0]
    assert "Состав накладной" in browser.call(path)[1]
    assert submit(path + "/ship")[0] == 409
    assert submit(path + "/collect")[0] == 303
    assert submit(path + "/ship")[0] == 303
    assert submit(path + "/ship")[0] == 409
    shipment = int(path.rsplit("/", 1)[1])
    assert 'data-total="1"' in browser.call(f"/journal?id_shipment={shipment}&status=SHIP")[1]
    stock = access_data[0]["stock"]
    assert submit(f"/stock/{stock}/adjust", qty_fact=12, reason="Пересчёт")[0] == 403
    manager, adjust = signed_in(web, "manager-a")
    assert adjust(f"/stock/{stock}/adjust", qty_fact=3, reason="Пересчёт")[0] == 409
    assert adjust(f"/stock/{stock}/adjust", qty_fact=12, reason="Пересчёт")[0] == 303
    assert db.execute("SELECT qty,reserved FROM stock WHERE id_stock=%s", (stock,)).fetchone() == (12, 5)
    assert "Пересчёт" in manager.call(f"/journal?id_stock={stock}&status=ADJUST")[1]
    assert not first(db, "SELECT count(*) FROM v_stock_reconciliation WHERE mismatch")


def test_collection_search_filters_and_database_pagination(web, db):
    browser, _ = signed_in(web, "manager-a")
    db.execute("""INSERT INTO product(id_store,sku,name)
        SELECT 1,'PAGE-'||lpad(i::text,2,'0'),'Контрольная позиция' FROM generate_series(1,23) i""")
    url = "/refs?kind=product&q=PAGE-&store_id=1&sort=sku&direction=asc&size=10"
    status, content, _ = browser.call(url)
    assert status == 200 and 'data-total="23"' in content and "Страница 1 из 3" in content
    assert "PAGE-01" in content and "PAGE-10" in content and "PAGE-11" not in content
    assert "q=PAGE-&amp;store_id=1" in content
    content = browser.call(url + "&page=2")[1]
    assert "PAGE-11" in content and "PAGE-20" in content and "PAGE-21" not in content
    last = browser.call(url + "&page=999")[1]
    assert "Страница 3 из 3" in last and "PAGE-23" in last
    descending = browser.call(url.replace("direction=asc","direction=desc"))[1]
    assert descending.find("PAGE-23") < descending.find("PAGE-22") and "PAGE-01" not in descending
    assert 'data-total="0"' in browser.call(url.replace("store_id=1","store_id=2"))[1]
    filters = urlencode({"status": "Пришло", "date_from": "2000-01-01", "date_to": "2000-01-02"})
    assert 'data-total="0"' in browser.call("/supplies?" + filters)[1]


def test_analytics_pagination_runs_windows_over_all_rows(web, db):
    browser, _ = signed_in(web)
    for _ in range(13):
        pick = first(db, "SELECT fn_create_request(1,1,%s)", (Jsonb([{"product_id": 1, "qty": 9}]),))
        first(db, "SELECT fn_validate_request(1,%s,true)", (pick,))
    url = "/analytics?report=2&date_from=2000-01-01&date_to=2100-01-01&warehouse_id=1&size=10"
    assert 'data-total="13"' in browser.call(url)[1]
    second = browser.call(url + "&page=2")[1]
    assert "Страница 2 из 2" in second and re.search(r"<td>\s*11\s*</td>", second)
    assert not re.search(r"<td>\s*1\s*</td>\s*<td>\s*W1", second)
    broad = "/analytics?report=8&date_from=2025-01-01&date_to=2026-01-01&size=100&warehouse_id=1"
    assert 'data-total="365"' in browser.call(broad)[1]
    assert "Страница 4 из 4" in browser.call(broad + "&page=4")[1]
    assert 'data-total="365"' in browser.call(broad + "&sort=closing_qty&direction=asc")[1]
    assert browser.call(broad + "&warehouse_id=2")[0] == 403


def test_database_conflict_returns_http_409_and_rolls_back(web, db, monkeypatch):
    browser, submit = signed_in(web)
    options = conninfo_to_dict(web_db.DSN)["options"] + " -c lock_timeout=150ms"
    monkeypatch.setattr(web_db, "DSN", make_conninfo(web_db.DSN, options=options))
    with db.transaction():
        db.execute("SELECT fn_set_actor(1)")
        status, content, _ = submit("/requests/new", store=1, qty_1=1)
        assert status == 409 and "сейчас изменяется" in content
        assert "lock_timeout" not in content and "warehouse_write_guard" not in content
    assert first(db, "SELECT count(*) FROM request") == 2
    assert submit("/requests/new", store=1, qty_1=1)[0] == 303
    assert browser.call("/requests")[0] == 200


def test_stage_six_upgrade_preserves_demo_history(empty_test_dsn, monkeypatch):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        with monkeypatch.context() as previous:
            previous.setattr(migrate, "MIGRATIONS", migrate.MIGRATIONS[:-1])
            migrate.install(conn, demo=True)
        conn.execute("SELECT fn_refresh_daily_stock_movement()")
        previous_snapshot = first(conn, "SELECT refreshed_at FROM analytics_snapshot_state")

        def all_rows():
            return {name: conn.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(
                sql.Identifier(name))).fetchall() for name in DOMAIN}

        before = all_rows()
        migrate.install(conn)
        migrate.install(conn)
        assert all_rows() == before
        assert previous_snapshot == first(conn, "SELECT refreshed_at FROM analytics_snapshot_state")
        assert first(conn, "SELECT count(*) FROM warehouse_schema_migration WHERE filename='11_stage_6.sql'") == 1
