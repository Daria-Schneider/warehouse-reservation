import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from conftest import TEST_DSN
from dataset import OPERATIONAL, describe_dataset, open_test_connection, use_dataset
from generate_data import generate
from import_supplies import HEADER, import_file
from migrate import BOOTSTRAP, execute_file, install

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def builds():
    with open_test_connection(TEST_DSN) as conn:
        created = []

        def build(profile="demo", seed=2026, **options):
            schema = f"warehouse_data_{profile}_{uuid4().hex}"
            report = generate(conn, profile=profile, schema=schema, seed=seed, **options)
            created.append(schema)
            return report

        try:
            yield conn, build
        finally:
            for schema in created:
                with conn.transaction():
                    use_dataset(conn, schema)  # проверяем имя базы, схему, метку и владельца
                    conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def snapshots(conn, schema):
    with conn.transaction():
        use_dataset(conn, schema)
        return [
            conn.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(sql.Identifier(table))).fetchall()
            for table in (*OPERATIONAL, "product", "stock", "stock_operation", "report", "audit_log")
        ]


def test_generator_is_reproducible_including_operation_dates(builds):
    conn, build = builds
    first = build(seed=741)
    repeat = build(seed=741, batch_size=3)
    changed = build(seed=742)
    assert snapshots(conn, first["schema"]) == snapshots(conn, repeat["schema"])
    assert snapshots(conn, first["schema"]) != snapshots(conn, changed["schema"])
    assert first["operation_dates"]["distinct_dates"] > 1


@pytest.mark.parametrize(("profile", "minimum"), [("standard", 1000), ("performance", 100000)])
def test_required_profiles_have_enough_operational_rows_and_valid_links(builds, profile, minimum):
    conn, build = builds
    verified = os.getenv("WAREHOUSE_VERIFIED_PERFORMANCE_SCHEMA") if profile == "performance" else None
    result = describe_dataset(conn, verified) if verified else build(profile)
    counts = result["counts"]
    assert result["operational_total"] == sum(counts[table] for table in OPERATIONAL) >= minimum
    assert set(result["integrity"].values()) == {0}
    assert counts["warehouse"] > 1 and counts["store"] > 1
    assert result["operation_dates"]["distinct_dates"] > 1


def test_demo_covers_business_variants_and_preserves_a_used_schema(builds):
    conn, build = builds
    report = build()
    statuses = report["statuses"]
    assert {"Пришло", "Выполнено", "Просрочено"} == set(statuses["supply_notice"])
    assert {"Отгружена", "Собрана", "Сформирована", "Отменена"} == set(statuses["shipment"])
    assert {"недостача", "излишек", "по плану"} <= set(statuses["accepted_supply_lines"])
    assert {"Зарезервировано / полный", "Зарезервировано / частичный", "Зарезервировано / нулевой"} <= set(
        statuses["reservation"]
    )
    assert {"ACCEPT", "RESERVE", "AUTO_RESERVE", "RELEASE", "SHIP"} <= set(statuses["stock_operation"])
    with pytest.raises(ValueError, match="уже существует"):
        generate(conn, profile="demo", schema=report["schema"], seed=2026)
    assert describe_dataset(conn, report["schema"])["counts"] == report["counts"]


def test_dataset_cli_rejects_working_database_before_connecting():
    with pytest.raises(ValueError, match="warehouse_test"):
        open_test_connection("postgresql://nobody@invalid.example/warehouse_demo")


@pytest.fixture
def import_schema(builds):
    owner, build = builds
    schema = build()["schema"]
    with owner.transaction():
        use_dataset(owner, schema)
        owner.execute("INSERT INTO warehouse_db_principal(login_role,id_employee) VALUES ('warehouse_test_employee',1)")
        owner.execute("INSERT INTO warehouse_db_principal(login_role,id_store) VALUES ('warehouse_test_shop_a',1)")
    return owner, schema


@pytest.fixture
def employee(import_schema, restricted_dsn):
    with open_test_connection(restricted_dsn(TEST_DSN, "employee")) as conn:
        yield conn


def notice_count(conn, schema):
    with conn.transaction():
        use_dataset(conn, schema)
        return conn.execute("SELECT count(*) FROM supply_notice WHERE external_reference IS NOT NULL").fetchone()[0]


def test_csv_dry_run_and_success_under_employee_role(import_schema, employee):
    owner, schema = import_schema
    path = EXAMPLES / "supply_import_valid.csv"
    dry = import_file(employee, schema, path, dry_run=True)
    assert (dry["lines"], dry["documents"], dry["loaded"], dry["errors"]) == (3, 2, False, [])
    assert notice_count(owner, schema) == 0
    assert describe_dataset(owner, schema)["counts"]["supply_item"] == 30

    loaded = import_file(employee, schema, path)
    assert (loaded["lines"], loaded["documents"], loaded["loaded"], loaded["errors"]) == (3, 2, True, [])
    with owner.transaction():
        use_dataset(owner, schema)
        assert owner.execute("""
            SELECT external_reference, count(*),sum(i.expected_qty)
            FROM supply_notice n JOIN supply_item i USING (id_notice)
            WHERE external_reference IS NOT NULL GROUP BY 1 ORDER BY 1
        """).fetchall() == [("CSV-2026-001", 2, 32), ("CSV-2026-002", 1, 15)]
        assert owner.execute("""
            SELECT DISTINCT a.changed_by FROM audit_log a JOIN supply_notice n ON n.id_notice::text=a.row_id
            WHERE a.table_name='supply_notice' AND n.external_reference IS NOT NULL
        """).fetchall() == [(1,)]
    assert set(describe_dataset(owner, schema)["integrity"].values()) == {0}
    repeat = import_file(employee, schema, path)
    assert not repeat["loaded"] and {e["line"] for e in repeat["errors"]} == {2, 3, 4}
    assert notice_count(owner, schema) == 2


