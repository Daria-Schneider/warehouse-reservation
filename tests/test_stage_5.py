from datetime import date

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

import migrate
from app.analytics import report_statement
from conftest import seed_reference_data
from performance.run import DOMAIN, compare_sql, query_for
from test_stage_4 import END, START, control, scalar, set_clock


@pytest.mark.parametrize("number", ["02", "05", "07", "08"])
def test_optimized_query_matches_stage_four(control, number):
    conn, _, deficit, _ = control
    with conn.transaction():
        set_clock(conn, "2026-01-03 10:00")
        scalar(conn, "SELECT fn_register_instruction(1,%s,'ship',1)", deficit)
    if number == "08":
        scalar(conn, "SELECT fn_refresh_daily_stock_movement()")
    original = query_for("before", number)
    changed = report_statement(int(number))
    assert changed == query_for("after", number)
    base = dict(date_from=START, date_to=END, warehouse_id=None,
                store_id=None, product_id=None, use_snapshot=False)
    assert compare_sql(conn, original, changed, base)["after_rows"] > 0
    cases = ({"warehouse_id": 1, "store_id": 1, "product_id": 1},
             {"store_id": 2}, {"product_id": 3},
             {"date_from": date(2026, 1, 5), "date_to": date(2026, 1, 7)})
    for filters in cases:
        compare_sql(conn, original, changed, base | filters)
    if number == "08":
        for filters in cases:
            compare_sql(conn, original, changed, base | filters | {"use_snapshot": True})


def test_stage_four_upgrade_preserves_data_and_scope(empty_test_dsn, restricted_dsn, monkeypatch):
    stage_five = migrate.MIGRATIONS[:migrate.MIGRATIONS.index("10_stage_5.sql") + 1]
    with psycopg.connect(empty_test_dsn, autocommit=True) as db:
        with monkeypatch.context() as previous:
            previous.setattr(migrate, "MIGRATIONS", stage_five[:-1])
            migrate.install(db)
        seed_reference_data(db)
        db.execute("INSERT INTO warehouse(code,name,address) VALUES ('W2','Склад 2','адрес')")
        db.execute("INSERT INTO employee(id_warehouse,full_name,role) VALUES (2,'Другой сотрудник','employee')")
        db.execute("""
            INSERT INTO warehouse_db_principal(login_role,id_employee,id_store) VALUES
            ('warehouse_test_employee',1,NULL), ('warehouse_test_manager',2,NULL),
            ('warehouse_test_shop_a',NULL,1), ('warehouse_test_shop_b',NULL,2)
        """)
        for emp, warehouse, store, product in ((1, 1, 1, 1), (3, 2, 2, 4)):
            notice = scalar(db, "SELECT fn_create_supply(%s,%s,%s,'Тест',current_date,%s)",
                            emp, store, warehouse, Jsonb([{"product_id": product, "qty": 2}]))
            scalar(db, "SELECT fn_accept_supply(%s,%s,%s)", emp, notice,
                   Jsonb([{"product_id": product, "accepted_qty": 2}]))
        scalar(db, "SELECT fn_refresh_daily_stock_movement()")
        snapshot_at = scalar(db, "SELECT refreshed_at FROM analytics_snapshot_state")

        def table_rows():
            return {name: db.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(
                sql.Identifier(name))).fetchall() for name in DOMAIN}

        def visible():
            result = {}
            for role in ("employee", "manager", "shop_a", "shop_b", "app"):
                with psycopg.connect(restricted_dsn(empty_test_dsn, role), autocommit=True) as restricted:
                    result[role] = restricted.execute(
                        "SELECT id_stock FROM stock_operation ORDER BY id_operation"
                    ).fetchall()
            return result

        baseline_rows, baseline_rls = table_rows(), visible()
        assert baseline_rls == {"employee": [(1,)], "manager": [(1,)],
                                "shop_a": [(1,)], "shop_b": [(2,)], "app": []}
        with monkeypatch.context() as current:
            current.setattr(migrate, "MIGRATIONS", stage_five)
            migrate.install(db)
            migrate.install(db)
        assert table_rows() == baseline_rows
        assert visible() == baseline_rls
        assert scalar(db, "SELECT refreshed_at FROM analytics_snapshot_state") == snapshot_at
        assert scalar(db, "SELECT count(*) FROM v_stock_reconciliation WHERE mismatch") == 0
        assert db.execute("""
            SELECT indpred IS NOT NULL, indisvalid FROM pg_index
            WHERE indexrelid IN ('ix_request_warehouse_type_created'::regclass,
                'ix_reservation_active_shortage_request'::regclass) ORDER BY 1
        """).fetchall() == [(False, True), (True, True)]
