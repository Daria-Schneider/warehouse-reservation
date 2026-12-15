# Выгрузка каталога базы и исходной ER-диаграммы.
"""Экспортирует атрибуты, ограничения и ER-диаграмму из каталога PostgreSQL."""

import argparse
import json
import os
from html import escape
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


GROUPS = {
    "Справочники": ("#19445F", ("warehouse", "store", "employee", "product", "destination")),
    "Остатки и поставки": ("#225A49", ("stock", "supply_notice", "supply_item")),
    "Запросы и отгрузка": ("#694633", ("request", "request_item", "reservation", "shipment", "shipment_item")),
    "История и правила": ("#4F456C", ("report", "stock_operation", "status_transition", "audit_log")),
}
DOMAIN = {name for _, names in GROUPS.values() for name in names}


# Читает определения таблиц, ключей и других объектов из каталога PostgreSQL.
def catalog(conn, schema):
    relations = conn.execute("""
        SELECT c.relname AS name, c.relkind AS kind, c.relrowsecurity AS rls
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relkind IN ('r','v','m') ORDER BY c.relname
    """, (schema,)).fetchall()
    attributes = conn.execute("""
        SELECT c.relname AS relation, a.attname AS name, format_type(a.atttypid,a.atttypmod) AS type,
               a.attnotnull AS required, a.attidentity AS identity,
               pg_get_expr(ad.adbin,ad.adrelid,true) AS default_value
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_attrdef ad ON ad.adrelid=c.oid AND ad.adnum=a.attnum
        WHERE n.nspname=%s AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY c.relname,a.attnum
    """, (schema,)).fetchall()
    constraints = conn.execute("""
        SELECT c.relname AS relation, k.conname AS name, k.contype AS type,
               pg_get_constraintdef(k.oid,true) AS definition,
               ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS u(number,order_no)
                     JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=u.number
                     ORDER BY u.order_no) AS columns,
               parent.relname AS target,
               ARRAY(SELECT a.attname FROM unnest(k.confkey) WITH ORDINALITY AS u(number,order_no)
                     JOIN pg_attribute a ON a.attrelid=k.confrelid AND a.attnum=u.number
                     ORDER BY u.order_no) AS target_columns
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_class parent ON parent.oid=k.confrelid
        WHERE n.nspname=%s ORDER BY c.relname,k.conname
    """, (schema,)).fetchall()
    functions = conn.execute("""
        SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args,
               pg_get_function_result(p.oid) AS result, p.prosecdef AS definer
        FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid
        WHERE n.nspname=%s AND p.prokind='f' ORDER BY p.proname,args
    """, (schema,)).fetchall()
    triggers = conn.execute("""
        SELECT c.relname AS relation,t.tgname AS name, t.tgisinternal AS internal,
               pg_get_triggerdef(t.oid,true) AS definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON c.relnamespace=n.oid WHERE n.nspname=%s ORDER BY c.relname,t.tgname
    """, (schema,)).fetchall()
    policies = conn.execute("""
        SELECT tablename,policyname,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname=%s ORDER BY tablename,policyname
    """, (schema,)).fetchall()
    indexes = conn.execute("""
        SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname=%s ORDER BY tablename,indexname
    """, (schema,)).fetchall()
    return relations, attributes, constraints, functions, triggers, policies, indexes


def code(value):
    text = " ".join(line.strip() for line in str(value).splitlines())
    return "`" + text.replace("|", "\\|") + "`"


def for_relation(entries, name):
    return [entry for entry in entries if entry["relation"] == name]


def abbreviate(type_name):
    return type_name.replace("character varying", "varchar").replace("timestamp with time zone", "timestamptz")


# Записывает описание объектов базы в документацию.
def publish_catalog(out, schema, version, relations, attributes, constraints, functions, triggers, policies, indexes):
    tables = [record["name"] for record in relations if record["kind"] == "r"]
    views = [record["name"] for record in relations if record["kind"] == "v"]
    snapshots = [record["name"] for record in relations if record["kind"] == "m"]
    named_triggers = [record for record in triggers if not record["internal"]]
    lines = ["# Фактический каталог PostgreSQL", "",
             f"Схема {code(schema)} · {version}. Источник — системные каталоги и представления PostgreSQL.", "",
             f"Таблиц **{len(tables)}** ({len(DOMAIN)} предметных), обычных VIEW **{len(views)}**, "
             f"материализованных VIEW **{len(snapshots)}**, функций **{len(functions)}**, "
             f"явных триггеров **{len(named_triggers)}**, индексов **{len(indexes)}**, политик RLS **{len(policies)}**.",
             f"Внутренних триггеров PostgreSQL **{len(triggers) - len(named_triggers)}**. Функции расширения pgcrypto находятся в другой схеме.", ""]
    for section, names in (("Предметные таблицы", sorted(DOMAIN)), ("Служебные таблицы", sorted(set(tables)-DOMAIN))):
        lines += ["## " + section, ""]
        for name in names:
            lines += [f"### {name}", "", "| Атрибут | Тип | NOT NULL | Значение по умолчанию |", "|---|---|---|---|"]
            for col in for_relation(attributes, name):
                default = {"a": "IDENTITY ALWAYS", "d": "IDENTITY BY DEFAULT"}.get(col["identity"], col["default_value"])
                lines.append(f"| {code(col['name'])} | {code(abbreviate(col['type']))} | "
                             f"{'Да' if col['required'] else '—'} | {code(default) if default else '—'} |")
            lines.append("")
            for item in for_relation(constraints, name):
                lines.append(f"- {code(item['name'])} — {code(item['definition'])}.")
            lines.append("")
    lines += ["## Представления", "", f"- VIEW — {', '.join(map(code, views))}.",
              f"- MATERIALIZED VIEW — {', '.join(map(code, snapshots))}.", "",
              "## Функции", "", "| Сигнатура | Результат | Выполнение |", "|---|---|---|"]
    for item in functions:
        lines.append(f"| {code(item['proname'] + '(' + item['args'] + ')')} | {code(item['result'])} | "
                     f"{'DEFINER' if item['definer'] else 'INVOKER'} |")
    lines += ["", "## Явные триггеры", ""]
    for item in named_triggers:
        lines.append(f"- {code(item['relation'])} · {code(item['definition'])}.")
    lines += ["", "## Индексы", ""]
    for item in indexes:
        lines.append(f"- {code(item['indexdef'])}.")
    lines += ["", "## Политики RLS", "", "| Таблица и политика | Роли | Команда | USING | WITH CHECK |", "|---|---|---|---|---|"]
    for item in policies:
        lines.append(f"| {code(item['tablename'] + '.' + item['policyname'])} | {code(', '.join(item['roles']))} | "
                     f"{item['cmd']} | {code(item['qual']) if item['qual'] else '—'} | "
                     f"{code(item['with_check']) if item['with_check'] else '—'} |")
    out.write_text("\n".join(lines)+"\n", encoding="utf-8")


