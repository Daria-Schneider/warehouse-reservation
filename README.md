# Сервис управления складским учётом и резервированием товара

Учебная система складского учёта. Поддерживает приёмку поставок, частичное резервирование, дорезервирование, оформление и подтверждение отгрузок, инвентаризацию, аудит и восемь аналитических отчётов. Бизнес-правила и целостность данных обеспечивают функции, триггеры и ограничения PostgreSQL 16. Веб-интерфейс использует Python 3.14, FastAPI, Jinja и psycopg.

[Модель данных](docs/DATA_MODEL.md), [каталог PostgreSQL](docs/CATALOG.md), [обновление и восстановление](docs/UPGRADE.md).

## Требования к компьютеру

Docker Desktop с Linux-контейнерами, Docker Compose v2 с поддержкой `--wait`, PowerShell. Для локальных утилит и тестов нужен Python 3.14. Стандартные порты хоста: PostgreSQL 5433, веб-интерфейс 8000.

## Первый запуск через Docker Compose

В корне репозитория выполните команды. Скрипт создаёт `.env` со случайными паролями и сохраняет существующую конфигурацию при повторном вызове. Храните `.env` локально для работы с тем же томом. Шаблон параметров находится в [.env.example](.env.example).

```powershell
.\scripts\New-LocalSettings.ps1
docker compose up --build -d --wait
docker compose ps -a
Invoke-RestMethod http://127.0.0.1:8000/health
```

Сервисы `db` и `web` должны иметь статус `healthy`, `migrate` завершиться с кодом 0. `/health` возвращает `ready = true`. Внутри сети приложение подключается к `db:5432` под ролью `warehouse_app`. Сервис `migrate` применяет версии SQL, данные сохраняются в томе `pgdata`.

