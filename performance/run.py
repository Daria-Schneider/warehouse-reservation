"""Повторяет замеры PostgreSQL на новых копиях в warehouse_test."""

import argparse
import csv
import json
import os
import re
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from statistics import median
from threading import Barrier, Event
from time import perf_counter, sleep

from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from scripts.dataset import OPERATIONAL, open_test_connection, table_counts
from scripts.migrate import MIGRATIONS, install


ROOT = Path(__file__).resolve().parent
SOURCE = "warehouse_analytics_performance"
STAGE_FOUR = MIGRATIONS[:MIGRATIONS.index("09_stage_4.sql") + 1]
STAGE_FIVE = (*STAGE_FOUR, "10_stage_5.sql")
SCENARIOS = {"02": "active_shortage", "05": "shipment_queue",
             "07": "request_fulfillment", "08": "stock_dynamics"}
PARAMS = dict(date_from="2025-12-14", date_to="2026-03-01", warehouse_id=1,
              store_id=None, product_id=None, use_snapshot=False)
DOMAIN = ("warehouse", "store", "employee", "product", "destination", "stock",
          *OPERATIONAL, "report", "stock_operation", "status_transition", "audit_log")


def docker(command, **kwargs):
    return subprocess.run(["docker", "compose", "exec", "-T", "db", *command],
                          check=True, **kwargs)


def clone(schema, administrator):
    # Имя генерируется из проверенного тега, импорт всегда в warehouse_test.
    with open_test_connection(OWNER_DSN) as conn:
        if conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is not None:
            raise ValueError(f"Схема {schema} уже существует. Выберите новый --tag.")
    dump = docker(["pg_dump", "-U", administrator, "-d", "warehouse_test",
                   "--strict-names", "--schema", SOURCE], stdout=subprocess.PIPE).stdout
    pattern = rb"(?<![a-zA-Z0-9_])" + SOURCE.encode() + rb"(?![a-zA-Z0-9_])"
    restored = re.sub(pattern, schema.encode(), dump)
    if restored == dump:
        raise ValueError(f"В дампе не найдена схема {SOURCE}")
    docker(["psql", "-Xq", "-1", "-v", "ON_ERROR_STOP=1",
            "-U", administrator, "-d", "warehouse_test"], input=restored, stdout=subprocess.DEVNULL)


def dataset_connection(dsn, schema, application_name="warehouse.stage5"):
    return open_test_connection(make_conninfo(
        dsn, options=f"-c search_path={schema} -c timezone=UTC -c statement_timeout=60s",
        application_name=application_name,
    ))


def value(conn, query, params=None):
    return conn.execute(query, params).fetchone()[0]


def inventory(conn):
    return conn.execute("""
        SELECT t.relname, i.relname, pg_get_indexdef(i.oid), pg_relation_size(i.oid)
        FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
        JOIN pg_class t ON t.oid=x.indrelid
        WHERE t.relnamespace=current_schema()::regnamespace
        ORDER BY t.relname, i.relname
    """).fetchall()


def analyze(conn):
    for (name,) in conn.execute("""
        SELECT relname FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relkind IN ('r','m')
        ORDER BY relname
    """):
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(name)))


def compare_domain(conn, schema):
    counts = table_counts(conn, DOMAIN)
    if sum(counts[table] for table in OPERATIONAL) != 100_013:
        raise ValueError("Ожидался нагрузочный набор из 100 013 операционных строк")
    for tab in DOMAIN:
        left, right = sql.Identifier(SOURCE, tab), sql.Identifier(schema, tab)
        comparison = sql.SQL("""
            SELECT EXISTS ((TABLE {0} EXCEPT ALL TABLE {1}) UNION ALL (TABLE {1} EXCEPT ALL TABLE {0}))
        """).format(left, right)
        if value(conn, comparison):
            raise ValueError(f"Содержимое {tab} отличается от исходного набора")
    return counts


