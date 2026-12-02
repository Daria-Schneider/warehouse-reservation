"""Тесты ядра БД (соответствуют сценариям Т-01…Т-09 записки).
Нужна пустая тестовая БД: TEST_DATABASE_URL (схема public пересоздаётся перед каждым тестом!).
  createdb warehouse_test && pytest -q
"""
import os
import sys
import threading
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from migrate import apply  # noqa: E402

DSN = os.getenv("TEST_DATABASE_URL", "postgresql://warehouse:warehouse@localhost:5432/warehouse_test")


@pytest.fixture()
def db():
    """Чистая схема + справочники: склад 1, магазины A(1) и B(2), товар 1..3 у A, товар 4 у B,
    сотрудник 1, менеджер 2, пункт 1."""
    apply(DSN, reset=True)
    conn = psycopg.connect(DSN, autocommit=True)
    conn.execute("INSERT INTO warehouse(code,name,address) VALUES ('W1','Склад 1','адрес')")
    conn.execute("INSERT INTO store(name,inn,email,min_ship_qty,ship_deadline_h) VALUES "
                 "('A','1111111111','a@x',5,48),('B','2222222222','b@x',1,48)")
    conn.execute("INSERT INTO employee(id_warehouse,full_name,role) VALUES (1,'Сотр','employee'),(1,'Менеджер','manager')")
    conn.execute("INSERT INTO product(id_store,sku,name) VALUES (1,'A1','a1'),(1,'A2','a2'),(1,'A3','a3'),(2,'B1','b1')")
    conn.execute("INSERT INTO destination(dest_type,name,address) VALUES ('ПВЗ','ПВЗ','адрес пвз')")
    yield conn
    conn.close()


def fn(conn, sql, *params):
    return conn.execute(f"SELECT {sql}", params).fetchone()[0]


def supply(conn, product, qty):
    """Поставка + приёмка qty единиц товара магазина A на склад 1."""
    n = fn(conn, "fn_create_supply(1,1,1,'пост',current_date,%s)", Jsonb([{"product_id": product, "qty": qty}]))
    return fn(conn, "fn_accept_supply(1,%s,%s)", n, Jsonb([{"product_id": product, "accepted_qty": qty}]))


def pick(conn, product, qty, approve=True):
    r = fn(conn, "fn_create_request(1,1,%s)", Jsonb([{"product_id": product, "qty": qty}]))
    if approve:
        fn(conn, "fn_validate_request(1,%s,true)", r)
    return r


def stock(conn, product):
    return conn.execute("SELECT qty, reserved FROM stock WHERE id_product=%s", (product,)).fetchone()


def reserved_qty(conn, request):
    return conn.execute("SELECT sum(reserved_qty) FROM reservation WHERE id_request=%s", (request,)).fetchone()[0]


