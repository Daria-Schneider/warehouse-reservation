import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from migrate import install  # noqa: E402

TEST_DSN = os.getenv("TEST_DATABASE_URL", "")
TEST_ROLES = {
    "app": "warehouse_app",
    "migrator": "warehouse_migrator",
    "employee": "warehouse_test_employee",
    "manager": "warehouse_test_manager",
    "shop_a": "warehouse_test_shop_a",
    "shop_b": "warehouse_test_shop_b",
}


def verify_test_database(conn):
    database = conn.execute("SELECT current_database()").fetchone()[0]
    if database != "warehouse_test":
        raise RuntimeError(f"Тесты разрешены только на warehouse_test, подключение ведёт в {database}")


@contextmanager
def temporary_test_schema(dsn=TEST_DSN):
    if conninfo_to_dict(dsn).get("dbname") != "warehouse_test":
        raise RuntimeError("В TEST_DATABASE_URL должна быть явно указана база warehouse_test")
    token = uuid4().hex
    schema = f"stage1_{token}"
    marker = f"warehouse pytest {token}"
    with psycopg.connect(dsn, autocommit=True) as administration:
        verify_test_database(administration)
        with administration.transaction():
            administration.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION warehouse_owner").format(sql.Identifier(schema)))
            administration.execute(sql.SQL("COMMENT ON SCHEMA {} IS {}").format(
                sql.Identifier(schema), sql.Literal(marker)
            ))
        try:
            options = f"-c search_path={schema} -c lock_timeout=5s -c statement_timeout=10s"
            yield make_conninfo(dsn, options=options)
        finally:
            verify_test_database(administration)
            row = administration.execute("""
                SELECT n.nspowner = 'warehouse_owner'::regrole AND pg_has_role(n.nspowner, 'USAGE'),
                       obj_description(n.oid, 'pg_namespace')
                FROM pg_namespace n WHERE n.nspname = %s
            """, (schema,)).fetchone()
            if row != (True, marker):
                raise RuntimeError(f"Очистка отменена: не подтверждена принадлежность схемы {schema} этому тесту")
            administration.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def empty_test_dsn():
    with temporary_test_schema() as dsn:
        yield dsn


@pytest.fixture
def test_dsn(empty_test_dsn):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        install(conn)
    return empty_test_dsn


@pytest.fixture
def restricted_dsn():
    def for_role(base_dsn, key):
        passwords = json.loads(os.getenv("WAREHOUSE_TEST_PASSWORDS", "{}"))
        role = TEST_ROLES[key]
        if not passwords.get(role):
            pytest.fail(f"Укажите тестовый пароль роли {role} в WAREHOUSE_TEST_PASSWORDS")
        return make_conninfo(base_dsn, user=role, password=passwords[role])
    return for_role


@pytest.fixture
def restricted(test_dsn, restricted_dsn):
    @contextmanager
    def connection(key):
        with psycopg.connect(restricted_dsn(test_dsn, key), autocommit=True) as conn:
            verify_test_database(conn)
            assert conn.execute("SELECT session_user, current_user").fetchone() == (TEST_ROLES[key],) * 2
            yield conn
    return connection


def seed_reference_data(conn):
    conn.execute("INSERT INTO warehouse(code,name,address) VALUES ('W1','Склад 1','адрес')")
    conn.execute("INSERT INTO store(name,inn,email,min_ship_qty,ship_deadline_h) VALUES "
                 "('A','1111111111','a@x',5,48),('B','2222222222','b@x',1,48)")
    conn.execute("INSERT INTO employee(id_warehouse,full_name,role) VALUES "
                 "(1,'Сотр','employee'),(1,'Менеджер','manager')")
    conn.execute("INSERT INTO product(id_store,sku,name) VALUES (1,'A1','a1'),(1,'A2','a2'),(1,'A3','a3'),(2,'B1','b1')")
    conn.execute("INSERT INTO destination(dest_type,name,address) VALUES ('ПВЗ','ПВЗ','адрес пвз')")


@pytest.fixture
def db(test_dsn):
    """Чистая схема, один склад, два магазина и четыре товара."""
    with psycopg.connect(test_dsn, autocommit=True) as conn:
        seed_reference_data(conn)
        yield conn