def accounts(conn):
    identities = {}
    for employee, warehouse in conn.execute("""
        SELECT DISTINCT ON (id_warehouse) id_employee, id_warehouse
        FROM employee WHERE is_active AND role='employee' ORDER BY id_warehouse, id_employee
    """):
        login = f"stage5-{warehouse}-{secrets.token_hex(4)}"
        password = secrets.token_urlsafe(24)
        conn.execute("SELECT warehouse_set_password(%s,%s,%s)", (employee, login, password))
        identities[warehouse] = (login, password)
    return identities


def set_staff(conn, identity, warehouse):
    token = value(conn, "SELECT warehouse_login(%s,%s)", identity)
    conn.execute("SELECT set_config('app.session_token',%s,false)", (token,))
    actual = conn.execute("""
        SELECT current_user, session_user, warehouse_current_warehouse(),
               row_security_active('stock'::regclass)
    """).fetchone()
    if actual != ("warehouse_app", "warehouse_app", warehouse, True):
        raise ValueError(f"Не подтверждён контекст ограниченной роли: {actual}")


def query_for(phase, number):
    name = f"{number}_{SCENARIOS[number]}.sql"
    location = ROOT / "sql" / phase / name
    return location.read_text(encoding="utf-8").rstrip().removesuffix(";")


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def plan_run(conn, statement, params, n, prefix):
    command = "EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) " + statement
    for _ in range(2):
        value(conn, command, params)
    plans = [value(conn, command, params)[0] for _ in range(n)]
    stats = [{
        "run": index, "planning_ms": plan["Planning Time"], "execution_ms": plan["Execution Time"],
        "rows": plan["Plan"]["Actual Rows"], "estimated_rows": plan["Plan"]["Plan Rows"],
        "shared_hit": plan["Plan"]["Shared Hit Blocks"], "shared_read": plan["Plan"]["Shared Read Blocks"],
        "temp_read": plan["Plan"]["Temp Read Blocks"], "temp_written": plan["Plan"]["Temp Written Blocks"],
    } for index, plan in enumerate(plans, 1)]
    result = {key: median(r[key] for r in stats) for key in stats[0] if key != "run"}
    representative = min(range(n), key=lambda i: abs(plans[i]["Execution Time"] - result["execution_ms"]))
    result["representative_plan"] = representative + 1
    save_json(prefix.with_suffix(".json"), [plans[representative]])
    return stats, result


def read_phase(conn, phase, out, repeats, params):
    measurements, summary = [], {}
    for number in SCENARIOS:
        sources = ("live", "snapshot") if number == "08" else ("live",)
        for source in sources:
            name = f"{number}_{source}"
            stats, summary[name] = plan_run(
                conn, query_for(phase, number), params | {"use_snapshot": source == "snapshot"},
                repeats, out / f"{phase}_{name}",
            )
            measurements.extend(dict(phase=phase, query=name, **row) for row in stats)
    return measurements, summary


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def compare_sql(conn, original, changed, params):
    comparison = f"""
        WITH old_rows AS MATERIALIZED ({original}), new_rows AS MATERIALIZED ({changed})
        SELECT (SELECT count(*) FROM old_rows), (SELECT count(*) FROM new_rows),
               (SELECT count(*) FROM ((TABLE old_rows EXCEPT ALL TABLE new_rows)
                            UNION ALL (TABLE new_rows EXCEPT ALL TABLE old_rows)) AS differences)
    """
    before, after, differences = conn.execute(comparison, params).fetchone()
    if differences:
        raise ValueError(f"Результаты отличаются на {differences} строк")
    return {"before_rows": before, "after_rows": after, "differences": differences}


def verify_reports(staff):
    equivalent = {}
    for number in SCENARIOS:
        equivalent[number] = compare_sql(staff, query_for("before", number), query_for("after", number), PARAMS)
    before = query_for("after", "08")
    snapshot = before.replace("%(use_snapshot)s", "%(compare_snapshot)s")
    equivalent["08_live_vs_snapshot"] = compare_sql(staff, before, snapshot, PARAMS | {"compare_snapshot": True})
    return equivalent


def visible_operations(conn):
    return conn.execute("""
        SELECT count(*), md5(COALESCE(string_agg(id_operation::text, ',' ORDER BY id_operation), ''))
        FROM stock_operation
    """).fetchone()


