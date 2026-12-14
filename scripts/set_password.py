"""Назначает логин и пароль существующему сотруднику при демонстрации."""

import argparse
import os
from getpass import getpass

import psycopg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("employee_id", type=int)
    parser.add_argument("login")
    args = parser.parse_args()
    dsn = os.getenv("MIGRATION_DATABASE_URL")
    if not dsn:
        parser.error("Укажите строку подключения мигратора в MIGRATION_DATABASE_URL")
    password = getpass("Новый пароль: ")
    if password != getpass("Повторите пароль: "):
        parser.error("Пароли не совпадают")
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT warehouse_set_password(%s, %s, %s)", (args.employee_id, args.login, password))
    print("Учётная запись настроена.")


if __name__ == "__main__":
    main()