def test_t01_concurrent_reservation(db):
    supply(db, 1, 1)
    ids = [fn(db, "fn_create_request(1,1,%s)", Jsonb([{"product_id": 1, "qty": 1}])) for _ in range(20)]

    def work(rid):
        with psycopg.connect(DSN, autocommit=True) as c:
            c.execute("SELECT fn_validate_request(1,%s,true)", (rid,))

    ts = [threading.Thread(target=work, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert stock(db, 1) == (1, 1)
    assert sum(reserved_qty(db, i) for i in ids) == 1


def test_t02_deficit_and_fifo(db):
    supply(db, 1, 3)
    r1 = pick(db, 1, 5)
    r2 = pick(db, 1, 4)
    assert (reserved_qty(db, r1), reserved_qty(db, r2)) == (3, 0)
    supply(db, 1, 4)
    assert (reserved_qty(db, r1), reserved_qty(db, r2)) == (5, 2)
    assert stock(db, 1) == (7, 7)
    ops = {o for (o,) in db.execute("SELECT op_type FROM stock_operation")}
    assert {"ACCEPT", "RESERVE", "AUTO_RESERVE"} <= ops


def test_t03_instructions_wait_ship_cancel(db):
    supply(db, 1, 2)
    r = pick(db, 1, 4)  # резерв 2 при min_ship_qty = 5
    fn(db, "fn_register_instruction(1,%s,'wait')", r)
    assert stock(db, 1) == (2, 2)
    fn(db, "fn_register_instruction(1,%s,'ship',1)", r)  # принимается, но условие BR-7 не выполнено
    assert db.execute("SELECT count(*) FROM v_ship_tasks").fetchone()[0] == 0
    with pytest.raises(psycopg.Error, match="BR-7"):
        ins = db.execute("SELECT id_request FROM request WHERE req_type='ship'").fetchone()[0]
        fn(db, "fn_create_shipment(1,%s)", ins)
    fn(db, "fn_register_instruction(1,%s,'cancel')", r)
    assert stock(db, 1) == (2, 0)


def test_t04_shipment_flow(db):
    supply(db, 1, 10)
    r = pick(db, 1, 5)
    ins = fn(db, "fn_register_instruction(1,%s,'ship',1)", r)["instruction_id"]
    assert db.execute("SELECT count(*) FROM v_ship_tasks").fetchone()[0] == 1
    sh = fn(db, "fn_create_shipment(1,%s)", ins)
    fn(db, "fn_shipment_collect(1,%s)", sh)
    fn(db, "fn_shipment_ship(1,%s)", sh)
    assert stock(db, 1) == (5, 0)
    assert db.execute("SELECT status FROM shipment WHERE id_shipment=%s", (sh,)).fetchone()[0] == "Отгружена"
    assert db.execute("SELECT count(*) FROM stock_operation WHERE op_type='SHIP'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM report WHERE report_type='shipment'").fetchone()[0] == 1
    assert not db.execute("SELECT bool_or(mismatch) FROM v_stock_reconciliation").fetchone()[0]


def test_t05_status_graph_and_closed_documents(db):
    supply(db, 1, 10)
    r = pick(db, 1, 5)
    ins = fn(db, "fn_register_instruction(1,%s,'ship',1)", r)["instruction_id"]
    sh = fn(db, "fn_create_shipment(1,%s)", ins)
    fn(db, "fn_shipment_collect(1,%s)", sh)
    fn(db, "fn_shipment_ship(1,%s)", sh)
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("UPDATE shipment SET status='Отменена' WHERE id_shipment=%s", (sh,))
    n = db.execute("SELECT id_notice FROM supply_notice LIMIT 1").fetchone()[0]
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("UPDATE supply_item SET accepted_qty=99 WHERE id_notice=%s", (n,))
    with pytest.raises(psycopg.Error):
        db.execute("UPDATE stock_operation SET qty_delta=0")


def test_t06_store_isolation_rls(db):
    supply(db, 1, 5)
    db.execute("INSERT INTO report(id_store,report_type,content) VALUES (2,'x','{}')")
    with psycopg.connect(DSN) as c:
        c.execute("SET ROLE store_app")
        c.execute("SET app.store_id = '1'")
        assert {r[0] for r in c.execute("SELECT id_store FROM product")} == {1}
        assert {r[0] for r in c.execute("SELECT id_store FROM report")} == {1}  # отчёт магазина B не виден
        assert c.execute("SELECT count(*) FROM stock").fetchone()[0] == 1
        c.execute("SET app.store_id = '2'")
        assert c.execute("SELECT count(*) FROM stock").fetchone()[0] == 0
    with pytest.raises(psycopg.Error, match="BR-6"):
        fn(db, "fn_create_request(1,2,%s)", Jsonb([{"product_id": 1, "qty": 1}]))  # чужой товар


def test_t08_adjust(db):
    supply(db, 1, 10)
    pick(db, 1, 4)
    assert fn(db, "fn_adjust_stock(2,(SELECT id_stock FROM stock),6,'инвентаризация')") == -4
    with pytest.raises(psycopg.Error, match="BR-1"):
        fn(db, "fn_adjust_stock(2,(SELECT id_stock FROM stock),3,'ошибка')")
    with pytest.raises(psycopg.Error, match="менеджер"):
        fn(db, "fn_adjust_stock(1,(SELECT id_stock FROM stock),8,'не менеджер')")
    assert stock(db, 1) == (6, 4)
    with pytest.raises(psycopg.Error):  # CHECK: прямая запись в обход функций тоже не пройдёт
        db.execute("UPDATE stock SET qty=3 WHERE id_product=1")


def test_reject_and_expire(db):
    r = pick(db, 1, 3, approve=False)
    fn(db, "fn_validate_request(1,%s,false,'некорректно')", r)
    assert db.execute("SELECT status FROM request WHERE id_request=%s", (r,)).fetchone()[0] == "Отклонён"
    with pytest.raises(psycopg.Error):
        fn(db, "fn_validate_request(1,%s,true)", r)
    fn(db, "fn_create_supply(1,1,1,'пост',current_date - 1,%s)", Jsonb([{"product_id": 1, "qty": 5}]))
    assert fn(db, "fn_expire_supplies()") == 1


def test_manual_shipment_from_reservations_writes_off_stock(db):
    supply(db, 1, 10)
    supply(db, 2, 4)
    r = fn(db, "fn_create_request(1,1,%s)", Jsonb([{"product_id": 1, "qty": 4}, {"product_id": 2, "qty": 3}]))
    fn(db, "fn_validate_request(1,%s,true)", r)
    ids = [x for (x,) in db.execute("SELECT id_reservation FROM reservation WHERE id_request=%s", (r,))]
    sh = fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb(ids))  # 7 ед. >= min_ship_qty 5
    fn(db, "fn_shipment_collect(1,%s)", sh)
    assert stock(db, 1) == (10, 4)  # до отгрузки товар ещё на складе и в резерве
    fn(db, "fn_shipment_ship(1,%s)", sh)
    assert stock(db, 1) == (6, 0) and stock(db, 2) == (1, 0)
    assert db.execute("SELECT count(*) FROM reservation WHERE status='Отгружено'").fetchone()[0] == 2
    assert not db.execute("SELECT bool_or(mismatch) FROM v_stock_reconciliation").fetchone()[0]


def test_manual_shipment_rules_and_cancel(db):
    supply(db, 1, 10)
    small = pick(db, 1, 2)  # 2 ед. < min_ship_qty 5
    rid = db.execute("SELECT id_reservation FROM reservation WHERE id_request=%s", (small,)).fetchone()[0]
    with pytest.raises(psycopg.Error, match="BR-7"):
        fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb([rid]))
    big = pick(db, 1, 6)
    ids = [x for (x,) in db.execute("SELECT id_reservation FROM reservation")]
    sh = fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb(ids))
    with pytest.raises(psycopg.Error, match="уже включена"):
        fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb(ids))
    fn(db, "fn_shipment_cancel(1,%s)", sh)  # резерв сохраняется (BR-5)
    assert stock(db, 1) == (10, 8)
    sh2 = fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb(ids))  # можно оформить заново
    assert sh2 != sh


