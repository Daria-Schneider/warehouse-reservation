# Воспроизведение эксперимента PostgreSQL

Команды PowerShell с подключением к `warehouse_test` приведены в [основном README](../README.md#исследование-производительности). Скрипт [run.py](run.py) по умолчанию берёт за основу `warehouse_analytics_performance` после этапа 4. Параметр `--source` принимает также воспроизведённую генератором нагрузочную схему с `--stage-4`. Используйте логин из `warehouse_owner` и `warehouse_app` для запросов под RLS. Docker используется для `pg_dump` и `psql` внутри контейнера проекта. Оригинальная схема сохраняется.

| Материал | Что смотреть |
|---|---|
| [sql/before](sql/before) и [sql/after](sql/after) | Четыре самостоятельных SELECT до и после. Во всех вариантах одинаковые параметры. Для динамики дополнительно переключается источник. |
| [Миграция 10](../db/10_stage_5.sql) | Команды CREATE INDEX и эквивалентное условие видимости проводок склада. |
| [results/environment.json](results/environment.json) | Версия, параметры PostgreSQL, размеры таблиц в строках, период и склад. |
| [results/indexes_before.json](results/indexes_before.json) и [results/indexes_after.json](results/indexes_after.json) | Все определения индексов копии и размеры в байтах. |
| [results](results) | По одному полному JSON-плану EXPLAIN (ANALYZE, BUFFERS, SETTINGS) для каждого варианта и фазы, выбранному по медианному времени. |
| [results/readings.csv](results/readings.csv) и [results/comparison.csv](results/comparison.csv) | Каждый из семи прогретых замеров, медианы, абсолютные и процентные изменения. |
| [results/verification.json](results/verification.json) | Сверка предметных таблиц, выдачи отчётов, снимка и области видимости проводок. |
| [results/refresh.csv](results/refresh.csv) | Замеры двух видов обновления снимка и время завершения отдельных вызовов. |
| [results/writes.csv](results/writes.csv), [results/write_workload.json](results/write_workload.json), [results/concurrency.json](results/concurrency.json) | Замеры записей, последовательности товаров и наблюдавшееся ожидание между складами. |

Настройки PostgreSQL одинаковы в обеих фазах. Скрипт работает с отдельной схемой до и после миграции, обновляет статистику, делает два прогревочных запуска и сохраняет измерения. В записи используются ещё две копии с одинаковым начальным содержимым. Каждая транзакция оформляет и утверждает запрос на сборку. Скрипт сравнивает равные пакеты операций до и после, сверяет количество завершённых запросов и проверяет остатки по журналу.

Пример чтения полного плана в PowerShell

```powershell
$warehousePlan = Get-Content -Raw -Encoding utf8 performance/results/after_08_live.json | ConvertFrom-Json
$warehousePlan[0] | ConvertTo-Json -Depth 100
```

Интерпретация планов, сравнение до и после и команды для устной демонстрации приведены в [STAGE_5_REPORT.md](../STAGE_5_REPORT.md).
