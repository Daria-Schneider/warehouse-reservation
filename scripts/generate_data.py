"""Генерация воспроизводимых учебных данных в отдельной схеме warehouse_test."""

import argparse
import json
import os
from datetime import date, datetime, time, timedelta, timezone
from random import Random
from time import perf_counter

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from dataset import (
    OPERATIONAL, PROFILES, check_schema_name, dataset_marker, describe_dataset,
    collect_dataset_report, open_test_connection, table_counts, use_dataset, verify_database,
)
from migrate import MIGRATIONS, install

AS_OF = date(2026, 12, 14)
WAREHOUSES = (
    ("MSK-01", "Распределительный склад Москва", "Москва, Складочная ул., 11",
     "Орлов Максим", "Соколова Дарья"),
    ("SPB-01", "Северо-Западный склад", "Санкт-Петербург, Софийская ул., 95",
     "Павлов Илья", "Белова Мария"),
    ("KZN-01", "Поволжский склад", "Казань, ул. Тэцевская, 13",
     "Сафин Артём", "Иванова Полина"),
)
CATALOGS = (
    ("TL", "Техно-Лето", "7701234567", 8, 48, ("Техноснаб", "Вектор Электро"),
     ("Кабель USB-C", "Мышь беспроводная", "Зарядный адаптер 65 Вт", "Наушники Bluetooth",
      "Коврик для мыши", "Настольный USB-концентратор"), ("белый", "чёрный", "серый", "синий")),
    ("BD", "Книжный двор", "7807654321", 5, 24, ("Северная книга", "Склад Канцтоваров"),
     ("Блокнот А5", "Тетрадь 48 листов", "Роман «Дом на набережной»", "Атлас автомобильных дорог",
      "Ежедневник", "Набор цветных закладок"), ("базовый", "подарочный", "компактный", "премиум")),
    ("DM", "Уютный дом", "1655234567", 6, 72, ("Полка Снаб", "Домашняя линия"),
     ("Контейнер для хранения", "Полотенце хлопковое", "Термокружка", "Настольная лампа",
      "Корзина для белья", "Набор кухонных лопаток"), ("бежевый", "зелёный", "белый", "графит")),
    ("TR", "Тропа и спорт", "7726234567", 7, 48, ("Актив Опт", "Походный инвентарь"),
     ("Термос походный", "Коврик для йоги", "Туристический фонарь", "Гантель 2 кг",
      "Фляга велосипедная", "Карабин туристический"), ("синий", "оливковый", "красный", "чёрный")),
)


def set_clock(conn, event_at):
    conn.execute("SELECT set_config('app.dataset_at', %s, true)", (event_at.isoformat(),))


def add_references(conn):
    warehouses = []
    for code, name, address, clerk, manager in WAREHOUSES:
        warehouse = conn.execute(
            "INSERT INTO warehouse(code,name,address) VALUES (%s,%s,%s) RETURNING id_warehouse",
            (code, name, address),
        ).fetchone()[0]
        employees = conn.execute("""
            INSERT INTO employee(id_warehouse,full_name,role) VALUES (%s,%s,'employee'),(%s,%s,'manager')
            RETURNING id_employee,role
        """, (warehouse, clerk, warehouse, manager)).fetchall()
        employee_ids = {role: ident for ident, role in employees}
        warehouses.append((warehouse, employee_ids["employee"], employee_ids["manager"]))
    stores = [
        conn.execute("""
            INSERT INTO store(name,inn,email,min_ship_qty,ship_deadline_h) VALUES (%s,%s,%s,%s,%s)
            RETURNING id_store
        """, (name, inn, f"orders@{prefix.lower()}.example", minimum, hours)).fetchone()[0]
        for prefix, name, inn, minimum, hours, *_ in CATALOGS
    ]
    destinations = [ident for ident, in conn.execute("""
        INSERT INTO destination(dest_type,name,address) VALUES
            ('ПВЗ','ПВЗ Сокол','Москва, Ленинградский пр., 74'),
            ('ПВЗ','ПВЗ Невский','Санкт-Петербург, Невский пр., 52'),
            ('Склад','Казанский пункт консолидации','Казань, ул. Тихая, 5'),
            ('ПВЗ','ПВЗ Волжский','Нижний Новгород, ул. Сормовская, 10')
        RETURNING id_destination
    """)]
    return warehouses, stores, destinations