def test_direct_stock_edit_is_rejected(db):
    """Остаток нельзя менять в обход процедур: журнал и остаток согласуются на COMMIT."""
    supply(db, 1, 5)
    with pytest.raises(psycopg.Error, match="журнал"):
        db.execute("UPDATE stock SET qty = qty + 5 WHERE id_product = 1")
    with pytest.raises(psycopg.Error):
        db.execute("DELETE FROM stock")
    with pytest.raises(psycopg.Error):  # пустая дельта в журнале бессмысленна
        db.execute("INSERT INTO stock_operation(id_stock, op_type) VALUES (1, 'ADJUST')")
    assert stock(db, 1) == (5, 0)


def test_reservation_in_one_active_shipment_only(db):
    supply(db, 1, 10)
    r = pick(db, 1, 6)
    rid = db.execute("SELECT id_reservation FROM reservation WHERE id_request=%s", (r,)).fetchone()[0]
    fn(db, "fn_create_shipment_manual(1,1,%s)", Jsonb([rid]))
    sh = db.execute("INSERT INTO shipment(id_store,id_destination,id_employee,dest_address) "
                    "VALUES (1,1,1,'x') RETURNING id_shipment").fetchone()[0]
    with pytest.raises(psycopg.Error, match="уже включ"):  # в обход функций
        db.execute("INSERT INTO shipment_item(id_shipment,id_reservation,qty) VALUES (%s,%s,6)", (sh, rid))
