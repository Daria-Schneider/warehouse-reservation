"""Применяет SQL-файлы из db/ по порядку.

  python scripts/migrate.py            # схема + логика + безопасность
  python scripts/migrate.py --demo     # + демо-данные
  python scripts/migrate.py --reset    # предварительно удалить всё в схеме public (осторожно!)
"""
import os
import sys
from pathlib import Path

import psycopg

DB_DIR = Path(__file__).resolve().parent.parent / "db"
DSN = os.getenv("DATABASE_URL", "postgresql://warehouse:warehouse@localhost:5432/warehouse")


def apply(dsn: str, demo: bool = False, reset: bool = False) -> None:
    files = sorted(DB_DIR.glob("0*.sql"))
    if not demo:
        files = [f for f in files if "seed_demo" not in f.name]
    with psycopg.connect(dsn, autocommit=True) as conn:
        if reset:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
        for f in files:
            print(f"-> {f.name}")
            with conn.transaction():
                conn.execute(f.read_text(encoding="utf-8"))
    print("Готово.")


if __name__ == "__main__":
    apply(DSN, demo="--demo" in sys.argv, reset="--reset" in sys.argv)
