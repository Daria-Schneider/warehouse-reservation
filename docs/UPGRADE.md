# Резервное копирование, репетиция и обновление warehouse_demo

Существующий контейнер `warehouse-db-1` использует Compose-проект `warehouse` и порт хоста 5433. Среда репетиции использует другой Compose-проект, другую базу и свой том. В исходной `warehouse_demo` при обследовании было 17 предметных таблиц и пять обычных представлений. Журнал версий отсутствовал. Исходная база проверена на чтение и скопирована, миграция к ней не применялась.

## 1. Создать архив исходной базы

Команды выполняются из каталога проекта в Windows PowerShell. Если исходный контейнер имеет другое имя проекта или роль администратора, используйте его фактические параметры.

```powershell
$warehouseLegacyProject = 'warehouse'
$warehouseLegacyAdmin = 'postgres'
$warehouseBackupFolder = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'WarehouseBackups'
New-Item -ItemType Directory -Force -Path $warehouseBackupFolder | Out-Null
$warehouseStamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$warehouseDumpName = "warehouse_demo_$warehouseStamp.dump"
$warehouseDump = Join-Path $warehouseBackupFolder $warehouseDumpName

docker compose -p $warehouseLegacyProject exec -T db pg_dump -U $warehouseLegacyAdmin -d warehouse_demo -Fc -f "/tmp/$warehouseDumpName"
if ($LASTEXITCODE -ne 0) { throw 'Резервная копия не создана' }
docker compose -p $warehouseLegacyProject cp "db:/tmp/$warehouseDumpName" $warehouseDump
if ($LASTEXITCODE -ne 0) { throw 'Архив не скопирован на компьютер' }
Get-FileHash -LiteralPath $warehouseDump
docker compose -p $warehouseLegacyProject exec -T db pg_restore -l "/tmp/$warehouseDumpName"
```

Формат custom позволяет проверить оглавление и восстановить содержимое одним вызовом `pg_restore`. Копируйте бинарный файл через `docker compose cp`, чтобы Windows PowerShell не преобразовал поток как текст. Архив базы может содержать рабочие записи и хеши, поэтому храните его вне Git. Роли PostgreSQL глобальны для кластера, архив отдельной базы не создаёт их на новом сервере. [Документация PostgreSQL по pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html)

## 2. Восстановить в новую базу для репетиции

