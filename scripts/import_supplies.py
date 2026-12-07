"""Пакетная загрузка уведомлений о поставке под ограниченной ролью склада."""

import argparse
import csv
import json
import os
import re
from pathlib import Path

import psycopg

from dataset import open_test_connection, use_dataset

HEADER = ("reference", "store_inn", "warehouse_code", "supplier_name", "expected_date", "sku", "expected_qty")


def read_file(path):
    rows, errors = [], []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        line = 1
        try:
            if tuple(next(reader, ())) != HEADER:
                return rows, [{"line": 1, "reason": "Ожидается заголовок: " + ",".join(HEADER)}]
            while True:
                line = reader.line_num + 1
                fields = next(reader, None)
                if fields is None:
                    break
                if len(fields) != len(HEADER):
                    errors.append({"line": line, "reason": f"Ожидается {len(HEADER)} полей, получено {len(fields)}"})
                else:
                    rows.append((line, *fields))
        except csv.Error as error:
            errors.append({"line": line, "reason": f"Некорректный CSV: {error}"})
    if not rows and not errors:
        errors.append({"line": 2, "reason": "В файле нет позиций поставок"})
    return rows, errors


def import_file(conn, schema, path, *, dry_run=False):
    failed = {"file": path.name, "dry_run": dry_run, "documents": 0, "loaded": False}
    row_count = 0
    try:
        with conn.transaction():
            use_dataset(conn, schema)
            rows, malformed = read_file(path)
            row_count = len(rows)
            if malformed:
                return {**failed, "lines": row_count + len(malformed), "errors": malformed}
            conn.execute("""
                CREATE TEMP TABLE supply_csv_stage (
                    line_no int PRIMARY KEY, reference text, store_inn text, warehouse_code text,
                    supplier_name text, expected_date text, sku text, expected_qty text
                ) ON COMMIT DROP
            """)
            with conn.cursor().copy("COPY pg_temp.supply_csv_stage FROM STDIN") as copy:
                for values in rows:
                    copy.write_row(values)
            result = conn.execute("""
                SELECT warehouse_import_supplies(jsonb_agg(to_jsonb(s) ORDER BY s.line_no),%s)
                FROM pg_temp.supply_csv_stage s
            """, (dry_run,)).fetchone()[0]
            return {**result, "file": path.name, "dry_run": dry_run}
    except psycopg.Error as error:
        reason = error.diag.message_primary or str(error)
        match = re.match(r"Строка (\d+), ", reason)
        return {**failed, "lines": row_count, "errors": [{
            "line": int(match.group(1)) if match else None, "reason": reason, "sqlstate": error.sqlstate,
        }]}
    except (OSError, UnicodeError) as error:
        return {**failed, "lines": row_count, "errors": [{"line": None, "reason": f"Не удалось прочитать CSV: {error}"}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="проверить файл без загрузки уведомлений")
    args = parser.parse_args()
    dsn = os.getenv("IMPORT_DATABASE_URL")
    if not dsn:
        parser.error("Укажите строку подключения ограниченного сотрудника в IMPORT_DATABASE_URL")
    try:
        with open_test_connection(dsn) as conn:
            result = import_file(conn, args.schema, args.file, dry_run=args.dry_run)
    except (ValueError, psycopg.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
