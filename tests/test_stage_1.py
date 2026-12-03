from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from conftest import temporary_test_schema
from migrate import BOOTSTRAP, execute_file, install
from test_db import fn, pick, reserved_qty, stock, supply


def reserve_id(conn, request_id):
    return conn.execute(
        "SELECT id_reservation FROM reservation WHERE id_request = %s", (request_id,)
    ).fetchone()[0]


def notice(conn, positions):
    return fn(conn, "fn_create_supply(1,1,1,'поставка',current_date,%s)", Jsonb([
        {"product_id": product, "qty": qty} for product, qty in positions
    ]))


def accept(conn, notice_id, positions):
    return fn(conn, "fn_accept_supply(1,%s,%s)", notice_id, Jsonb([
        {"product_id": product, "accepted_qty": qty} for product, qty in positions
    ]))


def manual(conn, *ids):
    return fn(conn, "fn_create_shipment_manual(1,1,%s)", Jsonb(ids))


def instruction(conn, request_id):
    return fn(conn, "fn_register_instruction(1,%s,'ship',1)", request_id)["instruction_id"]


def assert_reconciled(conn):
    assert conn.execute("SELECT count(*) FROM v_stock_reconciliation WHERE mismatch").fetchone()[0] == 0
    assert conn.execute("""
        SELECT count(*) FROM stock s WHERE s.reserved <> COALESCE((
            SELECT sum(r.reserved_qty) FROM reservation r
            WHERE r.id_stock=s.id_stock AND r.status='Зарезервировано'), 0)
    """).fetchone()[0] == 0


def test_refuses_a_non_test_dsn():
    with pytest.raises(RuntimeError, match="warehouse_test"):
        with temporary_test_schema("dbname=warehouse_demo"):
            pytest.fail("Ошибочный DSN принят")


@pytest.mark.parametrize("operation", [
    "UPDATE stock SET qty = qty+1 WHERE id_stock=1",
    "INSERT INTO stock_operation(id_stock,op_type,qty_delta,reason) VALUES (1,'ADJUST',1,'проверка')",
    """WITH balance AS (
           UPDATE stock SET reserved=reserved+1 WHERE id_stock=1 RETURNING id_stock
       )
       INSERT INTO stock_operation(id_stock,op_type,reserved_delta,id_reservation)
       SELECT id_stock,'RESERVE',1,1 FROM balance""",
])
def test_commit_rejects_mismatched_stock_ledger_or_reservations(db, operation):
    supply(db, 1, 10)
    pick(db, 1, 4)
    with pytest.raises(psycopg.Error, match="не согласован"), db.transaction():
        db.execute(operation)
    assert stock(db, 1) == (10, 4)
    assert db.execute("SELECT count(*) FROM stock_operation").fetchone()[0] == 2
    assert_reconciled(db)


@pytest.mark.parametrize("operation", [
    "UPDATE stock_operation SET reason='замена' WHERE id_operation=1",
    "DELETE FROM stock_operation WHERE id_operation=1",
    "TRUNCATE stock_operation",
])
def test_operation_history_is_append_only(db, operation):
    supply(db, 1, 5)
    with pytest.raises(psycopg.Error), db.transaction():
        db.execute(operation)
    assert db.execute("SELECT count(*) FROM stock_operation").fetchone()[0] == 1
    assert_reconciled(db)


def test_receipt_records_shortage_zero_and_surplus(db):
    doc = notice(db, [(1, 5), (2, 5), (3, 5)])
    result = accept(db, doc, [(1, 2), (2, 0), (3, 7)])
    assert [row["difference_qty"] for row in result["items"]] == [-3, -5, 2]
    assert db.execute("SELECT id_product,accepted_qty FROM supply_item ORDER BY id_product").fetchall() == [
        (1, 2), (2, 0), (3, 7)
    ]
    assert db.execute("SELECT id_product,qty FROM stock ORDER BY id_product").fetchall() == [(1, 2), (3, 7)]
    assert db.execute("SELECT count(*) FROM report WHERE report_type='supply'").fetchone()[0] == 1
    assert_reconciled(db)


