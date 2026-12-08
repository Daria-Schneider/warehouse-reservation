"""Запускает SQL-отчёты и обновляет аналитический снимок в warehouse_test."""

import argparse
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.analytics import REPORTS, report_statement
from scripts.dataset import open_test_connection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--query", type=int, choices=REPORTS, help="по умолчанию исполняются все восемь")
    modes.add_argument("--refresh", action="store_true", help="первичное или конкурентное обновление снимка")
    today = datetime.now(timezone.utc).date()
    parser.add_argument("--from", type=date.fromisoformat, dest="date_from", default=today - timedelta(days=30))
    parser.add_argument("--to", type=date.fromisoformat, dest="date_to", default=today + timedelta(days=1))
    parser.add_argument("--warehouse-id", type=int)
    parser.add_argument("--store-id", type=int)
    parser.add_argument("--product-id", type=int)
    parser.add_argument("--use-snapshot", action="store_true", help="источник движений для отчёта 8")
    parser.add_argument("--sample", type=int, default=3, help="число первых строк в выводе")
    args = parser.parse_args()
    dsn = os.getenv("ANALYTICS_DATABASE_URL")
    if not dsn:
        parser.error("Укажите строку подключения в ANALYTICS_DATABASE_URL")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", args.schema):
        parser.error("Укажите имя учебной схемы")
    if args.refresh and not args.schema.startswith("warehouse_analytics_"):
        parser.error("Для обновления используйте отдельную учебную схему warehouse_analytics_*")
    if args.date_from >= args.date_to or args.sample < 0:
        parser.error("Окончание периода должно быть позже начала, число строк неотрицательно")

    filters = {name: getattr(args, name) for name in (
        "date_from", "date_to", "warehouse_id", "store_id", "product_id", "use_snapshot",
    )}
    result = {"schema": args.schema}
    try:
        with open_test_connection(dsn) as conn, conn.transaction():
            if not args.refresh:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if conn.execute("SELECT to_regnamespace(%s)", (args.schema,)).fetchone()[0] is None:
                raise ValueError(f"Схема {args.schema} не найдена")
            conn.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog, pg_temp").format(sql.Identifier(args.schema)))
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            if args.refresh:
                result["refreshed_at"] = conn.execute("SELECT fn_refresh_daily_stock_movement()").fetchone()[0]
            else:
                numbers = [args.query] if args.query else list(REPORTS)
                result["reports"] = {}
                with conn.cursor(row_factory=dict_row) as cursor:
                    for number in numbers:
                        rows = cursor.execute(report_statement(number), filters).fetchall()
                        result["reports"][number] = {
                            "title": REPORTS[number].title, "row_count": len(rows), "sample": rows[:args.sample],
                        }
    except (ValueError, psycopg.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
