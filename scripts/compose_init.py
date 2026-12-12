"""Подготавливает только базу, созданную свежим томом этого Docker Compose."""

import os

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from scripts.migrate import execute_file, install

DATABASE = "warehouse_demo"
MARKER = "warehouse-compose-managed:v1"
SHOWCASE = "12_seed_showcase.sql"


def required(name):
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Укажите {name} в конфигурации Compose.")
    return value


def connection(role, password):
    return make_conninfo(host="db", port=5432, dbname=DATABASE, user=role, password=password, connect_timeout=5)


def provision_roles(admin, role_passwords):
    scope = admin.execute("""
        SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname=current_database()
    """).fetchone()
    if scope != (MARKER,):
        raise ValueError("Автозапуск доступен только на томе, инициализированном этим Compose.")

    tables = admin.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0]
    migration_log = admin.execute("SELECT to_regclass('public.warehouse_schema_migration')").fetchone()[0]
    if tables and not migration_log:
        raise ValueError("Найдена старая схема. Используйте инструкцию ручного обновления.")
    if tables:
        return

    execute_file(admin, "prepare_access.sql")
    with admin.transaction():
        admin.execute("ALTER SCHEMA public OWNER TO warehouse_owner")
        for role, password in role_passwords.items():
            no_password = admin.execute("SELECT rolpassword IS NULL FROM pg_authid WHERE rolname=%s",
                                        (role,)).fetchone()[0]
            if no_password:
                admin.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))


def initialize():
    mode = os.getenv("WAREHOUSE_DEMO", "true").lower()
    if mode not in ("true", "false"):
        raise ValueError("WAREHOUSE_DEMO принимает true или false.")
    demo = mode == "true"
    role_passwords = {
        "warehouse_migrator": required("WAREHOUSE_MIGRATOR_PASSWORD"),
        "warehouse_app": required("WAREHOUSE_APP_PASSWORD"),
    }
    with psycopg.connect(connection("warehouse", required("POSTGRES_PASSWORD")), autocommit=True) as admin:
        # Сериализует подготовку ролей и проверку схемы при одновременных запусках.
        admin.execute("SELECT pg_advisory_lock(21038, 7)")
        provision_roles(admin, role_passwords)
        with psycopg.connect(connection("warehouse_app", role_passwords["warehouse_app"])) as app:
            allowed = app.execute("""
                SELECT session_user='warehouse_app' AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR
                    rolcreatedb OR rolreplication) AND NOT pg_has_role(session_user,'warehouse_owner','MEMBER')
                FROM pg_roles WHERE rolname=session_user
            """).fetchone()
            if allowed != (True,):
                raise ValueError("Не подтверждена ограниченная роль приложения.")
        with psycopg.connect(connection("warehouse_migrator", role_passwords["warehouse_migrator"]),
                             autocommit=True) as migrator, migrator.transaction():
            migrator.execute("SET LOCAL search_path TO public")
            install(migrator, demo=demo)
            if not demo or migrator.execute("SELECT 1 FROM warehouse_schema_migration WHERE filename=%s",
                                            (SHOWCASE,)).fetchone():
                return
            logins = [(1, "clerk-demo", required("WAREHOUSE_CLERK_PASSWORD")),
                      (2, "manager-demo", required("WAREHOUSE_MANAGER_PASSWORD"))]
            for _, _, password in logins:
                if len(password) < 12:
                    raise ValueError("Пароль демонстрационной учётной записи должен содержать не менее 12 символов.")
                if len(password.encode("utf-8")) > 72:
                    raise ValueError("Пароль демонстрационной учётной записи должен занимать не более 72 байт.")
            execute_file(migrator, SHOWCASE)
            for login in logins:
                migrator.execute("SELECT warehouse_set_password(%s,%s,%s)", login)
            migrator.execute("SELECT fn_refresh_daily_stock_movement(false)")
            migrator.execute("INSERT INTO warehouse_schema_migration(filename) VALUES (%s)", (SHOWCASE,))


if __name__ == "__main__":
    try:
        initialize()
    except ValueError as error:
        raise SystemExit(str(error))
    except psycopg.Error as error:
        raise SystemExit(f"Подготовка PostgreSQL прервана. Проверьте конфигурацию и журнал PostgreSQL (SQLSTATE {error.sqlstate or 'нет'}).")
    print("Схема готова. Настроенные демонстрационные учётные записи сохранены.")