Откройте [http://127.0.0.1:8000](http://127.0.0.1:8000). При первой демозагрузке создаются документы, учётные записи и аналитический снимок.

| Логин | Поле с паролем в локальном `.env` | Для чего использовать |
|---|---|---|
| `clerk-demo` | `WAREHOUSE_CLERK_PASSWORD` | Приёмка, запросы, резервы, накладные, аналитика |
| `manager-demo` | `WAREHOUSE_MANAGER_PASSWORD` | Те же операции, справочники и инвентаризация |

Для установки пустой схемы на новый том добавьте `-WithoutDemo` при создании конфигурации. Повторный запуск сохраняет назначенные веб-пароли.

### Изолированный запуск на других портах

Для параллельной установки выберите отдельный Compose-проект и свободные порты.

```powershell
.\scripts\New-LocalSettings.ps1 -EnvFile .env.check -DbHostPort 55433 -WebHostPort 18007
docker compose --env-file .env.check -p warehouse_check up --build -d --wait
Invoke-RestMethod http://127.0.0.1:18007/health
```

Откройте [http://127.0.0.1:18007](http://127.0.0.1:18007). Для всех команд Compose этой копии используйте `--env-file .env.check -p warehouse_check`. В локальных строках подключения указывайте порт 55433.

## Остановка и повторный запуск

```powershell
docker compose stop
docker compose up -d --wait
```

После изменения кода или миграций выполните `docker compose up --build -d --wait`. Отдельный запуск мигратора после готовности БД: `docker compose run --rm --no-deps migrate`. Мигратор хранит имена применённых файлов в `warehouse_schema_migration`. Для старой базы используйте [инструкцию обновления](docs/UPGRADE.md).

## Подключение из PowerShell

Создайте окружение для утилит и тестов. Функция запрашивает пароль нужной роли интерактивно.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

function Get-WarehouseDsn($role, $database, $port = 5433) {
    $credential = Get-Credential -UserName $role -Message "PostgreSQL / $database"
    $encoded = [Uri]::EscapeDataString($credential.GetNetworkCredential().Password)
    "postgresql://${role}:${encoded}@127.0.0.1:${port}/$database"
}
```

Ручной запуск миграций и назначение веб-пароля сотруднику с ID 2 в демонстрационной базе.

```powershell
$env:MIGRATION_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_demo'
.\.venv\Scripts\python.exe -B scripts/migrate.py
.\.venv\Scripts\python.exe -B scripts/set_password.py 2 manager-demo
```

Для запуска веб-интерфейса вне Compose используйте `warehouse_app`.

```powershell
$env:DATABASE_URL = Get-WarehouseDsn 'warehouse_app' 'warehouse_demo'
.\.venv\Scripts\python.exe -B -m uvicorn app.main:app --host 127.0.0.1 --port 8006
```

Для отдельной учебной схемы в `warehouse_test` задайте `DATABASE_URL` с параметром `options`, содержащим URL-кодированное значение `-c search_path=имя_схемы`.

## Учебные данные и тесты

В запущенном Compose создайте `warehouse_test` и подготовьте права. Для существующей тестовой базы пропустите `createdb`. В `psql` задайте пароли четырём тестовым логинам.

```powershell
docker compose exec -T db createdb -U warehouse -O warehouse_migrator warehouse_test
Get-Content -Raw -Encoding utf8 db/prepare_access.sql |
    docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_test
Get-Content -Raw -Encoding utf8 db/prepare_test_access.sql |
    docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_test
docker compose exec db psql -X -U warehouse -d warehouse_test
```

```text
\password warehouse_test_shop_a
\password warehouse_test_shop_b
\password warehouse_test_employee
\password warehouse_test_manager
\q
```

Генератор создаёт отдельную схему, проверяет целостность и формирует наборы минимум из 140, 1000 или 100000 операционных строк. Для повторной генерации выберите свободное имя схемы. `--stage-4` устанавливает версию до оптимизации для эксперимента производительности.

```powershell
$env:TEST_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_test'
$env:DATASET_DATABASE_URL = $env:TEST_DATABASE_URL
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile demo --schema warehouse_data_demo_lesson --seed 2026
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile standard --schema warehouse_data_standard_lesson --seed 2026
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile performance --schema warehouse_data_performance_lesson --seed 2026 --stage-4
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --schema warehouse_data_performance_lesson --check
```

Для pytest задайте пароли приложения, мигратора и четырёх тестовых ролей. `WAREHOUSE_VERIFIED_PERFORMANCE_SCHEMA` позволяет использовать проверенную нагрузочную схему. Если её нет, запускайте pytest без этой переменной.

```powershell
$warehouseTestPasswords = @{}
foreach ($warehouseTestRole in @('warehouse_app','warehouse_migrator','warehouse_test_shop_a',
    'warehouse_test_shop_b','warehouse_test_employee','warehouse_test_manager')) {
    $testCredential = Get-Credential -UserName $warehouseTestRole -Message 'Пароль для регрессионных тестов'
    $warehouseTestPasswords[$warehouseTestRole] = $testCredential.GetNetworkCredential().Password
}
$env:WAREHOUSE_TEST_PASSWORDS = $warehouseTestPasswords | ConvertTo-Json -Compress
$env:WAREHOUSE_VERIFIED_PERFORMANCE_SCHEMA = 'warehouse_data_performance_lesson'
.\.venv\Scripts\python.exe -X utf8 -B -m pytest -q -p no:cacheprovider
Remove-Item Env:WAREHOUSE_TEST_PASSWORDS
Remove-Variable warehouseTestPasswords, testCredential
```

### Пакетный импорт поставок

CSV в UTF-8 содержит `reference,store_inn,warehouse_code,supplier_name,expected_date,sku,expected_qty`. Строки группируются по внешней ссылке, магазину и складу. Импорт атомарен. Пример рассчитан на набор `demo` с `seed 2026`.

```powershell
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_test -c "INSERT INTO warehouse_data_demo_lesson.warehouse_db_principal(login_role,id_employee) VALUES ('warehouse_test_employee',1) ON CONFLICT DO NOTHING"
$env:IMPORT_DATABASE_URL = Get-WarehouseDsn 'warehouse_test_employee' 'warehouse_test'
.\.venv\Scripts\python.exe -X utf8 -B scripts/import_supplies.py --schema warehouse_data_demo_lesson --file examples/supply_import_valid.csv --dry-run
.\.venv\Scripts\python.exe -X utf8 -B scripts/import_supplies.py --schema warehouse_data_demo_lesson --file examples/supply_import_valid.csv
```

`--dry-run` проверяет файл без записи. Импорт примера создаёт два уведомления и три позиции. Повторные внешние ссылки отклоняются. Для проверки ошибок доступен [некорректный пример](examples/supply_import_invalid.csv).

## Аналитика

Веб-интерфейс использует SQL из `db/analytics/`. Доступны текущие остатки, активный дефицит, график поставок, расхождения приёмки, очередь отгрузки, рейтинг отгрузок, выполнение запросов и динамика движений. Запросы используют JOIN, CTE, агрегатные и оконные функции.

Предусмотрены фильтрация, сортировка и пагинация. Верхняя граница периода исключается. Отчёт 08 показывает движения по журналу либо материализованному снимку и время его обновления. Обновление снимка администратором после первого заполнения выполняется через `REFRESH MATERIALIZED VIEW CONCURRENTLY`.

```powershell
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_demo -c "SELECT public.fn_refresh_daily_stock_movement();"
```

Для запуска SQL-отчётов из консоли используйте подготовленную учебную схему в `warehouse_test`. Скрипт поддерживает `--query`, `--from`, `--to` и фильтры по складу, магазину и товару.

```powershell
$env:ANALYTICS_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_test'
.\.venv\Scripts\python.exe -X utf8 -B -m scripts.run_analytics --schema warehouse_data_standard_lesson --from 2025-12-14 --to 2027-01-01
```

## Исследование производительности

В [performance/results](performance/results) сохранены планы `EXPLAIN (ANALYZE, BUFFERS)`, замеры чтения и записи, параметры среды и проверка конкурентного доступа. Эксперимент использует нагрузочную схему до оптимизации (`--stage-4`), новые копии, прогретый кеш и семь повторов. Сравниваются планы до и после `10_stage_5.sql`, результаты запросов также сверяются.

Для повторения используйте `TEST_DATABASE_URL` из раздела тестов. Если база работает в другом Compose-проекте, укажите его через `COMPOSE_PROJECT_NAME` и используемый файл окружения через `COMPOSE_ENV_FILES`. Оба подключения должны вести в `warehouse_test` этого проекта.

```powershell
$env:PERF_APP_DATABASE_URL = Get-WarehouseDsn 'warehouse_app' 'warehouse_test'
$warehousePerfTag = 's' + (Get-Date -Format 'yyyyMMddHHmmss')
.\.venv\Scripts\python.exe -X utf8 -B -m performance.run --docker-admin warehouse --source warehouse_data_performance_lesson --tag $warehousePerfTag --output "performance/runs/$warehousePerfTag" --repeats 7
Import-Csv "performance/runs/$warehousePerfTag/comparison.csv" | Format-Table -AutoSize
```

В сохранённом [сравнении](performance/results/comparison.csv) медианное время выполнения отчёта 02 снизилось с 18,345 до 10,614 мс, отчёта 05 с 16,353 до 7,278 мс, отчёта 07 с 19,985 до 15,425 мс. Для отчёта 08 по журналу получено 128,925 и 25,108 мс, по снимку 83,677 и 12,817 мс. Значения относятся к указанному набору и условиям измерения.

## Если запуск не удался

| Ситуация | Проверка |
|---|---|
| PostgreSQL не запускается на 5433 | Проверьте `docker ps` и выберите свободный порт |
| `password authentication failed` или `migrate` завершился с ошибкой | Сверьте используемый проект, том и локальный файл конфигурации. Первоначальные переменные PostgreSQL действуют при создании тома. Для смены пароля роли используйте интерактивное `\password` под администратором и согласованно обновите конфигурацию |
| База готова, веб-сервис отсутствует | Выполните `docker compose ps -a` и `docker compose logs --tail 80 migrate`. Веб ожидает успешного завершения мигратора |
| Не получается войти в интерфейс | Используйте логин из таблицы, пароль из локального `.env` и правильный адрес проекта. Если пароль назначили позднее через `set_password.py`, используйте последний назначенный пароль |
| Старый том не принят автоматической подготовкой | Следуйте инструкции [обновления через отдельную копию](docs/UPGRADE.md). Метка автоматической подготовки создаётся на чистом томе |
| Не видны строки снимка | Выберите журнал или обновите снимок под администратором. Проверьте период и доступные склад и магазин |

## Структура репозитория

| Путь | Содержимое |
|---|---|
| `app/` | FastAPI, авторизация, коллекции, шаблоны и стили |
| `db/` | Схема, ограничения, процедуры, миграции, SQL-отчёты и демоданные |
| `scripts/`, `examples/` | Мигратор, генераторы, импорт CSV, команды подготовки и образцы |
| `tests/` | Проверки PostgreSQL и HTTP |
| `performance/` | Планы EXPLAIN, результаты и повторение эксперимента |
| `docs/` | Диаграмма, фактический каталог, модель и обновление |
| `Dockerfile`, `docker-compose.yml`, `.env.example` | Воспроизводимая конфигурация без рабочих секретов |