@pytest.mark.parametrize(("positions", "message"), [
    ([(1, 2), (2, -1)], "неотрицательное"),
    ([(1, 2), (2, 1.5)], "целое"),
    ([(1, 2), (1, 3), (2, 5)], "повторяется"),
    ([(1, 2)], "для всех позиций"),
    ([(1, 2), (2, 1), (4, 17)], "нет в поставке"),
    ([], "непустой список"),
])
def test_invalid_receipt_leaves_all_rows_unchanged(db, positions, message):
    doc = notice(db, [(1, 5), (2, 5)])
    with pytest.raises(psycopg.Error, match=message):
        accept(db, doc, positions)
    assert db.execute("SELECT status,accepted_at FROM supply_notice WHERE id_notice=%s", (doc,)).fetchone() == (
        "Пришло", None
    )
    assert db.execute("SELECT accepted_qty FROM supply_item ORDER BY id_product").fetchall() == [(None,), (None,)]
    for table in ("stock", "stock_operation", "report"):
        assert db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0] == 0


def test_receipt_rolls_back_first_item_if_second_item_fails(db):
    supply(db, 1, 1)
    supply(db, 2, 1)
    stock_id = db.execute("SELECT id_stock FROM stock WHERE id_product=2").fetchone()[0]
    fn(db, "fn_adjust_stock(2,%s,2147483647,'проверка отката')", stock_id)
    doc = notice(db, [(1, 1), (2, 1)])
    before = db.execute("SELECT count(*) FROM stock_operation").fetchone()[0]
    with pytest.raises(psycopg.errors.NumericValueOutOfRange):
        accept(db, doc, [(1, 1), (2, 1)])
    assert stock(db, 1) == (1, 0)
    assert stock(db, 2) == (2147483647, 0)
    assert db.execute("SELECT status FROM supply_notice WHERE id_notice=%s", (doc,)).fetchone()[0] == "Пришло"
    assert db.execute(
        "SELECT accepted_qty FROM supply_item WHERE id_notice=%s ORDER BY id_product", (doc,)
    ).fetchall() == [(None,), (None,)]
    assert db.execute("SELECT count(*) FROM stock_operation").fetchone()[0] == before
    assert_reconciled(db)


@pytest.mark.parametrize("route", ["manual", "instruction"])
@pytest.mark.parametrize(("qty", "age_hours", "eligible"), [
    (4, 0, False),
    (5, 0, True),
    (4, 48, True),
    (4, 49, True),
])
def test_br7_threshold_and_deadline(db, route, qty, age_hours, eligible):
    supply(db, 1, qty)
    with db.transaction():
        request_id = pick(db, 1, qty, approve=False)
        db.execute(
            "UPDATE request SET created_at=now()-make_interval(hours => %s) WHERE id_request=%s",
            (age_hours, request_id),
        )
        fn(db, "fn_validate_request(1,%s,true)", request_id)
        if route == "instruction":
            ident = instruction(db, request_id)
            task = db.execute("SELECT reserved_total FROM v_ship_tasks WHERE id_instruction=%s", (ident,)).fetchone()
            assert task == ((qty,) if eligible else None)

            def create():
                return fn(db, "fn_create_shipment(1,%s)", ident)
        else:
            def create():
                return manual(db, reserve_id(db, request_id))

        if eligible:
            sh = create()
            assert db.execute(
                "SELECT sum(qty) FROM shipment_item WHERE id_shipment=%s", (sh,)
            ).fetchone()[0] == qty
        else:
            with pytest.raises(psycopg.Error, match="BR-7"), db.transaction():
                create()
            assert db.execute("SELECT count(*) FROM shipment").fetchone()[0] == 0


def test_br7_uses_only_unassigned_amount(db):
    supply(db, 1, 5)
    supply(db, 2, 1)
    request_id = fn(db, "fn_create_request(1,1,%s)", Jsonb([
        {"product_id": 1, "qty": 5}, {"product_id": 2, "qty": 1}
    ]))
    fn(db, "fn_validate_request(1,%s,true)", request_id)
    ident = instruction(db, request_id)
    assert db.execute("SELECT reserved_total FROM v_ship_tasks").fetchone()[0] == 6
    claimed = db.execute(
        "SELECT id_reservation FROM reservation WHERE id_request=%s AND reserved_qty=5", (request_id,)
    ).fetchone()[0]
    manual(db, claimed)
    assert db.execute("SELECT count(*) FROM v_ship_tasks").fetchone()[0] == 0
    assert not fn(db, "fn_ship_condition(%s)", request_id)
    with pytest.raises(psycopg.Error, match="BR-7"):
        fn(db, "fn_create_shipment(1,%s)", ident)
    assert db.execute("SELECT count(*),sum(qty) FROM shipment_item").fetchone() == (1, 5)


