# Сервис управления складским учётом и резервированием

Система ведёт складские остатки и историю движений, принимает поставки, резервирует товар по запросам магазинов, оформляет накладные и поддерживает инвентаризацию. PostgreSQL 16 хранит данные и обеспечивает бизнес-правила, целостность и доступ. Приложение на Python 3.14, FastAPI, Jinja и psycopg предоставляет веб-интерфейс и восемь аналитических отчётов.

[Модель и ER-диаграмма](docs/DATA_MODEL.md) · [Защита за 10–15 минут](DEMONSTRATION.md) · [Резервная копия и безопасное обновление](docs/UPGRADE.md) · [Итоговый технический отчёт](STAGE_7_REPORT.md)

## Требования к компьютеру

Для веб-запуска на Windows нужны Docker Desktop в режиме Linux-контейнеров, Docker Compose v2 с поддержкой `--wait` и PowerShell. Доступ в интернет нужен для первой загрузки образов и зависимостей. По умолчанию используются локальные порты 5433 для PostgreSQL и 8000 для веб-интерфейса. Для генераторов, SQL-утилит и pytest дополнительно нужен Python 3.14 на компьютере.

## Первый запуск через Docker Compose

Откройте каталог `project/warehouse` в PowerShell. Скрипт создаст локальный `.env` со случайными паролями. При существующем файле он завершится, сохранив прежние значения. Сохраните этот файл для повторного запуска с тем же томом.

```powershell
.\scripts\New-LocalSettings.ps1
docker compose up --build -d --wait
docker compose ps -a
Invoke-RestMethod http://127.0.0.1:8000/health
```

