"""Устанавливает или обновляет схему склада в одной транзакции."""

import argparse
import os
from pathlib import Path

import psycopg
from psycopg import sql

DB_DIR = Path(__file__).resolve().parent.parent / "db"
DSN = os.getenv("MIGRATION_DATABASE_URL")
BOOTSTRAP = ("01_schema.sql", "02_triggers.sql", "03_functions.sql", "04_security.sql")
MIGRATIONS = ("06_stage_1.sql", "07_stage_2.sql", "08_stage_3.sql", "09_stage_4.sql", "10_stage_5.sql", "11_stage_6.sql")
LOCK_SEED = 21037


def execute_file(conn, filename):
    conn.execute((DB_DIR / filename).read_text(encoding="utf-8"))


def install(conn, *, demo=False, migrations=None):
    with conn.transaction():
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
        if schema is None:
            raise RuntimeError("В search_path нет схемы для установки")
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, %s))", (schema, LOCK_SEED))

        relations = {
            name for (name,) in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)
            )
        }
        fresh = "warehouse" not in relations
        if fresh:
            if relations:
                raise RuntimeError(f"Схема {schema} содержит таблицы, но не распознана как схема склада")
            for filename in BOOTSTRAP:
                execute_file(conn, filename)
        elif "warehouse_schema_migration" not in relations:
            legacy_tables = {
                "warehouse", "store", "employee", "product", "destination", "stock",
                "supply_notice", "supply_item", "request", "request_item", "reservation",
                "shipment", "shipment_item", "report", "stock_operation", "status_transition", "audit_log",
            }
            if not legacy_tables <= relations or not conn.execute(
                "SELECT to_regprocedure('fn_create_shipment_manual(integer,integer,jsonb)') IS NOT NULL"
            ).fetchone()[0]:
                raise RuntimeError(f"Схема {schema} не соответствует предыдущей версии проекта")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS warehouse_schema_migration (
                filename text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        applied = {name for (name,) in conn.execute("SELECT filename FROM warehouse_schema_migration")}
        if demo and not fresh and "05_seed_demo.sql" not in applied:
            raise RuntimeError("Демозагрузка разрешена только при установке в пустую схему. Для обновления уберите --demo")

        for filename in MIGRATIONS if migrations is None else migrations:
            if filename not in applied:
                execute_file(conn, filename)
                conn.execute("INSERT INTO warehouse_schema_migration(filename) VALUES (%s)", (filename,))
        if demo and fresh:
            execute_file(conn, "05_seed_demo.sql")
            conn.execute("INSERT INTO warehouse_schema_migration(filename) VALUES ('05_seed_demo.sql')")


def apply(dsn: str, demo: bool = False) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        install(conn, demo=demo)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="загрузить демоданные при начальной установке")
    args = parser.parse_args()
    if not DSN:
        parser.error("Укажите строку подключения мигратора в MIGRATION_DATABASE_URL")
    apply(DSN, demo=args.demo)
    print("Схема актуальна.")