def test_no_path_can_dispatch_zero(db):
    request_id = pick(db, 1, 3, approve=False)
    db.execute("UPDATE request SET created_at=now()-interval '72 hours' WHERE id_request=%s", (request_id,))
    fn(db, "fn_validate_request(1,%s,true)", request_id)
    assert not fn(db, "fn_ship_condition(%s)", request_id)
    with pytest.raises(psycopg.Error, match="0 единиц"):
        instruction(db, request_id)
    with pytest.raises(psycopg.Error, match="пуста"):
        manual(db, reserve_id(db, request_id))
    with pytest.raises(psycopg.Error, match="пустую накладную|BR-7"), db.transaction():
        db.execute("INSERT INTO shipment(id_store,id_destination,id_employee,dest_address) VALUES (1,1,1,'x')")


def test_manual_preserves_existing_mixed_deadline_rule(db):
    supply(db, 1, 2)
    late = pick(db, 1, 1, approve=False)
    db.execute("UPDATE request SET created_at=now()-interval '49 hours' WHERE id_request=%s", (late,))
    fn(db, "fn_validate_request(1,%s,true)", late)
    current = pick(db, 1, 1)
    sh = manual(db, reserve_id(db, late), reserve_id(db, current))
    assert db.execute("SELECT sum(qty) FROM shipment_item WHERE id_shipment=%s", (sh,)).fetchone()[0] == 2


def test_related_rows_are_bound_to_product_store_and_workflow(db):
    pending = notice(db, [(1, 2)])
    with pytest.raises(psycopg.Error, match="BR-6"):
        db.execute("INSERT INTO supply_item(id_notice,id_product,expected_qty) VALUES (%s,4,1)", (pending,))
    accept(db, pending, [(1, 2)])
    open_notice = notice(db, [(2, 2)])
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("UPDATE supply_item SET id_notice=%s WHERE id_notice=%s", (open_notice, pending))
    request_id = pick(db, 1, 2, approve=False)
    with pytest.raises(psycopg.Error, match="BR-6"):
        db.execute("INSERT INTO request_item VALUES (%s,4,2)", (request_id,))
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("INSERT INTO request(id_store,req_type,status) VALUES (1,'pick','Выполнен')")
    fn(db, "fn_validate_request(1,%s,true)", request_id)
    open_request = pick(db, 2, 3, approve=False)
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("UPDATE request_item SET id_request=%s WHERE id_request=%s", (open_request, request_id))
    with pytest.raises(psycopg.Error, match="BR-6"):
        db.execute("INSERT INTO request(id_store,req_type,id_parent_request) VALUES (2,'wait',%s)", (request_id,))
    with pytest.raises(psycopg.Error, match="соответствовать позиции"):
        db.execute("""
            INSERT INTO reservation(id_request,id_stock,ordered_qty)
            VALUES (%s,(SELECT id_stock FROM stock WHERE id_product=1),3)
        """, (open_request,))


def test_linked_quantities_are_required_when_documents_close(db):
    n = notice(db, [(1, 2)])
    with pytest.raises(psycopg.Error, match="не согласована с принятыми"), db.transaction():
        db.execute("UPDATE supply_item SET accepted_qty=2 WHERE id_notice=%s", (n,))
        db.execute("UPDATE supply_notice SET status='Выполнено',id_employee=1,accepted_at=now() WHERE id_notice=%s", (n,))
    assert db.execute("SELECT status FROM supply_notice WHERE id_notice=%s", (n,)).fetchone()[0] == "Пришло"
    q = pick(db, 1, 2, approve=False)
    with pytest.raises(psycopg.Error, match="один резерв на каждую позицию"), db.transaction():
        db.execute("UPDATE request SET status='Выполнен',id_employee=1 WHERE id_request=%s", (q,))
    assert db.execute("SELECT status FROM request WHERE id_request=%s", (q,)).fetchone()[0] == "В работе"


def test_shipment_item_cannot_be_moved_out_of_collected_header(db):
    supply(db, 1, 6)
    supply(db, 2, 6)
    a = reserve_id(db, pick(db, 1, 6))
    b = reserve_id(db, pick(db, 2, 6))
    sh_a, sh_b = manual(db, a), manual(db, b)
    fn(db, "fn_shipment_collect(1,%s)", sh_a)
    with pytest.raises(psycopg.Error, match="BR-4"):
        db.execute("UPDATE shipment_item SET id_shipment=%s WHERE id_shipment=%s", (sh_b, sh_a))
    with pytest.raises(psycopg.Error, match="уже включ"):
        db.execute("UPDATE shipment_item SET id_reservation=%s WHERE id_shipment=%s", (a, sh_b))
    db.execute("UPDATE shipment_item SET is_active=false WHERE id_shipment=%s", (sh_a,))
    assert db.execute("SELECT is_active FROM shipment_item WHERE id_shipment=%s", (sh_a,)).fetchone()[0]


