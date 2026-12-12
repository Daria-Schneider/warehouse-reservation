import os
from contextvars import ContextVar

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

DSN = os.getenv("DATABASE_URL")
if not DSN and (password := os.getenv("WAREHOUSE_APP_PASSWORD")):
    DSN = make_conninfo(host="db", port=5432, dbname="warehouse_demo", user="warehouse_app",
                        password=password, connect_timeout=5)
session_token: ContextVar[str] = ContextVar("warehouse_session", default="")


def connect():
    if not DSN:
        raise RuntimeError("Укажите строку подключения warehouse_app в DATABASE_URL")
    return psycopg.connect(DSN, row_factory=dict_row)


def set_session(conn):
    access = conn.execute("""
        SELECT session_user = 'warehouse_app' AND current_user = session_user
                 AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
                 AND NOT pg_has_role(session_user, 'warehouse_owner', 'MEMBER') AS allowed,
               set_config('app.session_token', %s, true)
        FROM pg_roles WHERE rolname = current_user
    """, (session_token.get(),)).fetchone()
    if not access["allowed"]:
        raise RuntimeError("Приложение должно подключаться ограниченной ролью warehouse_app")


def rows(sql, params=None):
    with connect() as c:
        set_session(c)
        return c.execute(sql, params).fetchall()


def row(sql, params=None):
    with connect() as c:
        set_session(c)
        return c.execute(sql, params).fetchone()


def run(sql, params=None):
    """Выполнить одну команду/функцию в отдельной транзакции (commit при успехе, rollback при ошибке)."""
    with connect() as c:
        set_session(c)
        r = c.execute(sql, params)
        return r.fetchone() if r.description else None
