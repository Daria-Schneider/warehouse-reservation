# Обновление и восстановление базы

Для ранее установленной базы `warehouse_demo` выполните резервное копирование, проверочное восстановление и миграцию на отдельной копии. Команды рассчитаны на Windows PowerShell и выполняются из корня репозитория. Подставьте имя исходного Compose-проекта, файл его окружения, роль администратора и фактический порт.

## Резервное копирование

В примере старый проект называется `warehouse`, администратор `postgres`. В текущей конфигурации Compose роль администратора называется `warehouse`.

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

`pg_dump -Fc` создаёт архив custom. `pg_restore -l` проверяет его оглавление, `Get-FileHash` фиксирует контрольную сумму. Для бинарных файлов используйте `docker compose cp`. Храните архив вне репозитория, так как он содержит данные и может содержать хеши паролей. Роли PostgreSQL относятся к кластеру и подготавливаются отдельно при переносе базы.

## Проверочное восстановление

Создайте отдельный проект по [инструкции изолированного запуска](../README.md#изолированный-запуск-на-других-портах). Используйте свободное имя базы для восстановления.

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

Если владельцы и получатели прав из архива отсутствуют, создайте необходимые роли или для технической проверки восстановите с `--no-owner --no-acl` под администратором в новой базе. При переносе рабочего доступа отдельно восстановите нужные привилегии, LOGIN-роли и их привязки.

## Проверка миграций

Зафиксируйте количество строк, значения общих атрибутов и последовательностей в восстановленной базе. Подготовьте права и запустите миграции под прежним владельцем объектов (`warehouse` в примере). Для `Get-WarehouseDsn` и локального Python-окружения см. [README](../README.md#подключение-из-powershell).

```powershell
Get-Content -Raw -Encoding utf8 db/prepare_access.sql |
    docker compose --env-file $warehouseCheckEnv -p $warehouseCheckProject exec -T db psql -X -v ON_ERROR_STOP=1 -U warehouse -d $warehouseCheckDb
if ($LASTEXITCODE -ne 0) { throw 'Права не подготовлены' }
$env:MIGRATION_DATABASE_URL = Get-WarehouseDsn 'warehouse' $warehouseCheckDb 55433
.\.venv\Scripts\python.exe -B scripts/migrate.py
if ($LASTEXITCODE -ne 0) { throw 'Миграция копии не завершилась' }
.\.venv\Scripts\python.exe -B scripts/migrate.py
```

Укажите порт проверочного проекта. Для существующей базы запускайте мигратор без `--demo`. Скрипт `scripts/migrate.py` распознаёт прежнюю схему, получает транзакционную advisory-блокировку и выполняет неприменённые SQL-файлы. В журнале `warehouse_schema_migration` хранятся имена файлов и даты применения.

После миграции сверяйте исходные общие атрибуты всех 17 предметных таблиц, количество строк и значения последовательностей. В итоговой схеме добавляются `shipment.id_warehouse`, `shipment_item.is_active`, `request.id_warehouse`, `supply_notice.external_reference` и служебные объекты. Повторный запуск должен сохранить строки и список применённых версий.

```sql
SELECT filename FROM warehouse_schema_migration ORDER BY filename;
SELECT count(*) FROM v_stock_reconciliation WHERE mismatch;
```

Для обновления исходной схемы ожидаются шесть записей миграций `06_stage_1.sql` ... `11_stage_6.sql` и ноль расхождений. При ранее проведённой проверке на отдельной копии совпали общие значения 17 таблиц, количество строк и значения 13 исходных последовательностей. Повторная миграция сохранила шесть версий.

## Обновление рабочего экземпляра

Остановите запись в рабочую базу, сделайте свежий архив и проверьте его восстановление и обновление. Выполните команды после успешной проверки копии. Имя Compose-проекта определяет используемый том, поэтому указывайте исходный проект.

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

Первую миграцию выполняйте с правами прежнего владельца объектов. После передачи прав используйте `warehouse_migrator` для миграций и `warehouse_app` для веб-приложения. Пароли ролей назначаются командой `\password` в `psql`. Для веб-входа назначьте пароль через `scripts/set_password.py`, если требуется. Проверьте аутентификацию, остатки и доступ сотрудника и менеджера. Для подключения веб-приложения к обновлённому экземпляру используйте `DATABASE_URL`.

## Восстановление после сбоя

При ошибке миграции изменения схемы откатываются одной транзакцией. Для возврата после зафиксированного обновления восстановите архив в новую базу по инструкции выше. Проверьте структуру, документы и остатки, затем переключите подключение приложения на проверенную копию. Сохраните прежнюю базу и том для разбора. При восстановлении учитывайте записи, сделанные после резервного копирования.