def test_invalid_csv_detects_line_errors_without_partial_import(import_schema, employee, tmp_path):
    owner, schema = import_schema
    invalid = (EXAMPLES / "supply_import_invalid.csv").read_text(encoding="utf-8").splitlines()
    valid = (EXAMPLES / "supply_import_valid.csv").read_text(encoding="utf-8").splitlines()[1]
    path = tmp_path / "mixed.csv"
    path.write_text("\n".join([invalid[0], valid, *invalid[1:]]) + "\n", encoding="utf-8")
    result = import_file(employee, schema, path)
    assert not result["loaded"]
    assert {e["line"] for e in result["errors"]} == {3, 4, 5, 6, 7}
    reasons = " ".join(error["reason"] for error in result["errors"])
    assert all(label in reasons for label in ("expected_date", "expected_qty", "sku", "supplier_name",
                                               "warehouse_code", "повторяется", "различаются"))
    assert notice_count(owner, schema) == 0


@pytest.mark.parametrize(("content", "line"), [
    ("reference,wrong\nvalue,x\n", 1),
    (",".join(HEADER) + "\nshort,row\n", 2),
    (",".join(HEADER) + '\n"unclosed\n', 2),
])
def test_csv_structure_is_checked(import_schema, employee, tmp_path, content, line):
    owner, schema = import_schema
    path = tmp_path / "structure.csv"
    path.write_text(content, encoding="utf-8")
    result = import_file(employee, schema, path, dry_run=True)
    assert result["errors"][0]["line"] == line
    assert notice_count(owner, schema) == 0


def test_csv_rolls_back_first_document_on_database_error(import_schema, employee):
    owner, schema = import_schema
    with owner.transaction():
        use_dataset(owner, schema)
        owner.execute("""
            CREATE FUNCTION test_reject_one_supplier() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.supplier_name LIKE 'Вектор Электро%' THEN
                    RAISE EXCEPTION 'Поставщик приостановлен в рамках проверки';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER test_reject_one_supplier BEFORE INSERT ON supply_notice
                FOR EACH ROW EXECUTE FUNCTION test_reject_one_supplier();
        """)
        prior = owner.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    result = import_file(employee, schema, EXAMPLES / "supply_import_valid.csv")
    assert not result["loaded"]
    assert result["errors"][0]["line"] == 4
    assert "приостановлен" in result["errors"][0]["reason"]
    assert notice_count(owner, schema) == 0
    with owner.transaction():
        use_dataset(owner, schema)
        assert owner.execute("SELECT count(*) FROM audit_log").fetchone()[0] == prior


def test_store_cannot_import_and_employee_cannot_use_generator(import_schema, employee, restricted_dsn):
    owner, schema = import_schema
    with open_test_connection(restricted_dsn(TEST_DSN, "shop_a")) as store:
        rejected = import_file(store, schema, EXAMPLES / "supply_import_valid.csv")
        assert not rejected["loaded"] and rejected["errors"][0]["sqlstate"] == "42501"
    with employee.transaction():
        use_dataset(employee, schema)
        assert employee.execute("SELECT has_table_privilege('supply_notice','INSERT')").fetchone() == (False,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), employee.transaction():
            employee.execute("SELECT fn_dataset_run_batch('[]',current_date)")
        employee.execute("SET LOCAL app.dataset_at = '2024-01-01 10:00:00+00'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="Моделирование даты"), employee.transaction():
            employee.execute("SELECT warehouse_create_request(1,'[{\"product_id\":1,\"qty\":1}]')")
    assert notice_count(owner, schema) == 0


def test_upgrade_from_stage_two_preserves_existing_supply_and_repeats(empty_test_dsn):
    with psycopg.connect(empty_test_dsn, autocommit=True) as conn:
        with conn.transaction():
            for name in BOOTSTRAP:
                execute_file(conn, name)
            for name in ("06_stage_1.sql", "07_stage_2.sql", "05_seed_demo.sql"):
                execute_file(conn, name)
            conn.execute("""
                CREATE TABLE warehouse_schema_migration (
                    filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
                );
                INSERT INTO warehouse_schema_migration(filename)
                VALUES ('06_stage_1.sql'),('07_stage_2.sql'),('05_seed_demo.sql');
            """)
        statements = [
            "SELECT to_jsonb(t)::text FROM supply_item t ORDER BY 1",
            "SELECT to_jsonb(t)::text FROM stock t ORDER BY 1",
            "SELECT to_jsonb(t)::text FROM stock_operation t ORDER BY 1",
            "SELECT (to_jsonb(t)-'external_reference')::text FROM supply_notice t ORDER BY 1",
            "SELECT to_jsonb(t)::text FROM audit_log t ORDER BY 1",
        ]
        before = [conn.execute(query).fetchall() for query in statements]
        assert len(before[3]) == 3
        install(conn)
        install(conn)
        assert before == [conn.execute(query).fetchall() for query in statements]
        assert conn.execute("SELECT count(*) FROM supply_notice WHERE external_reference IS NOT NULL").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM warehouse_schema_migration").fetchone()[0] == 7
        assert conn.execute("SELECT count(*) FROM v_stock_reconciliation WHERE mismatch").fetchone()[0] == 0