def test_repeated_operations_do_not_post_or_report_twice(db):
    n = notice(db, [(1, 10)])
    accept(db, n, [(1, 10)])
    with pytest.raises(psycopg.Error, match="приёмка невозможна"):
        accept(db, n, [(1, 10)])
    q = pick(db, 1, 5)
    with pytest.raises(psycopg.Error, match="повторная обработка невозможна"):
        fn(db, "fn_validate_request(1,%s,true)", q)
    first = manual(db, reserve_id(db, q))
    fn(db, "fn_shipment_collect(1,%s)", first)
    fn(db, "fn_shipment_collect(1,%s)", first)
    fn(db, "fn_shipment_cancel(1,%s)", first)
    fn(db, "fn_shipment_cancel(1,%s)", first)
    assert stock(db, 1) == (10, 5)
    second = manual(db, reserve_id(db, q))
    fn(db, "fn_shipment_collect(1,%s)", second)
    fn(db, "fn_shipment_ship(1,%s)", second)
    with pytest.raises(psycopg.Error, match="только собранную"):
        fn(db, "fn_shipment_ship(1,%s)", second)
    assert stock(db, 1) == (5, 0)
    reports = dict(db.execute("SELECT report_type,count(*) FROM report GROUP BY report_type").fetchall())
    assert reports == {"supply": 1, "reservation": 1, "ready_to_ship": 2, "shipment_cancelled": 1, "shipment": 1}
    operations = dict(db.execute("SELECT op_type,count(*) FROM stock_operation GROUP BY op_type").fetchall())
    assert operations == {"ACCEPT": 1, "RESERVE": 1, "SHIP": 1}
    assert_reconciled(db)


def wait_for_block(db, blocked_pid, blocker_pid):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        pids = db.execute("SELECT pg_blocking_pids(%s)", (blocked_pid,)).fetchone()[0]
        if blocker_pid in pids:
            return
        sleep(0.01)
    pytest.fail("Второе соединение не ожидало блокировку первого")


def run_contending_writes(db, test_dsn, first, second):
    with psycopg.connect(test_dsn) as holder, psycopg.connect(test_dsn) as waiter:
        first(holder)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(second, waiter)
            try:
                wait_for_block(db, waiter.info.backend_pid, holder.info.backend_pid)
            finally:
                holder.commit()
            return future.result(timeout=8)


@pytest.mark.parametrize(("receipt_first", "expected"), [(True, 2), (False, 3)])
def test_accept_and_cancel_serialize_on_real_connections(db, test_dsn, receipt_first, expected):
    supply(db, 1, 3)
    first_request = pick(db, 1, 5)
    queued_request = pick(db, 1, 3)
    delivery = notice(db, [(1, 4)])

    def receive(conn):
        return accept(conn, delivery, [(1, 4)])

    def cancel(conn):
        return fn(conn, "fn_register_instruction(1,%s,'cancel')", first_request)

    if receipt_first:
        run_contending_writes(db, test_dsn, receive, cancel)
    else:
        run_contending_writes(db, test_dsn, cancel, receive)
    assert stock(db, 1) == (7, expected)
    assert reserved_qty(db, queued_request) == expected
    assert_reconciled(db)


@pytest.mark.parametrize("ship_first", [True, False])
def test_ship_and_cancel_serialize_on_real_connections(db, test_dsn, ship_first):
    supply(db, 1, 6)
    request_id = pick(db, 1, 6)
    sh = manual(db, reserve_id(db, request_id))
    fn(db, "fn_shipment_collect(1,%s)", sh)

    def ship(conn):
        return fn(conn, "fn_shipment_ship(1,%s)", sh)

    def cancel(conn):
        return fn(conn, "fn_register_instruction(1,%s,'cancel')", request_id)

    if ship_first:
        with pytest.raises(psycopg.Error, match="нет активных резервов"):
            run_contending_writes(db, test_dsn, ship, cancel)
        assert stock(db, 1) == (0, 0)
    else:
        with pytest.raises(psycopg.Error, match="только собранную"):
            run_contending_writes(db, test_dsn, cancel, ship)
        assert stock(db, 1) == (6, 0)
    assert_reconciled(db)