Контейнер PostgreSQL должен иметь статус `healthy`. Одноразовый `migrate` успешно завершится с кодом 0. Веб-контейнер станет `healthy` после запуска FastAPI и проверки подключения. `/health` возвращает `ready = true`. Внутри сети приложение подключается к `db:5432` через ограниченную роль `warehouse_app`. PostgreSQL хранит данные в томе `pgdata` проекта. [Условия запуска сервисов в Docker Compose](https://docs.docker.com/compose/how-tos/startup-order/)

Откройте [http://127.0.0.1:8000](http://127.0.0.1:8000). На первом запуске заполняются справочники и связанные документы, создаются две демонстрационные учётные записи и обновляется снимок.

| Логин | Поле с паролем в локальном `.env` | Для чего использовать |
|---|---|---|
| `clerk-demo` | `WAREHOUSE_CLERK_PASSWORD` | Приёмка, запросы, резервы, накладные, аналитика |
| `manager-demo` | `WAREHOUSE_MANAGER_PASSWORD` | Те же операции, справочники и инвентаризация |

Если нужна пустая схема, при создании нового файла для нового тома добавьте `-WithoutDemo`. Для назначения новых веб-паролей используйте `scripts/set_password.py` из раздела ручных операций. Демоинициализация не меняет уже назначенные пароли при повторном запуске.

### Изолированный запуск на других портах

Если порт 5433 занят прежним контейнером проекта, используйте отдельное имя Compose и свободные порты. Прежний контейнер и его том продолжат работу. Выбранные здесь порты относятся только к этой копии.

```powershell
.\scripts\New-LocalSettings.ps1 -EnvFile .env.check -DbHostPort 55433 -WebHostPort 18007
docker compose --env-file .env.check -p warehouse_check up --build -d --wait
Invoke-RestMethod http://127.0.0.1:18007/health
```

Адрес этой копии — [http://127.0.0.1:18007](http://127.0.0.1:18007). Пароли в файле `.env.check`. При использовании такой копии передавайте тот же файл и имя проекта каждой команде Compose. В командах подключения с Windows указывайте 55433 вместо 5433.

## Остановка и повторный запуск

```powershell
docker compose stop
docker compose up -d --wait
```

Том хранит данные между запусками. При изменении кода или появлении новой миграции выполните `docker compose up --build -d --wait`. Для отдельной повторной проверки миграций на управляемом томе используйте `docker compose run --rm --no-deps migrate` после готовности PostgreSQL. Применённые версии берутся из `warehouse_schema_migration`. Старую базу без служебной метки обновляют вручную после резервного копирования и репетиции. [Безопасное обновление и восстановление](docs/UPGRADE.md)

## Подключение из PowerShell

Создайте локальное окружение для утилит и тестов. Пароли подставляйте интерактивно под нужной ролью. Функция ниже применяется в следующих разделах.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

function Get-WarehouseDsn($role, $database, $port = 5433) {
    $credential = Get-Credential -UserName $role -Message "PostgreSQL / $database"
    $encoded = [Uri]::EscapeDataString($credential.GetNetworkCredential().Password)
    "postgresql://${role}:${encoded}@127.0.0.1:${port}/$database"
}
```

Для отдельного применения текущей версии используйте логин мигратора. Для назначения входа сотруднику передайте его ID и логин. Скрипт запросит новый пароль без отображения ввода.

```powershell
$env:MIGRATION_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_demo'
.\.venv\Scripts\python.exe -B scripts/migrate.py
.\.venv\Scripts\python.exe -B scripts/set_password.py 2 manager-demo
```

<a id="демонстрация-веб-приложения-на-этапе-6"></a>

При запуске вне Compose задайте `DATABASE_URL` для `warehouse_app`. Для подготовленной учебной схемы укажите `search_path` в параметрах подключения. Выберите порт, свободный в текущей конфигурации.

```powershell
$warehouseUiOptions = [Uri]::EscapeDataString('-c search_path=warehouse_ui_stage6')
$env:DATABASE_URL = (Get-WarehouseDsn 'warehouse_app' 'warehouse_test') + "?options=$warehouseUiOptions"
.\.venv\Scripts\python.exe -B -m uvicorn app.main:app --host 127.0.0.1 --port 8006
```

## Учебные данные и тесты

Внутри запущенного Compose один раз создайте отдельную `warehouse_test` и подготовьте её права. Если база уже есть, пропустите `createdb`. В `psql` задайте пароли только дополнительным тестовым логинам.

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

Генератор создаёт отдельную учебную схему, проверяет целостность и показывает число операционных строк. Задайте свободное имя, чтобы повторить генерацию. Параметр `--stage-4` нужен для нагрузочной копии до оптимизации. Обычная генерация использует текущие миграции. Сгенерированные наборы не загружаются во время обычного запуска Compose.

```powershell
$env:TEST_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_test'
$env:DATASET_DATABASE_URL = $env:TEST_DATABASE_URL
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile demo --schema warehouse_data_demo_lesson --seed 2026
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile standard --schema warehouse_data_standard_lesson --seed 2026
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --profile performance --schema warehouse_data_performance_lesson --seed 2026 --stage-4
.\.venv\Scripts\python.exe -X utf8 -B scripts/generate_data.py --schema warehouse_data_performance_lesson --check
```

Укажите пароли мигратора и приложения из локальной конфигурации и четыре пароля тестовых ролей, назначенные выше. Переменная с готовой нагрузочной схемой позволяет не создавать её заново внутри полного прогона. Если такой схемы ещё нет, удалите только эту переменную и запустите тесты, которые сами сформируют набор.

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

Файл в UTF-8 содержит `reference,store_inn,warehouse_code,supplier_name,expected_date,sku,expected_qty`. Строки с одной внешней ссылкой, магазином и складом составляют одно уведомление. Ошибка любой позиции отменяет загрузку всего файла. Пример соответствует учебному набору с `seed 2026`.

```powershell
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_test -c "INSERT INTO warehouse_data_demo_lesson.warehouse_db_principal(login_role,id_employee) VALUES ('warehouse_test_employee',1) ON CONFLICT DO NOTHING"
$env:IMPORT_DATABASE_URL = Get-WarehouseDsn 'warehouse_test_employee' 'warehouse_test'
.\.venv\Scripts\python.exe -X utf8 -B scripts/import_supplies.py --schema warehouse_data_demo_lesson --file examples/supply_import_valid.csv --dry-run
.\.venv\Scripts\python.exe -X utf8 -B scripts/import_supplies.py --schema warehouse_data_demo_lesson --file examples/supply_import_valid.csv
```

Первый вызов проверяет файл, второй создаёт два уведомления и три строки. Повторный импорт этих внешних ссылок отклоняется. Для проверки диагностик используйте [некорректный пример](examples/supply_import_invalid.csv) с `--dry-run`.

## Аналитика

В меню «Аналитика» выберите отчёт, фильтры, сортировку и размер страницы. Граница «До» исключается. В отчёте 08 доступны данные журнала и материализованный снимок с датой последнего успешного обновления. Администратор обновляет снимок командой ниже. После первого заполнения используется конкурентный REFRESH.

```powershell
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d warehouse_demo -c "SELECT public.fn_refresh_daily_stock_movement();"
```

Для выполнения тех же SELECT через консоль используйте идентичную схему внутри `warehouse_test`. Скрипт принимает `--query`, `--from`, `--to` и дополнительные фильтры. [Определения запросов, столбцов и параметров](db/analytics/README.md)

```powershell
$env:ANALYTICS_DATABASE_URL = Get-WarehouseDsn 'warehouse_migrator' 'warehouse_test'
.\.venv\Scripts\python.exe -X utf8 -B -m scripts.run_analytics --schema warehouse_data_standard_lesson --from 2025-12-14 --to 2027-01-01
```

<a id="открытие-аналитики-на-учебной-копии-в-браузере"></a>

Для браузерной демонстрации отдельных учебных схем используйте параметры подключения из раздела [«Подключение из PowerShell»](#подключение-из-powershell).

## Исследование производительности

Исторические планы и измерения этапа 5 сохранены в [performance/results](performance/results). Для повтора сгенерируйте нагрузочную схему с `--stage-4` и параметрами из раздела учебных данных. Скрипт создаёт новые копии, прогревает кеш, снимает планы до и после миграции 10 и сверяет результаты. Если Docker-проект отличается от проекта по умолчанию, задайте его через `COMPOSE_PROJECT_NAME`. Порт в обеих строках подключения должен соответствовать этому проекту.

```powershell
$env:PERF_APP_DATABASE_URL = Get-WarehouseDsn 'warehouse_app' 'warehouse_test'
$warehousePerfTag = 's' + (Get-Date -Format 'yyyyMMddHHmmss')
.\.venv\Scripts\python.exe -X utf8 -B -m performance.run --docker-admin warehouse --source warehouse_data_performance_lesson --tag $warehousePerfTag --output "performance/runs/$warehousePerfTag" --repeats 7
Import-Csv "performance/runs/$warehousePerfTag/comparison.csv" | Format-Table -AutoSize
```

[Методика и выводы этапа 5](STAGE_5_REPORT.md) · [Файлы исследования](performance/README.md)

## Если запуск не удался

| Ситуация | Проверка |
|---|---|
| PostgreSQL не запускается на 5433 | Посмотрите `docker ps` и выберите изолированный проект со свободным портом. На компьютере с прежним проектом 5433 уже занят |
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
| `PROJECT_AUDIT.md`, `STAGE_*_REPORT.md` | Исходный аудит, ход доработки и соответствие требованиям |

