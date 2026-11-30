import os

import psycopg
from psycopg.rows import dict_row

DSN = os.getenv("DATABASE_URL", "postgresql://warehouse:warehouse@localhost:5432/warehouse")


def connect():
    return psycopg.connect(DSN, row_factory=dict_row)


def rows(sql, params=None):
    with connect() as c:
        return c.execute(sql, params).fetchall()


def row(sql, params=None):
    with connect() as c:
        return c.execute(sql, params).fetchone()


def run(sql, params=None):
    """Выполнить одну команду/функцию в отдельной транзакции (commit при успехе, rollback при ошибке)."""
    with connect() as c:
        r = c.execute(sql, params)
        return r.fetchone() if r.description else None