# Формирует описание ER-диаграммы по таблицам и ограничениям каталога.
def diagram(out, attributes, constraints):
    attr = {(col["relation"], col["name"]): col for col in attributes}
    lines = [
        "digraph warehouse {",
        '  graph [rankdir=LR, bgcolor="#F4F7FA", fontname="DejaVu Sans", fontsize=20, pad=0.25,',
        '         nodesep=0.27, ranksep=0.92, splines=polyline, labelloc=t,',
        '         label="Складской учёт и резервирование • предметная схема PostgreSQL\n'
        'PK — первичный ключ · FK — внешний ключ · UQ — уникальный столбец · ? — допускает NULL\n'
        'Остаток ≥ резерв ≥ 0 · Отгружено ≤ зарезервировано ≤ запрошено", dpi=155];',
        '  node [shape=plain, fontname="DejaVu Sans", fontsize=11];',
        '  edge [fontname="DejaVu Sans", fontsize=9, color="#637D91", arrowsize=0.65, penwidth=1.15];',
    ]
    for color, names in GROUPS.values():
        for name in names:
            keys = for_relation(constraints, name)
            lines += [f'  {name} [label=<<TABLE BORDER="1" COLOR="{color}" CELLBORDER="0" CELLSPACING="0" CELLPADDING="5" BGCOLOR="white">',
                      f'    <TR><TD COLSPAN="3" BGCOLOR="{color}"><FONT COLOR="white"><B>{name}</B></FONT></TD></TR>']
            for col in for_relation(attributes, name):
                field = col["name"]
                types = {key["type"] for key in keys if field in key["columns"]
                         and (key["type"] != "u" or len(key["columns"]) == 1)}
                tags = "/".join(label for key, label in (("p", "PK"), ("f", "FK"), ("u", "UQ")) if key in types)
                nullable = "" if col["required"] else " ?"
                lines.append(f'    <TR><TD ALIGN="LEFT" PORT="{field}_in"><FONT COLOR="{color}">{tags or " "}</FONT></TD>'
                             f'<TD ALIGN="LEFT">{escape(field)}{nullable}</TD>'
                             f'<TD ALIGN="LEFT" PORT="{field}_out"><FONT COLOR="#526573">'
                             f'{escape(abbreviate(col["type"]))}</FONT></TD></TR>')
            lines.append("  </TABLE>>];")
    for key in constraints:
        child, parent = key["relation"], key["target"]
        if key["type"] != "f" or child not in DOMAIN or parent not in DOMAIN:
            continue
        fields = key["columns"]
        optional = any(not attr[child, name]["required"] for name in fields)
        unique = any(item["type"] in ("p","u") and set(item["columns"]) <= set(fields)
                     for item in for_relation(constraints, child))
        child_end = "teeodot" if unique else "crowodot"
        parent_end = "teeodot" if optional else "teetee"
        title = f"{parent} {'0..1' if optional else '1'} ↔ {'0..1' if unique else '0..N'} {child}"
        lines.append(f"  {parent}:{key['target_columns'][0]}_out:e -> {child}:{fields[0]}_in:w "
                     f"[dir=both, arrowtail={parent_end}, arrowhead={child_end}, tooltip={json.dumps(title, ensure_ascii=False)}];")
    lines.append("}")
    out.write_text("\n".join(lines)+"\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", default="public")
    parser.add_argument("--output", type=Path, default=Path("docs"))
    args = parser.parse_args()
    dsn = os.getenv("SCHEMA_DATABASE_URL")
    if not dsn:
        parser.error("Укажите строку подключения в SCHEMA_DATABASE_URL.")
    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        version = conn.execute("SHOW server_version").fetchone()["server_version"]
        objects = catalog(conn, args.schema)
    if not DOMAIN <= {item["name"] for item in objects[0] if item["kind"] == "r"}:
        parser.error("В указанной схеме отсутствуют предметные таблицы проекта.")
    args.output.mkdir(parents=True, exist_ok=True)
    publish_catalog(args.output / "CATALOG.md", args.schema, version, *objects)
    diagram(args.output / "ER.dot", objects[1], objects[2])


if __name__ == "__main__":
    main()