Создайте тестовый Compose-проект по инструкции [README](../README.md#изолированный-запуск-на-других-портах). Укажите используемый там файл конфигурации и новое имя базы. Команда `createdb` должна успешно создать пустую базу. При совпадении имени выберите другое, чтобы не затронуть прежнюю репетицию.

```powershell
$warehouseCheckProject = 'warehouse_check'
$warehouseCheckEnv = '.env.check'
$warehouseCheckDb = 'warehouse_demo_upgrade_check'
docker compose --env-file $warehouseCheckEnv -p $warehouseCheckProject cp $warehouseDump 'db:/tmp/warehouse_before_update.dump'
if ($LASTEXITCODE -ne 0) { throw 'Архив не скопирован в среду репетиции' }
docker compose --env-file $warehouseCheckEnv -p $warehouseCheckProject exec -T db createdb -U warehouse $warehouseCheckDb
if ($LASTEXITCODE -ne 0) { throw 'Новая база для восстановления не создана' }
docker compose --env-file $warehouseCheckEnv -p $warehouseCheckProject exec -T db pg_restore -U warehouse --single-transaction --exit-on-error -d $warehouseCheckDb /tmp/warehouse_before_update.dump
if ($LASTEXITCODE -ne 0) { throw 'Восстановление откатилось' }
```

Если на новом кластере отсутствуют перечисленные в архиве владельцы или роли выдачи прав, для технической репетиции можно восстановить с `--no-owner --no-acl` под администратором и затем подготовить права проекта. При переносе рабочего доступа сопоставьте прежние LOGIN-роли и привязки с администратором. Фактическая проверка этого проекта сохранила владельцев и ACL архива. [Документация PostgreSQL по pg_restore](https://www.postgresql.org/docs/16/app-pgrestore.html)

Перед запуском миграций зафиксируйте данные и последовательности в восстановленной базе. Затем подготовьте роли именно в копии и примените миграции под прежним владельцем объектов. В проверенном архиве это `warehouse`.

```powershell
Get-Content -Raw -Encoding utf8 db/prepare_access.sql |
    docker compose --env-file $warehouseCheckEnv -p $warehouseCheckProject exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d $warehouseCheckDb
if ($LASTEXITCODE -ne 0) { throw 'Права не подготовлены' }
$env:MIGRATION_DATABASE_URL = Get-WarehouseDsn 'warehouse' $warehouseCheckDb 55433
.\.venv\Scripts\python.exe -B scripts/migrate.py
if ($LASTEXITCODE -ne 0) { throw 'Миграция копии не завершилась' }
.\.venv\Scripts\python.exe -B scripts/migrate.py
```

Функция `Get-WarehouseDsn` определена в [README](../README.md#подключение-из-powershell). Укажите реальный порт проекта репетиции. Для архивного обновления флаг `--demo` не применяется. Сверьте строки всех 17 предметных таблиц по общим атрибутам до и после. Миграции дополняют модель полями `shipment.id_warehouse`, `shipment_item.is_active`, `request.id_warehouse` и `supply_notice.external_reference`. Повторный запуск должен оставить те же предметные строки и зарегистрированные версии. Дополнительно проверьте `SELECT count(*) FROM v_stock_reconciliation WHERE mismatch`, ожидается 0.

Фактическая репетиция использовала `warehouse_demo_stage7_rehearsal` в отдельном кластере. Все общие значения 17 таблиц, число строк и значения 13 исходных последовательностей совпали. Повторный запуск сохранил шесть записей версий. Архив остался вне репозитория.

## 3. Обновить рабочую базу после согласования

Назначьте окно без записей из приложения, сделайте свежий архив и повторите репетицию на копии именно этого архива. Только после подтверждения владельца выполните команды для рабочего проекта. Смена автоматически создаваемого проекта `warehouse_course` не переносит исходный том.

```powershell
Get-Content -Raw -Encoding utf8 db/prepare_access.sql |
    docker compose -p $warehouseLegacyProject exec -T db psql -X -v ON_ERROR_STOP=1 -U $warehouseLegacyAdmin -d warehouse_demo
if ($LASTEXITCODE -ne 0) { throw 'Права не подготовлены' }
$env:MIGRATION_DATABASE_URL = Get-WarehouseDsn 'warehouse' 'warehouse_demo' 5433
.\.venv\Scripts\python.exe -B scripts/migrate.py
if ($LASTEXITCODE -ne 0) { throw 'Миграция не завершилась' }
docker compose -p $warehouseLegacyProject exec -T db psql -X -U $warehouseLegacyAdmin -d warehouse_demo -c "SELECT filename FROM warehouse_schema_migration ORDER BY filename"
docker compose -p $warehouseLegacyProject exec -T db psql -X -U $warehouseLegacyAdmin -d warehouse_demo -c "SELECT count(*) FROM v_stock_reconciliation WHERE mismatch"
```

Первый запуск мигратора должен иметь права прежнего владельца. После передачи объектов используйте `warehouse_migrator` для миграций и `warehouse_app` для приложения. Настройте их пароли через `\password` в интерактивном `psql`, если они ещё не заданы. Для веб-входа существующему сотруднику при необходимости назначьте пароль через `scripts/set_password.py`. Проверьте аутентификацию и чтение остатков. При необходимости переключить веб на другой экземпляр используйте отдельное подключение `DATABASE_URL` и сохраните архив прежней базы.

## 4. Восстановить рабочую копию после сбоя

При ошибке внутри миграции изменения схемы откатываются одной транзакцией. Для возврата к сохранённому состоянию после уже зафиксированного обновления восстановите архив по шагу 2 в **новую базу**. Проверьте каталог, количество документов и сверку остатков. Затем согласованно переключите подключение приложения на проверенную восстановленную базу. Существующую базу и том оставьте для разбора. Архив отражает состояние на момент копирования. Записи, внесённые позже, требуется учитывать отдельно при восстановлении.