def test_concurrent_update_cannot_reassign_an_already_claimed_reserve(db, test_dsn):
    supply(db, 1, 6)
    supply(db, 2, 6)
    a = reserve_id(db, pick(db, 1, 6))
    b = reserve_id(db, pick(db, 2, 6))
    sh_b = manual(db, b)

    def claim(conn):
        return manual(conn, a)

    def reassign(conn):
        conn.execute("UPDATE shipment_item SET id_reservation=%s WHERE id_shipment=%s", (a, sh_b))

    with pytest.raises(psycopg.Error, match="уже включ"):
        run_contending_writes(db, test_dsn, claim, reassign)
    assert db.execute("SELECT count(*) FROM shipment_item WHERE id_reservation=%s AND is_active", (a,)).fetchone()[0] == 1
    assert_reconciled(db)


def test_repeatable_read_with_stale_snapshot_must_retry(db, test_dsn):
    supply(db, 1, 10)
    with psycopg.connect(test_dsn) as reader:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        assert stock(reader, 1) == (10, 0)
        fn(db, "fn_adjust_stock(2,1,11,'проверка')")  # фиксирует новую версию блокировки
        with pytest.raises(psycopg.errors.SerializationFailure):
            fn(reader, "fn_adjust_stock(2,1,12,'проверка')")
        reader.rollback()
    assert stock(db, 1) == (11, 0)
    assert_reconciled(db)


def test_fresh_demo_install_can_be_repeated_without_copying_rows(empty_test_dsn):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        install(conn, demo=True)
        install(conn, demo=True)
        assert conn.execute("SELECT count(*) FROM supply_notice").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM stock").fetchone()[0] == 5
        assert_reconciled(conn)


def test_legacy_upgrade_keeps_all_rows_and_shipment_history(empty_test_dsn):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        with conn.transaction():
            for filename in BOOTSTRAP:
                execute_file(conn, filename)
            execute_file(conn, "05_seed_demo.sql")
        active = manual(conn, reserve_id(conn, pick(conn, 1, 6)))
        done = manual(conn, reserve_id(conn, pick(conn, 1, 5)))
        fn(conn, "fn_shipment_collect(1,%s)", done)
        fn(conn, "fn_shipment_ship(1,%s)", done)
        tables = [name for (name,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema() ORDER BY 1"
        )]
        assert len(tables) == 17

        def table_rows(table):
            added = {"request": "id_warehouse", "shipment": "id_warehouse", "shipment_item": "is_active",
                     "supply_notice": "external_reference"}
            return conn.execute(sql.SQL(
                "SELECT (to_jsonb(t)-{})::text FROM {} AS t ORDER BY 1"
            ).format(sql.Literal(added.get(table, "")), sql.Identifier(table))).fetchall()

        before = {table: table_rows(table) for table in tables}
        install(conn)
        install(conn)
        assert {table: table_rows(table) for table in tables} == before
        assert conn.execute("SELECT id_shipment,id_warehouse FROM shipment ORDER BY 1").fetchall() == [(active, 1), (done, 1)]
        assert conn.execute("SELECT id_shipment,is_active FROM shipment_item ORDER BY 1").fetchall() == [(active, True), (done, False)]
        assert conn.execute("SELECT filename FROM warehouse_schema_migration ORDER BY filename").fetchall() == [
            ("06_stage_1.sql",), ("07_stage_2.sql",), ("08_stage_3.sql",), ("09_stage_4.sql",),
            ("10_stage_5.sql",), ("11_stage_6.sql",)
        ]
        assert_reconciled(conn)


def test_upgrade_rolls_back_if_legacy_journal_is_inconsistent(empty_test_dsn):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        with conn.transaction():
            for filename in BOOTSTRAP:
                execute_file(conn, filename)
            execute_file(conn, "05_seed_demo.sql")
        conn.execute("""
            INSERT INTO stock_operation(id_stock,op_type,qty_delta,reason)
            VALUES (1,'ADJUST',1,'историческое расхождение')
        """)
        previous = conn.execute("SELECT qty,qty_by_journal FROM v_stock_reconciliation WHERE id_stock=1").fetchone()
        with pytest.raises(psycopg.Error, match="не согласован с журналом"):
            install(conn)
        assert conn.execute("SELECT to_regclass('warehouse_schema_migration')").fetchone()[0] is None
        assert conn.execute("SELECT to_regclass('warehouse_write_guard')").fetchone()[0] is None
        assert conn.execute("SELECT qty,qty_by_journal FROM v_stock_reconciliation WHERE id_stock=1").fetchone() == previous
