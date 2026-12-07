"""Подключение к изолированным наборам данных и сверка их содержимого."""

import re
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

PROFILES = {"demo": 140, "standard": 1000, "performance": 100000}
OPERATIONAL = (
    "supply_notice", "supply_item", "request", "request_item",
    "reservation", "shipment", "shipment_item",
)


def check_schema_name(schema, profile=None):
    match = re.fullmatch(r"warehouse_data_(demo|standard|performance)(_[a-z0-9]+)*", schema)
    if not match or len(schema) > 63 or (profile and match.group(1) != profile):
        raise ValueError("Укажите схему warehouse_data_<режим> с необязательным суффиксом из строчных букв и цифр")


def open_test_connection(dsn):
    if conninfo_to_dict(dsn).get("dbname") != "warehouse_test":
        raise ValueError("В DSN должна быть явно указана база warehouse_test")
    conn = psycopg.connect(dsn, autocommit=True)
    try:
        verify_database(conn)
    except Exception:
        conn.close()
        raise
    return conn


def verify_database(conn):
    if conn.execute("SELECT current_database()").fetchone()[0] != "warehouse_test":
        raise ValueError("Операция разрешена только в базе warehouse_test")


def dataset_marker(schema):
    return f"warehouse stage3 dataset:{schema}"


def use_dataset(conn, schema):
    verify_database(conn)
    check_schema_name(schema)
    row = conn.execute("""
        SELECT obj_description(oid, 'pg_namespace') FROM pg_namespace
        WHERE nspname=%s AND nspowner='warehouse_owner'::regrole
    """, (schema,)).fetchone()
    if row != (dataset_marker(schema),):
        raise ValueError(f"Схема {schema} не является помеченным учебным набором")
    conn.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog, pg_temp").format(sql.Identifier(schema)))


def table_counts(conn, tables):
    query = sql.SQL(" UNION ALL ").join(
        sql.SQL("SELECT {} AS name, count(*) FROM {}").format(sql.Literal(name), sql.Identifier(name))
        for name in tables
    )
    return dict(conn.execute(query).fetchall())


def describe_dataset(conn, schema):
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        use_dataset(conn, schema)
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        return collect_dataset_report(conn, schema)


def collect_dataset_report(conn, schema):
    names = [name for (name,) in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname=%s ORDER BY tablename", (schema,)
    )]
    counts = table_counts(conn, names)
    size = conn.execute("""
        SELECT COALESCE(sum(pg_total_relation_size(c.oid)),0)::bigint FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind IN ('r','S')
    """, (schema,)).fetchone()[0]
    script = Path(__file__).resolve().parent.parent / "db" / "check_dataset.sql"
    checks = dict(conn.execute(script.read_text(encoding="utf-8")).fetchall())
    statuses = {}
    queries = {
        "supply_notice": "SELECT status, count(*) FROM supply_notice GROUP BY 1 ORDER BY 1",
        "request": "SELECT req_type||' / '||status, count(*) FROM request GROUP BY 1 ORDER BY 1",
        "reservation": """SELECT status || ' / ' ||
            CASE WHEN reserved_qty=0 THEN 'нулевой' WHEN reserved_qty<ordered_qty THEN 'частичный' ELSE 'полный' END,
            count(*) FROM reservation GROUP BY 1 ORDER BY 1""",
        "shipment": "SELECT status, count(*) FROM shipment GROUP BY 1 ORDER BY 1",
        "stock_operation": "SELECT op_type, count(*) FROM stock_operation GROUP BY 1 ORDER BY 1",
        "accepted_supply_lines": """SELECT CASE WHEN accepted_qty=expected_qty THEN 'по плану'
            WHEN accepted_qty=0 THEN 'не принято' WHEN accepted_qty<expected_qty THEN 'недостача'
            ELSE 'излишек' END, count(*) FROM supply_item WHERE accepted_qty IS NOT NULL GROUP BY 1 ORDER BY 1""",
    }
    for name, query in queries.items():
        statuses[name] = dict(conn.execute(query).fetchall())
    dates = conn.execute("""
        SELECT min(created_at)::date, max(created_at)::date, count(DISTINCT created_at::date)
        FROM stock_operation
    """).fetchone()
    return {
        "schema": schema, "counts": counts, "operational_total": sum(counts[t] for t in OPERATIONAL),
        "size_bytes": size, "integrity": checks, "statuses": statuses,
        "operation_dates": {"first": dates[0], "last": dates[1], "distinct_dates": dates[2]},
    }