def refresh_experiment(owner, repeats):
    readings = []
    for concurrent in (False, True):
        value(owner, "SELECT fn_refresh_daily_stock_movement(%s)", (concurrent,))
    for run in range(1, repeats + 1):
        for concurrent in ((False, True) if run % 2 else (True, False)):
            started = perf_counter()
            refreshed = value(owner, "SELECT fn_refresh_daily_stock_movement(%s)", (concurrent,))
            readings.append({"run": run, "concurrent": concurrent,
                             "elapsed_ms": (perf_counter() - started) * 1000, "refreshed_at": refreshed})
    return readings


def operations_for(conn, warehouses, required):
    groups = {}
    for warehouse in warehouses:
        kinds = []
        for shortage in (False, True):
            batch = conn.execute("""
                SELECT p.id_store, p.id_product, CASE WHEN %s THEN s.qty-s.reserved+1 ELSE 1 END
                FROM stock s JOIN product p USING (id_product)
                WHERE s.id_warehouse=%s AND (s.qty>s.reserved) = (NOT %s)
                ORDER BY p.id_product LIMIT %s
            """, (shortage, warehouse, shortage, required // 2)).fetchall()
            if len(batch) != required // 2:
                raise ValueError("Недостаточно контрольных товаров для записи")
            kinds.append(batch)
        groups[warehouse] = [operation for pair in zip(*kinds, strict=True) for operation in pair]
    return groups


def reserve(conn, operation):
    store, product, quantity = operation
    request = value(conn, "SELECT warehouse_create_request(%s,%s)",
                    (store, Jsonb([{"product_id": product, "qty": quantity}])))
    value(conn, "SELECT warehouse_validate_request(%s,true,NULL)", (request,))


def run_batch(sessions, operations, *, parallel):
    if parallel:
        gate = Barrier(len(sessions))

        def reserve_warehouse(item):
            warehouse, conn = item
            gate.wait(timeout=10)
            for operation in operations[warehouse]:
                with conn.transaction():
                    reserve(conn, operation)

        with ThreadPoolExecutor(max_workers=len(sessions)) as pool:
            started = perf_counter()
            list(pool.map(reserve_warehouse, sessions.items()))
    else:
        started = perf_counter()
        for group in zip(*operations.values(), strict=True):
            for conn, operation in zip(sessions.values(), group, strict=True):
                with conn.transaction():
                    reserve(conn, operation)
    return (perf_counter() - started) * 1000


def observe_lock(sessions, operations, schema):
    (first, holder), (second, waiter), *_ = sessions.items()
    entered = Event()

    def wait_for_write():
        with waiter.transaction():
            entered.set()
            reserve(waiter, operations[second])

    with dataset_connection(APP_DSN, schema) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        with holder.transaction():
            reserve(holder, operations[first])
            started = perf_counter()
            pending = pool.submit(wait_for_write)
            if not entered.wait(5):
                raise TimeoutError("Не запущено второе подключение")
            lock = None
            while perf_counter() - started < 5:
                lock = observer.execute("""
                    SELECT wait_event_type, wait_event, pg_blocking_pids(pid)
                    FROM pg_stat_activity WHERE pid=%s AND %s=ANY(pg_blocking_pids(pid))
                """, (waiter.info.backend_pid, holder.info.backend_pid)).fetchone()
                if lock:
                    break
                sleep(0.01)
            observed_ms = (perf_counter() - started) * 1000
        pending.result(timeout=10)
    if not lock:
        raise ValueError("Блокировка между независимыми складами не наблюдалась")
    return {"holder_warehouse": first, "waiting_warehouse": second, "wait_type": lock[0],
            "wait_event": lock[1], "blocking_pids": lock[2], "observed_after_ms": observed_ms}


def write_experiment(schema, owner, identities, repeats, operations, *, parallel, lock_check=False):
    per_warehouse = 4
    warehouses = list(operations)
    with ExitStack() as stack:
        sessions = {w: stack.enter_context(dataset_connection(APP_DSN, schema, "warehouse.stage5.writer"))
                    for w in warehouses}
        for w, conn in sessions.items():
            set_staff(conn, identities[w], w)
        before_requests = value(owner, "SELECT count(*) FROM request")
        readings = []
        for run in range(repeats + 1):
            first = run * per_warehouse
            group = {w: operations[w][first:first + per_warehouse] for w in warehouses}
            elapsed = run_batch(sessions, group, parallel=parallel)
            if run:
                readings.append({"run": run, "parallel": parallel, "transactions": per_warehouse * len(sessions),
                                 "elapsed_ms": elapsed})
        lock = None
        if lock_check:
            lock = observe_lock(sessions, {w: operations[w][-1] for w in warehouses}, schema)
        requests = value(owner, "SELECT count(*) FROM request") - before_requests
        if requests != (repeats + 1) * per_warehouse * len(sessions) + (2 if lock_check else 0):
            raise ValueError("Неожиданное количество зафиксированных запросов")
        if value(owner, "SELECT count(*) FROM v_stock_reconciliation WHERE mismatch"):
            raise ValueError("Сверка остатков после записи обнаружила расхождения")
        return readings, lock


def summary_rows(before, after):
    rows = []
    for name in before:
        start, end = before[name], after[name]
        rows.append({
            "query": name, "rows": end["rows"], "before_planning_ms": start["planning_ms"],
            "after_planning_ms": end["planning_ms"], "before_execution_ms": start["execution_ms"],
            "after_execution_ms": end["execution_ms"],
            "delta_ms": round(end["execution_ms"] - start["execution_ms"], 3),
            "delta_percent": round(100 * (end["execution_ms"] / start["execution_ms"] - 1), 2),
            "before_hit": start["shared_hit"], "before_read": start["shared_read"],
            "after_hit": end["shared_hit"], "after_read": end["shared_read"],
        })
    return rows


def prepare_write_copy(schema, administrator, apply_migration):
    clone(schema, administrator)
    with dataset_connection(OWNER_DSN, schema) as owner:
        compare_domain(owner, schema)
        if apply_migration:
            install(owner, migrations=STAGE_FIVE)
        analyze(owner)
        return accounts(owner)


def main():
    global SOURCE, OWNER_DSN, APP_DSN
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="уникальный суффикс новых схем, латиница и цифры")
    parser.add_argument("--output", type=Path, required=True, help="новая папка для результатов")
    parser.add_argument("--docker-admin", default="postgres")
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--source", default=SOURCE, help="исходная нагрузочная схема этапа 4")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9]{0,20}", args.tag) or args.repeats < 5:
        parser.error("Тег начинается со строчной латинской буквы. Требуется минимум пять повторов.")
    OWNER_DSN = os.environ.get("TEST_DATABASE_URL")
    APP_DSN = os.environ.get("PERF_APP_DATABASE_URL")
    if not OWNER_DSN or not APP_DSN:
        parser.error("Укажите TEST_DATABASE_URL и PERF_APP_DATABASE_URL для warehouse_test.")
    out = args.output
    if not re.fullmatch(r"warehouse_(?:analytics_performance|data_performance(?:_[a-z0-9]+)*)", args.source):
        parser.error("Укажите отдельную нагрузочную схему этапа 4.")
    SOURCE = args.source
    with dataset_connection(OWNER_DSN, args.source) as source:
        versions = tuple(row[0] for row in source.execute("SELECT filename FROM warehouse_schema_migration ORDER BY filename"))
        if versions != STAGE_FOUR:
            parser.error("Исходная схема должна содержать ровно версии этапа 4.")
    out.mkdir(parents=True, exist_ok=False)
    schema = f"warehouse_perf_{args.tag}"
    clone(schema, args.docker_admin)
    with dataset_connection(OWNER_DSN, schema) as owner:
        counts = compare_domain(owner, schema)
        identities = accounts(owner)
        value(owner, "SELECT fn_refresh_daily_stock_movement(false)")
        analyze(owner)
        settings = dict(owner.execute("""
            SELECT name, setting || COALESCE(' ' || unit,'') FROM pg_settings WHERE name=ANY(%s) ORDER BY name
        """, (["block_size", "shared_buffers", "effective_cache_size", "work_mem", "jit",
               "random_page_cost", "effective_io_concurrency", "max_parallel_workers_per_gather",
               "track_io_timing", "server_version", "default_transaction_isolation", "TimeZone",
               "jit_above_cost", "max_parallel_workers", "seq_page_cost"],)).fetchall())
        docker_limits = docker(["sh", "-c", "getconf _NPROCESSORS_ONLN; uname -sm; "
                               "grep MemTotal /proc/meminfo; cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max"],
                               capture_output=True, text=True).stdout.splitlines()
        save_json(out / "environment.json", {"schema": schema, "counts": counts, "settings": settings,
                  "version": value(owner, "SELECT version()"), "container": docker_limits,
                  "params": PARAMS, "repeats": args.repeats})
        save_json(out / "indexes_before.json", inventory(owner))
        staff_id = PARAMS["warehouse_id"]
        with ExitStack() as stack:
            staff_sessions = {w: stack.enter_context(dataset_connection(APP_DSN, schema)) for w in identities}
            for w, conn in staff_sessions.items():
                set_staff(conn, identities[w], w)
            staff = staff_sessions[staff_id]
            anonymous = stack.enter_context(dataset_connection(APP_DSN, schema))
            rls_before = {w: visible_operations(conn) for w, conn in staff_sessions.items()}
            rls_before["without_session"] = visible_operations(anonymous)
            before, summary = read_phase(staff, "before", out, args.repeats, PARAMS)
            save_json(out / "summary_before.json", summary)
            write_csv(out / "readings.csv", before)
            if args.baseline_only:
                return
            install(owner, migrations=STAGE_FIVE)
            install(owner, migrations=STAGE_FIVE)
            if compare_domain(owner, schema) != counts:
                raise ValueError("Миграция изменила данные учебной копии")
            analyze(owner)
            save_json(out / "indexes_after.json", inventory(owner))
            after, optimized = read_phase(staff, "after", out, args.repeats, PARAMS)
            save_json(out / "summary_after.json", optimized)
            write_csv(out / "readings.csv", before + after)
            write_csv(out / "comparison.csv", summary_rows(summary, optimized))
            rls_after = {w: visible_operations(conn) for w, conn in staff_sessions.items()}
            rls_after["without_session"] = visible_operations(anonymous)
            if rls_before != rls_after or rls_after["without_session"][0]:
                raise ValueError("Миграция изменила доступность проводок")
            refreshed = refresh_experiment(owner, args.repeats)
            write_csv(out / "refresh.csv", refreshed)
            snapshot = owner.execute("""
                SELECT count(*), pg_relation_size('mv_daily_stock_movement'),
                       pg_indexes_size('mv_daily_stock_movement'), pg_total_relation_size('mv_daily_stock_movement')
                FROM mv_daily_stock_movement
            """).fetchone()
            save_json(out / "verification.json", {
                "equivalence": verify_reports(staff), "identical_domain_tables": list(counts),
                "rls_operations_before": rls_before, "rls_operations_after": rls_after,
                "snapshot_rows_heap_indexes_total_bytes": snapshot,
                "migrations": [r[0] for r in owner.execute("SELECT filename FROM warehouse_schema_migration ORDER BY filename")],
            })
        warehouses = list(identities)[:3]
        operations = operations_for(owner, warehouses, 8 * (args.repeats + 1) + 2)
        save_json(out / "write_workload.json", operations)

    # Обе копии начинают с одинаковых данных. Параллельная серия использует свежие товары.
    timings, concurrency = [], {}
    for phase in ("before", "after"):
        write_schema = f"{schema}_{phase}_write"
        identities = prepare_write_copy(write_schema, args.docker_admin, apply_migration=phase == "after")
        with dataset_connection(OWNER_DSN, write_schema) as owner:
            count = 4 * (args.repeats + 1)
            for parallel in (False, True):
                batch = {w: queue[:count] if not parallel else queue[count:] for w, queue in operations.items()}
                readings, lock = write_experiment(write_schema, owner, identities, args.repeats, batch,
                                                  parallel=parallel, lock_check=parallel)
                timings.extend(dict(phase=phase, **row) for row in readings)
                if lock:
                    concurrency[phase] = lock
    write_csv(out / "writes.csv", timings)
    save_json(out / "concurrency.json", concurrency)


if __name__ == "__main__":
    main()
