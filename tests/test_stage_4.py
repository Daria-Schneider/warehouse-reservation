from datetime import date
from decimal import Decimal
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.analytics import REPORTS, report_statement
from conftest import TEST_DSN, seed_reference_data
from dataset import dataset_marker, open_test_connection, use_dataset
from migrate import install
from test_stage_2 import access_data, web  # pytest fixtures for real restricted roles and HTTP


START = date(2026, 1, 2)
END = date(2026, 1, 5)


def report(conn, number, **overrides):
    params = dict(date_from=START, date_to=END, warehouse_id=None, store_id=None,
                  product_id=None, use_snapshot=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(report_statement(number), params | overrides).fetchall()


def set_clock(conn, when):
    conn.execute("SELECT set_config('app.dataset_at',%s,true)", (when + "+00",))


def scalar(conn, query, *params):
    return conn.execute(query, params).fetchone()[0]


def register_pick(conn, items):
    ident = scalar(conn, "SELECT fn_create_request(1,1,%s)", Jsonb([
        {"product_id": product, "qty": qty} for product, qty in items
    ]))
    scalar(conn, "SELECT fn_validate_request(1,%s,true)", ident)
    return ident


def ship_one_line(conn, request_id, product_id):
    reserve = scalar(conn, """
        SELECT r.id_reservation FROM reservation r JOIN stock s USING (id_stock)
        WHERE r.id_request=%s AND s.id_product=%s
    """, request_id, product_id)
    shipment = scalar(conn, "SELECT fn_create_shipment_manual(1,1,%s)", Jsonb([reserve]))
    scalar(conn, "SELECT fn_shipment_collect(1,%s)", shipment)
    scalar(conn, "SELECT fn_shipment_ship(1,%s)", shipment)


@pytest.fixture
def control():
    schema = f"warehouse_data_demo_analytics_{uuid4().hex[:16]}"
    with open_test_connection(TEST_DSN) as conn:
        with conn.transaction():
            conn.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION warehouse_owner").format(sql.Identifier(schema)))
            conn.execute(sql.SQL("COMMENT ON SCHEMA {} IS {}").format(
                sql.Identifier(schema), sql.Literal(dataset_marker(schema))
            ))
        try:
            conn.execute(sql.SQL("SET search_path TO {}, pg_catalog, pg_temp").format(sql.Identifier(schema)))
            install(conn)
            seed_reference_data(conn)
            with conn.transaction():
                set_clock(conn, "2026-01-01 09:00")
                notice = scalar(conn, "SELECT fn_create_supply(1,1,1,'Тест',date '2026-01-01',%s)",
                                Jsonb([{"product_id": 1, "qty": 14}, {"product_id": 2, "qty": 7}]))
                scalar(conn, "SELECT fn_accept_supply(1,%s,%s)", notice,
                       Jsonb([{"product_id": 1, "accepted_qty": 12}, {"product_id": 2, "accepted_qty": 8}]))
                set_clock(conn, "2026-01-02 00:00")
                split = register_pick(conn, [(1, 6), (2, 5)])
                set_clock(conn, "2026-01-02 06:00")
                ship_one_line(conn, split, 1)
                set_clock(conn, "2026-01-03 00:00")
                ship_one_line(conn, split, 2)
                set_clock(conn, "2026-01-03 03:00")
                deficit = register_pick(conn, [(1, 10)])
                set_clock(conn, "2026-01-03 04:00")
                stock_id = scalar(conn, "SELECT id_stock FROM stock WHERE id_product=1")
                scalar(conn, "SELECT fn_adjust_stock(2,%s,8,'Сверка')", stock_id)
                set_clock(conn, "2026-01-03 05:00")
                cancelled = register_pick(conn, [(2, 3)])
                set_clock(conn, "2026-01-03 06:00")
                scalar(conn, "SELECT fn_register_instruction(1,%s,'cancel')", cancelled)
                scalar(conn, "INSERT INTO request(id_store,req_type,id_warehouse) VALUES (2,'pick',1) RETURNING id_request")
                set_clock(conn, "2026-01-05 00:00")
                scalar(conn, "SELECT fn_adjust_stock(2,%s,9,'За границей периода')", stock_id)
                scalar(conn, "SELECT fn_create_request(1,1,%s)", Jsonb([{"product_id": 1, "qty": 1}]))
            yield conn, schema, deficit, stock_id
        finally:
            with conn.transaction():
                use_dataset(conn, schema)
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_current_stock_deficit_and_existing_views(control):
    conn, _, deficit, _ = control
    balance = report(conn, 1, product_id=1)[0]
    assert (balance["qty"], balance["reserved"], balance["available"]) == (9, 6, 3)
    shortage = report(conn, 2, product_id=1)
    assert [(r["id_request"], r["ordered_qty"], r["reserved_qty"], r["shortage"]) for r in shortage] == [
        (deficit, 10, 6, 4)
    ]
    assert conn.execute("SELECT id_request FROM v_overdue_reservations").fetchall() == [(deficit,)]
    assert scalar(conn, "SELECT count(*) FROM v_stock_reconciliation WHERE mismatch") == 0
    assert set(name for name, options in conn.execute("""
        SELECT relname,reloptions FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relkind='v'
    """) if "security_invoker=true" in options) == {
        "stock_available", "v_reservation_state", "v_ship_tasks", "v_overdue_reservations",
        "v_stock_reconciliation", "v_daily_stock_movement",
    }


def test_fulfillment_cohort_no_double_count_and_cutoff(control):
    conn, _, _, _ = control
    result = report(conn, 7)
    a, b = result
    assert a["store"] == "A"
    assert [a[key] for key in ("requests", "ordered_qty", "shipped_qty", "complete_requests",
                               "cancelled_reservations", "avg_completion_hours")] == [3, 24, 11, 1, 1, 24]
    assert (a["complete_pct"], a["quantity_pct"], a["place"]) == (Decimal("33.33"), Decimal("45.83"), 1)
    assert b["store"] == "B" and b["requests"] == 1 and b["ordered_qty"] == 0
    assert b["quantity_pct"] is None and b["avg_completion_hours"] is None and b["complete_pct"] == 0
    cut = report(conn, 7, date_to=date(2026, 1, 3))
    assert [(r["requests"], r["ordered_qty"], r["shipped_qty"], r["complete_requests"]) for r in cut] == [(1, 11, 6, 0)]
    assert cut[0]["avg_completion_hours"] is None
    assert report(conn, 7, date_from=date(2026, 1, 9), date_to=date(2026, 1, 10)) == []


def test_stock_dynamics_opening_gaps_lag_and_boundaries(control):
    conn, _, _, _ = control
    by_day = report(conn, 8, product_id=1)
    columns = ("opening_qty", "received_qty", "shipped_qty", "adjustment_qty", "opening_reserved",
               "reserved_delta", "closing_qty", "closing_reserved", "previous_closing_qty",
               "previous_received_qty", "previous_shipped_qty")
    assert [tuple(r[key] for key in columns) for r in by_day] == [
        (12, 0, 6, 0, 0, 0, 6, 0, None, None, None),
        (6, 0, 0, 2, 0, 6, 8, 6, 6, 0, 6),
        (8, 0, 0, 0, 6, 0, 8, 6, 8, 0, 0),
    ]
    assert [r["movement_day"] for r in by_day] == [date(2026, 1, day) for day in (2, 3, 4)]
    before_first = report(conn, 8, product_id=1, date_from=date(2025, 12, 31), date_to=date(2026, 1, 1))
    assert (before_first[0]["opening_qty"], before_first[0]["closing_qty"]) == (0, 0)


def test_inbound_discrepancies_queue_and_rank(control):
    conn, _, deficit, stock_id = control
    with conn.transaction():
        set_clock(conn, "2026-01-03 10:00")
        notice = scalar(conn, "SELECT fn_create_supply(1,1,1,'Тест',date '2026-01-03',%s)",
                        Jsonb([{"product_id": 1, "qty": 5}]))
        instruction = scalar(conn, "SELECT fn_register_instruction(1,%s,'ship',1)", deficit)["instruction_id"]
    inbound = report(conn, 3, product_id=1)
    assert [(r["id_notice"], r["expected_qty"], r["positions"]) for r in inbound] == [(notice, 5, 1)]
    discrepancies = report(conn, 4, date_from=date(2026, 1, 1), date_to=START)
    assert [(r["sku"], r["net_difference"], r["shortage_qty"], r["surplus_qty"]) for r in discrepancies] == [
        ("A1", -2, 2, 0), ("A2", 1, 0, 1)
    ]
    assert [(r["id_instruction"], r["available_for_instruction"]) for r in report(conn, 5)] == [(instruction, 6)]
    with conn.transaction():
        set_clock(conn, "2026-01-03 11:00")
        reserve = scalar(conn, "SELECT id_reservation FROM reservation WHERE id_request=%s AND id_stock=%s",
                         deficit, stock_id)
        scalar(conn, "SELECT fn_create_shipment_manual(1,1,%s)", Jsonb([reserve]))
    assert report(conn, 5) == []
    assert [(r["sku"],r["place"],r["shipped_qty"]) for r in report(conn, 6)] == [("A1",1,6),("A2",2,5)]
    assert report(conn, 6, product_id=2)[0]["place"] == 2


def test_snapshot_refresh_lifecycle_and_concurrent_reader(control):
    conn, schema, _, stock_id = control
    filters = dict(product_id=1, date_to=date(2026, 1, 6))
    assert scalar(conn, "SELECT warehouse_analytics_refreshed_at()") is None
    assert report(conn, 8, **filters, use_snapshot=True) == []
    initial = scalar(conn, "SELECT fn_refresh_daily_stock_movement()")
    assert report(conn, 8, **filters, use_snapshot=True) == report(conn, 8, **filters)
    with conn.transaction():
        set_clock(conn, "2026-01-05 12:00")
        scalar(conn, "SELECT fn_adjust_stock(2,%s,11,'После снимка')", stock_id)
    assert report(conn, 8, **filters)[-1]["closing_qty"] == 11
    assert report(conn, 8, **filters, use_snapshot=True)[-1]["closing_qty"] == 9

    with open_test_connection(TEST_DSN) as other, other.transaction():
        use_dataset(other, schema)
        assert report(other, 8, **filters, use_snapshot=True)[-1]["closing_qty"] == 9
        # Читающая транзакция удерживает AccessShare до выхода из блока.
        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '2s'")
            completed = scalar(conn, "SELECT fn_refresh_daily_stock_movement()")
    assert completed > initial
    assert scalar(conn, "SELECT warehouse_analytics_refreshed_at()") == completed
    assert report(conn, 8, **filters, use_snapshot=True) == report(conn, 8, **filters)


def test_snapshot_is_filtered_by_real_staff_and_store_roles(db, access_data, restricted):
    scalar(db, "SELECT fn_refresh_daily_stock_movement()")
    for login, warehouse, store in (("employee", 1, 1), ("shop_a", 1, 1), ("shop_b", 2, 2)):
        with restricted(login) as conn:
            for private in (
                "SELECT * FROM mv_daily_stock_movement",
                "SELECT * FROM analytics_snapshot_state",
                "SELECT fn_refresh_daily_stock_movement()",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(private)
            conn.execute("SET app.store_id = '123'")
            allowed = conn.execute("""
                SELECT DISTINCT id_warehouse,id_store FROM warehouse_daily_stock_snapshot(NULL,NULL,NULL,date '2100-01-01')
            """).fetchall()
            assert allowed == [(warehouse, store)]
            assert conn.execute("""
                SELECT DISTINCT id_warehouse,id_store FROM v_daily_stock_movement
            """).fetchall() == [(warehouse, store)]
            assert scalar(conn, "SELECT count(*) FROM warehouse_daily_stock_snapshot(%s,%s,NULL,date '2100-01-01')",
                          3-warehouse, 3-store) == 0
            if login == "employee":
                assert scalar(conn, "SELECT count(*) FROM warehouse_daily_stock_snapshot(2,NULL,NULL,date '2100-01-01')") == 0
            else:
                assert scalar(conn, "SELECT count(*) FROM warehouse_daily_stock_snapshot(NULL,%s,NULL,date '2100-01-01')",
                              3-store) == 0
    with restricted("app") as conn:  # no web session
        assert scalar(conn, "SELECT warehouse_analytics_refreshed_at()") is None
        assert scalar(conn, "SELECT count(*) FROM warehouse_daily_stock_snapshot(NULL,NULL,NULL,date '2100-01-01')") == 0


def test_analytics_web_access_and_filters(db, web):
    browser = web()
    assert browser.call("/analytics")[2]["Location"] == "/login"
    assert browser.login("clerk-a")[0] == 303
    for number, item in REPORTS.items():
        query = urlencode({"report": number, "warehouse_id": "", "store_id": "", "product_id": ""})
        status, content, _ = browser.call(f"/analytics?{query}")
        assert status == 200 and item.title in content
        assert "Склад 2" not in content
    assert browser.call("/analytics?warehouse_id=2")[0] == 403
    assert browser.call("/analytics?report=42")[0] == 400
    assert browser.call("/analytics?date_from=2026-02-01&date_to=2026-02-01")[0] == 400
    assert "Записей пока нет" in browser.call("/analytics?report=7&date_from=2000-01-01&date_to=2000-01-02")[1]
    assert "Снимок ещё не обновлялся" in browser.call("/analytics?report=8&source=snapshot")[1]
    scalar(db, "SELECT fn_refresh_daily_stock_movement()")
    status, content, _ = browser.call("/analytics?report=8&source=snapshot")
    assert status == 200 and "Последнее обновление снимка" in content and "Количество на конец" in content