def make_cycle(rng, index, references, as_of):
    warehouses, stores, destinations = references
    catalog_index = index % len(CATALOGS)
    prefix, _, _, _, _, suppliers, products, variants = CATALOGS[catalog_index]
    warehouse, clerk, manager = warehouses[index % len(warehouses)]
    wave, _ = divmod(index, len(CATALOGS))
    outcome = (index + index // 8) % 8
    qty = rng.randint(10, 26)
    secondary = rng.randint(12, 34)
    gap = rng.randint(2, 8)
    second_order = rng.randint(3, 12)
    event_at = datetime.combine(as_of - timedelta(days=rng.randint(3, 365)), time(4), timezone.utc)
    event_at += timedelta(minutes=rng.randint(0, 180))
    family_a, family_b = rng.sample(products, 2)
    return {
        "event_at": event_at.isoformat(), "warehouse_id": warehouse, "store_id": stores[catalog_index],
        "employee_id": clerk, "manager_id": manager, "destination_id": rng.choice(destinations),
        "sku_primary": f"{prefix}-{2*index+1:06d}", "sku_secondary": f"{prefix}-{2*index+2:06d}",
        "name_primary": f"{family_a} — {rng.choice(variants)}, серия {1 + index % 17}",
        "name_secondary": f"{family_b} — {rng.choice(variants)}, серия {1 + index % 11}",
        "supplier": rng.choice(suppliers), "primary_qty": qty, "secondary_qty": secondary,
        "expected_qty": qty + (0, 3, -2, 1)[(index + wave) % 4],
        "secondary_order": rng.randint(3, secondary // 2),
        "first_gap": gap, "second_order": second_order,
        "refill_qty": 0 if outcome in (5, 7) else gap + rng.randint(1, second_order),
        "outcome": outcome, "pending": (index + wave) % 2 == 0, "multi_line": index % 3 == 0,
        "adjust_qty": rng.choice((-1, 1, 2)) if index % 5 == 0 else 0,
    }


def generate(conn, *, profile, schema, seed, min_records=None, as_of=AS_OF, batch_size=48, stage_four=False):
    verify_database(conn)
    check_schema_name(schema, profile)
    minimum = PROFILES[profile]
    target = minimum if min_records is None else min_records
    if target < minimum or batch_size < 1:
        raise ValueError(f"Для {profile} необходимо не менее {minimum} записей и положительный размер пакета")
    rng = Random(seed)
    started = perf_counter()
    with conn.transaction():
        if conn.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)).fetchone():
            raise ValueError(f"Схема {schema} уже существует. Укажите новое имя")
        conn.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION warehouse_owner").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("COMMENT ON SCHEMA {} IS {}").format(
            sql.Identifier(schema), sql.Literal(dataset_marker(schema))
        ))
        use_dataset(conn, schema)
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        history = MIGRATIONS[:MIGRATIONS.index("09_stage_4.sql") + 1] if stage_four else None
        install(conn, migrations=history)
        set_clock(conn, datetime.combine(as_of - timedelta(days=366), time(0), timezone.utc))
        references = add_references(conn)
        track_inserts = conn.execute("SHOW track_counts").fetchone()[0] == "on"
        total, cycles = 0, 0
        while total < target or cycles < 8:
            batch = min(batch_size, max(8-cycles, (target-total+20)//21, 1))
            plan = [make_cycle(rng, i, references, as_of) for i in range(cycles, cycles + batch)]
            conn.execute("SELECT fn_dataset_run_batch(%s,%s)", (Jsonb(plan), as_of))
            # Проверки проводятся после полного цикла. Транзакция всё ещё одна.
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
            conn.execute("SET CONSTRAINTS ALL DEFERRED")
            cycles += batch
            if track_inserts:
                # В этой транзакции операционные таблицы начаты с нуля, удалений нет.
                total = conn.execute("""
                    SELECT COALESCE(sum(n_tup_ins),0)::bigint FROM pg_stat_xact_user_tables
                    WHERE schemaname=%s AND relname=ANY(%s)
                """, (schema, list(OPERATIONAL))).fetchone()[0]
            else:
                total = sum(table_counts(conn, OPERATIONAL).values())
        set_clock(conn, datetime.combine(as_of, time(23), timezone.utc))
        conn.execute("SELECT set_config('app.employee_id','',true)")
        conn.execute("SELECT fn_expire_supplies()")
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        result = collect_dataset_report(conn, schema)
        if result["operational_total"] < target:
            raise RuntimeError(f"Набор {schema} не достиг требуемого объёма {target}")
        if any(result["integrity"].values()):
            raise RuntimeError(f"Набор {schema} не прошёл контроль: {result['integrity']}")
    elapsed = perf_counter() - started
    result.update(profile=profile, seed=seed, as_of=as_of, cycles=cycles, generation_seconds=round(elapsed, 3))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--as-of", type=date.fromisoformat, default=AS_OF)
    parser.add_argument("--min-records", type=int)
    parser.add_argument("--batch-size", type=int, default=48)
    parser.add_argument("--check", action="store_true", help="только отчёт о количестве, размере и целостности")
    parser.add_argument("--stage-4", action="store_true",
                        help="новая схема до оптимизации, для повторения эксперимента этапа 5")
    args = parser.parse_args()
    dsn = os.getenv("DATASET_DATABASE_URL")
    if not dsn:
        parser.error("Укажите строку подключения в DATASET_DATABASE_URL")
    if not args.check and not args.profile:
        parser.error("Для генерации укажите --profile")
    try:
        with open_test_connection(dsn) as conn:
            if args.check:
                report = describe_dataset(conn, args.schema)
            else:
                report = generate(conn, profile=args.profile, schema=args.schema, seed=args.seed,
                                  min_records=args.min_records, as_of=args.as_of, batch_size=args.batch_size,
                                  stage_four=args.stage_4)
    except (ValueError, RuntimeError, psycopg.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, ensure_ascii=False, default=str, indent=2))
    return int(any(report["integrity"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
