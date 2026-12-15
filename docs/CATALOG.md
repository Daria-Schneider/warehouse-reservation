# Каталог PostgreSQL

Схема `public`, PostgreSQL 16.15. Определения сверены с системными каталогами мигрированной базы с помощью [document_schema.py](../scripts/document_schema.py). Порядок повторной выгрузки описан в [модели данных](DATA_MODEL.md#формирование-документации).

23 таблицы (17 предметных), 23 PK, 39 FK, 6 VIEW, 1 MATERIALIZED VIEW, 89 функций, 84 явных триггера, 156 внутренних триггеров PostgreSQL, 50 индексов, 28 политик RLS. Функции pgcrypto находятся в схеме `warehouse_crypto`. Знак `-` в таблицах означает отсутствие значения или ограничения.

## Предметные таблицы

### audit_log

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_audit` | `bigint` | Да | `IDENTITY ALWAYS` |
| `table_name` | `varchar(50)` | Да | - |
| `operation` | `varchar(10)` | Да | - |
| `row_id` | `text` | - | - |
| `old_data` | `jsonb` | - | - |
| `new_data` | `jsonb` | - | - |
| `changed_by` | `integer` | - | - |
| `changed_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |

| Ограничение | Определение |
|---|---|
| `audit_log_pkey` | `PRIMARY KEY (id_audit)` |

### destination

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_destination` | `integer` | Да | `IDENTITY ALWAYS` |
| `dest_type` | `varchar(10)` | Да | - |
| `name` | `varchar(150)` | Да | - |
| `address` | `varchar(255)` | Да | - |

| Ограничение | Определение |
|---|---|
| `destination_dest_type_check` | `CHECK (dest_type::text = ANY (ARRAY['ПВЗ'::character varying, 'Склад'::character varying]::text[]))` |
| `destination_pkey` | `PRIMARY KEY (id_destination)` |

### employee

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_employee` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_warehouse` | `integer` | Да | - |
| `full_name` | `varchar(150)` | Да | - |
| `role` | `varchar(10)` | Да | - |
| `is_active` | `boolean` | Да | `true` |

| Ограничение | Определение |
|---|---|
| `employee_id_warehouse_fkey` | `FOREIGN KEY (id_warehouse) REFERENCES warehouse(id_warehouse)` |
| `employee_pkey` | `PRIMARY KEY (id_employee)` |
| `employee_role_check` | `CHECK (role::text = ANY (ARRAY['employee'::character varying, 'manager'::character varying]::text[]))` |

### product

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_product` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_store` | `integer` | Да | - |
| `sku` | `varchar(50)` | Да | - |
| `name` | `varchar(200)` | Да | - |
| `unit` | `varchar(10)` | Да | `'шт'::character varying` |

| Ограничение | Определение |
|---|---|
| `product_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `product_id_store_sku_key` | `UNIQUE (id_store, sku)` |
| `product_pkey` | `PRIMARY KEY (id_product)` |

### report

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_report` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_store` | `integer` | Да | - |
| `report_type` | `varchar(30)` | Да | - |
| `id_request` | `integer` | - | - |
| `id_notice` | `integer` | - | - |
| `id_employee` | `integer` | - | - |
| `content` | `jsonb` | Да | - |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |

| Ограничение | Определение |
|---|---|
| `report_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `report_id_notice_fkey` | `FOREIGN KEY (id_notice) REFERENCES supply_notice(id_notice)` |
| `report_id_request_fkey` | `FOREIGN KEY (id_request) REFERENCES request(id_request)` |
| `report_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `report_pkey` | `PRIMARY KEY (id_report)` |

### request

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_request` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_store` | `integer` | Да | - |
| `req_type` | `varchar(10)` | Да | - |
| `id_parent_request` | `integer` | - | - |
| `id_destination` | `integer` | - | - |
| `status` | `varchar(15)` | Да | `'В работе'::character varying` |
| `id_employee` | `integer` | - | - |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |
| `id_warehouse` | `integer` | - | - |

| Ограничение | Определение |
|---|---|
| `ck_request_dest` | `CHECK ((req_type::text = 'ship'::text) = (id_destination IS NOT NULL))` |
| `ck_request_parent` | `CHECK ((req_type::text = 'pick'::text) = (id_parent_request IS NULL))` |
| `request_id_destination_fkey` | `FOREIGN KEY (id_destination) REFERENCES destination(id_destination)` |
| `request_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `request_id_parent_request_fkey` | `FOREIGN KEY (id_parent_request) REFERENCES request(id_request)` |
| `request_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `request_id_warehouse_fkey` | `FOREIGN KEY (id_warehouse) REFERENCES warehouse(id_warehouse)` |
| `request_pkey` | `PRIMARY KEY (id_request)` |
| `request_req_type_check` | `CHECK (req_type::text = ANY (ARRAY['pick'::character varying, 'ship'::character varying, 'wait'::character varying, 'cancel'::character varying]::text[]))` |
| `request_status_check` | `CHECK (status::text = ANY (ARRAY['В работе'::character varying, 'Выполнен'::character varying, 'Отклонён'::character varying]::text[]))` |
| `trg_request_reservations` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### request_item

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_request` | `integer` | Да | - |
| `id_product` | `integer` | Да | - |
| `ordered_qty` | `integer` | Да | - |

| Ограничение | Определение |
|---|---|
| `request_item_id_product_fkey` | `FOREIGN KEY (id_product) REFERENCES product(id_product)` |
| `request_item_id_request_fkey` | `FOREIGN KEY (id_request) REFERENCES request(id_request)` |
| `request_item_ordered_qty_check` | `CHECK (ordered_qty > 0)` |
| `request_item_pkey` | `PRIMARY KEY (id_request, id_product)` |

### reservation

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_reservation` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_request` | `integer` | Да | - |
| `id_stock` | `integer` | Да | - |
| `ordered_qty` | `integer` | Да | - |
| `reserved_qty` | `integer` | Да | `0` |
| `shipped_qty` | `integer` | Да | `0` |
| `status` | `varchar(15)` | Да | `'Зарезервировано'::character varying` |
| `id_decision_request` | `integer` | - | - |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |

| Ограничение | Определение |
|---|---|
| `ck_res_qty` | `CHECK (reserved_qty <= ordered_qty AND shipped_qty <= reserved_qty)` |
| `ck_reservation_shipped_quantity` | `CHECK (status::text = 'Отгружено'::text AND shipped_qty > 0 AND shipped_qty = reserved_qty OR status::text <> 'Отгружено'::text AND shipped_qty = 0)` |
| `reservation_id_decision_request_fkey` | `FOREIGN KEY (id_decision_request) REFERENCES request(id_request)` |
| `reservation_id_request_fkey` | `FOREIGN KEY (id_request) REFERENCES request(id_request)` |
| `reservation_id_request_id_stock_key` | `UNIQUE (id_request, id_stock)` |
| `reservation_id_stock_fkey` | `FOREIGN KEY (id_stock) REFERENCES stock(id_stock)` |
| `reservation_ordered_qty_check` | `CHECK (ordered_qty > 0)` |
| `reservation_pkey` | `PRIMARY KEY (id_reservation)` |
| `reservation_reserved_qty_check` | `CHECK (reserved_qty >= 0)` |
| `reservation_shipped_qty_check` | `CHECK (shipped_qty >= 0)` |
| `reservation_status_check` | `CHECK (status::text = ANY (ARRAY['Зарезервировано'::character varying, 'Отгружено'::character varying, 'Отменено'::character varying]::text[]))` |
| `trg_reservation_request` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |
| `trg_reservation_shipments` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |
| `trg_reservation_stock` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### shipment

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_shipment` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_store` | `integer` | Да | - |
| `id_request` | `integer` | - | - |
| `id_destination` | `integer` | Да | - |
| `id_employee` | `integer` | Да | - |
| `dest_address` | `varchar(255)` | Да | - |
| `status` | `varchar(15)` | Да | `'Сформирована'::character varying` |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |
| `shipped_at` | `timestamptz` | - | - |
| `id_warehouse` | `integer` | Да | - |

| Ограничение | Определение |
|---|---|
| `ck_shipment_shipped_at` | `CHECK ((status::text = 'Отгружена'::text) = (shipped_at IS NOT NULL))` |
| `shipment_id_destination_fkey` | `FOREIGN KEY (id_destination) REFERENCES destination(id_destination)` |
| `shipment_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `shipment_id_request_fkey` | `FOREIGN KEY (id_request) REFERENCES request(id_request)` |
| `shipment_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `shipment_id_warehouse_fkey` | `FOREIGN KEY (id_warehouse) REFERENCES warehouse(id_warehouse)` |
| `shipment_pkey` | `PRIMARY KEY (id_shipment)` |
| `shipment_status_check` | `CHECK (status::text = ANY (ARRAY['Сформирована'::character varying, 'Собрана'::character varying, 'Отгружена'::character varying, 'Отменена'::character varying]::text[]))` |
| `trg_shipment_contents` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |
| `trg_shipment_threshold` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### shipment_item

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_shipment` | `integer` | Да | - |
| `id_reservation` | `integer` | Да | - |
| `qty` | `integer` | Да | - |
| `is_active` | `boolean` | Да | - |

| Ограничение | Определение |
|---|---|
| `shipment_item_id_reservation_fkey` | `FOREIGN KEY (id_reservation) REFERENCES reservation(id_reservation)` |
| `shipment_item_id_shipment_fkey` | `FOREIGN KEY (id_shipment) REFERENCES shipment(id_shipment)` |
| `shipment_item_pkey` | `PRIMARY KEY (id_shipment, id_reservation)` |
| `shipment_item_qty_check` | `CHECK (qty > 0)` |
| `trg_shipment_item_threshold` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |
| `trg_shipment_item_threshold_after_delete` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |
| `trg_shipment_items_contents` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### status_transition

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `entity` | `varchar(30)` | Да | - |
| `from_status` | `varchar(15)` | Да | - |
| `to_status` | `varchar(15)` | Да | - |

| Ограничение | Определение |
|---|---|
| `status_transition_pkey` | `PRIMARY KEY (entity, from_status, to_status)` |

### stock

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_stock` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_warehouse` | `integer` | Да | - |
| `id_product` | `integer` | Да | - |
| `qty` | `integer` | Да | `0` |
| `reserved` | `integer` | Да | `0` |
| `updated_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |

| Ограничение | Определение |
|---|---|
| `ck_stock_balance` | `CHECK (qty >= 0 AND reserved >= 0 AND reserved <= qty)` |
| `stock_id_product_fkey` | `FOREIGN KEY (id_product) REFERENCES product(id_product)` |
| `stock_id_warehouse_fkey` | `FOREIGN KEY (id_warehouse) REFERENCES warehouse(id_warehouse)` |
| `stock_id_warehouse_id_product_key` | `UNIQUE (id_warehouse, id_product)` |
| `stock_pkey` | `PRIMARY KEY (id_stock)` |
| `trg_stock_journal` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### stock_operation

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_operation` | `bigint` | Да | `IDENTITY ALWAYS` |
| `id_stock` | `integer` | Да | - |
| `id_employee` | `integer` | - | - |
| `op_type` | `varchar(20)` | Да | - |
| `qty_delta` | `integer` | Да | `0` |
| `reserved_delta` | `integer` | Да | `0` |
| `id_notice` | `integer` | - | - |
| `id_reservation` | `integer` | - | - |
| `id_shipment` | `integer` | - | - |
| `reason` | `text` | - | - |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |

| Ограничение | Определение |
|---|---|
| `ck_op_nonzero` | `CHECK (qty_delta <> 0 OR reserved_delta <> 0)` |
| `ck_stock_operation_kind` | `CHECK ( CASE op_type WHEN 'ACCEPT'::text THEN qty_delta > 0 AND reserved_delta = 0 AND id_notice IS NOT NULL AND id_reservation IS NULL AND id_shipment IS NULL WHEN 'RESERVE'::text THEN qty_delta = 0 AND reserved_delta > 0 AND id_reservation IS NOT NULL AND id_notice IS NULL AND id_shipment IS NULL WHEN 'AUTO_RESERVE'::text THEN qty_delta = 0 AND reserved_delta > 0 AND id_reservation IS NOT NULL AND id_notice IS NOT NULL AND id_shipment IS NULL WHEN 'RELEASE'::text THEN qty_delta = 0 AND reserved_delta < 0 AND id_reservation IS NOT NULL AND id_notice IS NULL AND id_shipment IS NULL WHEN 'RELEASE_EXPIRED'::text THEN qty_delta = 0 AND reserved_delta < 0 AND id_reservation IS NOT NULL AND id_notice IS NULL AND id_shipment IS NULL WHEN 'SHIP'::text THEN qty_delta < 0 AND reserved_delta = qty_delta AND id_reservation IS NOT NULL AND id_shipment IS NOT NULL AND id_notice IS NULL WHEN 'ADJUST'::text THEN qty_delta <> 0 AND reserved_delta = 0 AND NULLIF(btrim(reason), ''::text) IS NOT NULL AND id_reservation IS NULL AND id_notice IS NULL AND id_shipment IS NULL ELSE false END)` |
| `stock_operation_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `stock_operation_id_notice_fkey` | `FOREIGN KEY (id_notice) REFERENCES supply_notice(id_notice)` |
| `stock_operation_id_reservation_fkey` | `FOREIGN KEY (id_reservation) REFERENCES reservation(id_reservation)` |
| `stock_operation_id_shipment_fkey` | `FOREIGN KEY (id_shipment) REFERENCES shipment(id_shipment)` |
| `stock_operation_id_stock_fkey` | `FOREIGN KEY (id_stock) REFERENCES stock(id_stock)` |
| `stock_operation_op_type_check` | `CHECK (op_type::text = ANY (ARRAY['ACCEPT'::character varying, 'RESERVE'::character varying, 'AUTO_RESERVE'::character varying, 'RELEASE'::character varying, 'RELEASE_EXPIRED'::character varying, 'SHIP'::character varying, 'ADJUST'::character varying]::text[]))` |
| `stock_operation_pkey` | `PRIMARY KEY (id_operation)` |
| `trg_operation_stock` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### store

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_store` | `integer` | Да | `IDENTITY ALWAYS` |
| `name` | `varchar(150)` | Да | - |
| `inn` | `varchar(12)` | Да | - |
| `email` | `varchar(150)` | Да | - |
| `phone` | `varchar(30)` | - | - |
| `min_ship_qty` | `integer` | Да | `1` |
| `ship_deadline_h` | `integer` | Да | `48` |

| Ограничение | Определение |
|---|---|
| `store_inn_key` | `UNIQUE (inn)` |
| `store_min_ship_qty_check` | `CHECK (min_ship_qty > 0)` |
| `store_pkey` | `PRIMARY KEY (id_store)` |
| `store_ship_deadline_h_check` | `CHECK (ship_deadline_h > 0)` |

### supply_item

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_notice` | `integer` | Да | - |
| `id_product` | `integer` | Да | - |
| `expected_qty` | `integer` | Да | - |
| `accepted_qty` | `integer` | - | - |

| Ограничение | Определение |
|---|---|
| `supply_item_accepted_qty_check` | `CHECK (accepted_qty >= 0)` |
| `supply_item_expected_qty_check` | `CHECK (expected_qty > 0)` |
| `supply_item_id_notice_fkey` | `FOREIGN KEY (id_notice) REFERENCES supply_notice(id_notice)` |
| `supply_item_id_product_fkey` | `FOREIGN KEY (id_product) REFERENCES product(id_product)` |
| `supply_item_pkey` | `PRIMARY KEY (id_notice, id_product)` |
| `trg_supply_item_postings` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### supply_notice

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_notice` | `integer` | Да | `IDENTITY ALWAYS` |
| `id_store` | `integer` | Да | - |
| `supplier_name` | `varchar(150)` | Да | - |
| `id_warehouse` | `integer` | Да | - |
| `expected_date` | `date` | Да | - |
| `status` | `varchar(15)` | Да | `'Пришло'::character varying` |
| `created_at` | `timestamptz` | Да | `fn_warehouse_event_time()` |
| `accepted_at` | `timestamptz` | - | - |
| `id_employee` | `integer` | - | - |
| `external_reference` | `varchar(64)` | - | - |

| Ограничение | Определение |
|---|---|
| `ck_supply_accepted_at` | `CHECK ((status::text = 'Выполнено'::text) = (accepted_at IS NOT NULL) AND (status::text <> 'Выполнено'::text OR id_employee IS NOT NULL))` |
| `ck_supply_external_reference` | `CHECK (external_reference IS NULL OR external_reference::text = btrim(external_reference::text) AND external_reference::text <> ''::text)` |
| `supply_notice_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `supply_notice_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `supply_notice_id_warehouse_fkey` | `FOREIGN KEY (id_warehouse) REFERENCES warehouse(id_warehouse)` |
| `supply_notice_pkey` | `PRIMARY KEY (id_notice)` |
| `supply_notice_status_check` | `CHECK (status::text = ANY (ARRAY['Пришло'::character varying, 'Выполнено'::character varying, 'Просрочено'::character varying]::text[]))` |
| `trg_supply_postings` | `TRIGGER DEFERRABLE INITIALLY DEFERRED` |

### warehouse

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_warehouse` | `integer` | Да | `IDENTITY ALWAYS` |
| `code` | `varchar(20)` | Да | - |
| `name` | `varchar(100)` | Да | - |
| `address` | `varchar(255)` | Да | - |

| Ограничение | Определение |
|---|---|
| `warehouse_code_key` | `UNIQUE (code)` |
| `warehouse_pkey` | `PRIMARY KEY (id_warehouse)` |

## Служебные таблицы

### analytics_snapshot_state

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `singleton` | `boolean` | Да | - |
| `refreshed_at` | `timestamptz` | - | - |

| Ограничение | Определение |
|---|---|
| `analytics_snapshot_state_pkey` | `PRIMARY KEY (singleton)` |
| `analytics_snapshot_state_singleton_check` | `CHECK (singleton)` |

### warehouse_auth_account

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `id_employee` | `integer` | Да | - |
| `login` | `text` | Да | - |
| `password_hash` | `text` | Да | - |
| `failed_attempts` | `integer` | Да | `0` |
| `locked_until` | `timestamptz` | - | - |

| Ограничение | Определение |
|---|---|
| `warehouse_auth_account_failed_attempts_check` | `CHECK (failed_attempts >= 0 AND failed_attempts <= 10)` |
| `warehouse_auth_account_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `warehouse_auth_account_login_check` | `CHECK (login ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'::text)` |
| `warehouse_auth_account_login_key` | `UNIQUE (login)` |
| `warehouse_auth_account_pkey` | `PRIMARY KEY (id_employee)` |

### warehouse_db_principal

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `login_role` | `regrole` | Да | - |
| `id_employee` | `integer` | - | - |
| `id_store` | `integer` | - | - |

| Ограничение | Определение |
|---|---|
| `warehouse_db_principal_check` | `CHECK ((id_employee IS NULL) <> (id_store IS NULL))` |
| `warehouse_db_principal_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee)` |
| `warehouse_db_principal_id_store_fkey` | `FOREIGN KEY (id_store) REFERENCES store(id_store)` |
| `warehouse_db_principal_pkey` | `PRIMARY KEY (login_role)` |

### warehouse_schema_migration

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `filename` | `text` | Да | - |
| `applied_at` | `timestamptz` | Да | `now()` |

| Ограничение | Определение |
|---|---|
| `warehouse_schema_migration_pkey` | `PRIMARY KEY (filename)` |

### warehouse_web_session

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `token_digest` | `bytea` | Да | - |
| `id_employee` | `integer` | Да | - |
| `expires_at` | `timestamptz` | Да | - |

| Ограничение | Определение |
|---|---|
| `warehouse_web_session_id_employee_fkey` | `FOREIGN KEY (id_employee) REFERENCES employee(id_employee) ON DELETE CASCADE` |
| `warehouse_web_session_pkey` | `PRIMARY KEY (token_digest)` |
| `warehouse_web_session_token_digest_check` | `CHECK (octet_length(token_digest) = 32)` |

### warehouse_write_guard

| Атрибут | Тип | NOT NULL | Значение по умолчанию |
|---|---|---|---|
| `singleton` | `boolean` | Да | - |
| `writer_xid` | `xid8` | Да | - |

| Ограничение | Определение |
|---|---|
| `warehouse_write_guard_pkey` | `PRIMARY KEY (singleton)` |
| `warehouse_write_guard_singleton_check` | `CHECK (singleton)` |

## Представления

| Тип | Объекты |
|---|---|
| VIEW | `stock_available`, `v_daily_stock_movement`, `v_overdue_reservations`, `v_reservation_state`, `v_ship_tasks`, `v_stock_reconciliation` |
| MATERIALIZED VIEW | `mv_daily_stock_movement` |

## Функции

| Сигнатура | Результат | Выполнение |
|---|---|---|
| `fn_accept_supply(p_employee integer, p_notice integer, p_items jsonb)` | `jsonb` | INVOKER |
| `fn_adjust_stock(p_employee integer, p_stock integer, p_qty_fact integer, p_reason text)` | `integer` | INVOKER |
| `fn_assert_request_reservations(p_request integer)` | `void` | INVOKER |
| `fn_assert_shipment_contents(p_shipment integer)` | `void` | INVOKER |
| `fn_assert_shipment_threshold(p_shipment integer)` | `void` | INVOKER |
| `fn_assert_stock_consistency(p_stock integer)` | `void` | INVOKER |
| `fn_assert_supply_postings(p_notice integer)` | `void` | INVOKER |
| `fn_check_shipment_employee(p_employee integer, p_warehouse integer)` | `void` | INVOKER |
| `fn_create_request(p_employee integer, p_store integer, p_items jsonb)` | `integer` | INVOKER |
| `fn_create_shipment(p_employee integer, p_instruction integer)` | `integer` | INVOKER |
| `fn_create_shipment_manual(p_employee integer, p_destination integer, p_reservations jsonb)` | `integer` | INVOKER |
| `fn_create_supply(p_employee integer, p_store integer, p_warehouse integer, p_supplier text, p_expected date, p_items jsonb)` | `integer` | INVOKER |
| `fn_current_store()` | `integer` | DEFINER |
| `fn_dataset_run_batch(p_cycles jsonb, p_as_of date)` | `void` | INVOKER |
| `fn_dispatch_allowed(p_qty bigint, p_min integer, p_late boolean)` | `boolean` | INVOKER |
| `fn_expire_supplies()` | `integer` | INVOKER |
| `fn_lock_warehouse_write()` | `void` | INVOKER |
| `fn_log_op(p_stock integer, p_type text, p_qty integer, p_res integer, p_notice integer, p_reservation integer, p_shipment integer, p_reason text)` | `void` | INVOKER |
| `fn_make_report(p_store integer, p_type text, p_request integer, p_notice integer, p_content jsonb)` | `integer` | INVOKER |
| `fn_operation_links_match(p_op stock_operation)` | `boolean` | INVOKER |
| `fn_refresh_daily_stock_movement(p_concurrently boolean)` | `timestamp with time zone` | INVOKER |
| `fn_register_instruction(p_employee integer, p_parent integer, p_type text, p_destination integer)` | `jsonb` | INVOKER |
| `fn_request_lines_editable(p_request integer)` | `boolean` | INVOKER |
| `fn_set_actor(p_employee integer)` | `void` | INVOKER |
| `fn_ship_condition(p_pick_request integer)` | `boolean` | INVOKER |
| `fn_shipment_cancel(p_employee integer, p_shipment integer)` | `void` | INVOKER |
| `fn_shipment_candidates(p_pick_request integer)` | `TABLE(id_reservation integer, reserved_qty integer, id_warehouse integer)` | INVOKER |
| `fn_shipment_collect(p_employee integer, p_shipment integer)` | `void` | INVOKER |
| `fn_shipment_ship(p_employee integer, p_shipment integer)` | `void` | INVOKER |
| `fn_supply_csv_errors(p_rows jsonb, p_staff_warehouse integer)` | `jsonb` | INVOKER |
| `fn_validate_request(p_employee integer, p_request integer, p_approve boolean, p_reason text)` | `jsonb` | INVOKER |
| `fn_warehouse_event_time()` | `timestamp with time zone` | INVOKER |
| `trg_assert_request_reservations()` | `trigger` | DEFINER |
| `trg_assert_reservation_shipments()` | `trigger` | DEFINER |
| `trg_assert_shipment_contents()` | `trigger` | DEFINER |
| `trg_assert_supply_postings()` | `trigger` | DEFINER |
| `trg_audit()` | `trigger` | INVOKER |
| `trg_check_shipment_threshold()` | `trigger` | DEFINER |
| `trg_check_shipment_threshold_after_delete()` | `trigger` | DEFINER |
| `trg_check_status()` | `trigger` | INVOKER |
| `trg_dataset_shipment_time()` | `trigger` | INVOKER |
| `trg_dataset_supply_time()` | `trigger` | INVOKER |
| `trg_document_status_boundary()` | `trigger` | INVOKER |
| `trg_immutable()` | `trigger` | INVOKER |
| `trg_keep_business_keys()` | `trigger` | INVOKER |
| `trg_lock_warehouse_write()` | `trigger` | INVOKER |
| `trg_prevent_document_removal()` | `trigger` | INVOKER |
| `trg_request_item_guard()` | `trigger` | INVOKER |
| `trg_request_parent_guard()` | `trigger` | INVOKER |
| `trg_request_warehouse_scope()` | `trigger` | INVOKER |
| `trg_reservation_links()` | `trigger` | INVOKER |
| `trg_revoke_inactive_sessions()` | `trigger` | INVOKER |
| `trg_shipment_item_guard()` | `trigger` | INVOKER |
| `trg_shipment_origin()` | `trigger` | INVOKER |
| `trg_stock_matches_journal()` | `trigger` | DEFINER |
| `trg_stock_nodelete()` | `trigger` | INVOKER |
| `trg_stock_operation_links()` | `trigger` | INVOKER |
| `trg_stock_touch()` | `trigger` | INVOKER |
| `trg_supply_completion()` | `trigger` | INVOKER |
| `trg_supply_item_guard()` | `trigger` | INVOKER |
| `trg_sync_shipment_items()` | `trigger` | INVOKER |
| `warehouse_accept_supply(p_notice integer, p_items jsonb)` | `jsonb` | DEFINER |
| `warehouse_add_destination(p_type text, p_name text, p_address text)` | `void` | DEFINER |
| `warehouse_add_product(p_store integer, p_sku text, p_name text, p_unit text)` | `void` | DEFINER |
| `warehouse_add_store(p_name text, p_inn text, p_email text, p_phone text, p_min integer, p_deadline integer)` | `void` | DEFINER |
| `warehouse_adjust_stock(p_stock integer, p_qty integer, p_reason text)` | `integer` | DEFINER |
| `warehouse_analytics_refreshed_at()` | `timestamp with time zone` | DEFINER |
| `warehouse_check_scope(p_target integer, p_warehouse integer)` | `void` | INVOKER |
| `warehouse_create_request(p_store integer, p_items jsonb)` | `integer` | DEFINER |
| `warehouse_create_shipment(p_instruction integer)` | `integer` | DEFINER |
| `warehouse_create_shipment_manual(p_destination integer, p_reservations jsonb)` | `integer` | DEFINER |
| `warehouse_create_supply(p_store integer, p_warehouse integer, p_supplier text, p_date date, p_items jsonb)` | `integer` | DEFINER |
| `warehouse_current_staff()` | `TABLE(id_employee integer, id_warehouse integer, full_name character varying, role character varying, warehouse_name character varying)` | DEFINER |
| `warehouse_current_warehouse()` | `integer` | INVOKER |
| `warehouse_daily_stock_snapshot(p_warehouse integer, p_store integer, p_product integer, p_before date)` | `SETOF mv_daily_stock_movement` | DEFINER |
| `warehouse_edit_draft(p_kind text, p_id integer, p_supplier text, p_expected date, p_items jsonb)` | `void` | DEFINER |
| `warehouse_expire_supplies()` | `integer` | DEFINER |
| `warehouse_import_supplies(p_rows jsonb, p_dry_run boolean)` | `jsonb` | DEFINER |
| `warehouse_login(p_login text, p_password text)` | `text` | DEFINER |
| `warehouse_logout()` | `void` | DEFINER |
| `warehouse_register_instruction(p_request integer, p_action text, p_destination integer)` | `jsonb` | DEFINER |
| `warehouse_remove_destination(p_id integer)` | `void` | DEFINER |
| `warehouse_require_staff(p_manager boolean)` | `employee` | INVOKER |
| `warehouse_save_reference(p_kind text, p_id integer, p_data jsonb)` | `integer` | DEFINER |
| `warehouse_set_employee_active(p_id integer, p_active boolean)` | `void` | DEFINER |
| `warehouse_set_password(p_employee integer, p_login text, p_password text)` | `void` | INVOKER |
| `warehouse_shipment_action(p_shipment integer, p_action text)` | `void` | DEFINER |
| `warehouse_token_digest(p_token text)` | `bytea` | INVOKER |
| `warehouse_validate_request(p_request integer, p_approve boolean, p_reason text)` | `jsonb` | DEFINER |

## Явные триггеры

| Таблица | Определение |
|---|---|
| `audit_log` | `CREATE TRIGGER trg_audit_immutable BEFORE DELETE OR UPDATE ON audit_log FOR EACH ROW EXECUTE FUNCTION trg_immutable()` |
| `audit_log` | `CREATE TRIGGER trg_audit_no_truncate BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable()` |
| `audit_log` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `destination` | `CREATE TRIGGER trg_audit_destination AFTER INSERT OR DELETE OR UPDATE ON destination FOR EACH ROW EXECUTE FUNCTION trg_audit('id_destination')` |
| `destination` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON destination FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `employee` | `CREATE TRIGGER trg_audit_employee AFTER INSERT OR DELETE OR UPDATE ON employee FOR EACH ROW EXECUTE FUNCTION trg_audit('id_employee')` |
| `employee` | `CREATE TRIGGER trg_revoke_inactive_sessions AFTER UPDATE OF is_active ON employee FOR EACH ROW WHEN (old.is_active AND NOT new.is_active) EXECUTE FUNCTION trg_revoke_inactive_sessions()` |
| `employee` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON employee FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `product` | `CREATE TRIGGER trg_audit_product AFTER INSERT OR DELETE OR UPDATE ON product FOR EACH ROW EXECUTE FUNCTION trg_audit('id_product')` |
| `product` | `CREATE TRIGGER trg_product_keep_keys BEFORE UPDATE ON product FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_product', 'id_store')` |
| `product` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON product FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `report` | `CREATE TRIGGER trg_report_immutable BEFORE DELETE OR UPDATE ON report FOR EACH ROW EXECUTE FUNCTION trg_immutable()` |
| `report` | `CREATE TRIGGER trg_report_no_truncate BEFORE TRUNCATE ON report FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable()` |
| `report` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON report FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `request` | `CREATE TRIGGER trg_audit_request AFTER INSERT OR DELETE OR UPDATE ON request FOR EACH ROW EXECUTE FUNCTION trg_audit('id_request')` |
| `request` | `CREATE TRIGGER trg_request_boundary BEFORE INSERT OR DELETE ON request FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('В работе')` |
| `request` | `CREATE TRIGGER trg_request_keep_keys BEFORE UPDATE ON request FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_request', 'id_store', 'req_type', 'id_parent_request', 'id_destination')` |
| `request` | `CREATE TRIGGER trg_request_parent_guard BEFORE INSERT ON request FOR EACH ROW EXECUTE FUNCTION trg_request_parent_guard()` |
| `request` | `CREATE CONSTRAINT TRIGGER trg_request_reservations AFTER INSERT OR UPDATE ON request DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_request_reservations()` |
| `request` | `CREATE TRIGGER trg_request_status BEFORE UPDATE ON request FOR EACH ROW EXECUTE FUNCTION trg_check_status('request')` |
| `request` | `CREATE TRIGGER trg_request_warehouse_scope BEFORE INSERT OR UPDATE ON request FOR EACH ROW EXECUTE FUNCTION trg_request_warehouse_scope()` |
| `request` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON request FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `request_item` | `CREATE TRIGGER trg_request_item_guard BEFORE INSERT OR DELETE OR UPDATE ON request_item FOR EACH ROW EXECUTE FUNCTION trg_request_item_guard()` |
| `request_item` | `CREATE TRIGGER trg_request_item_no_truncate BEFORE TRUNCATE ON request_item FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |
| `request_item` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON request_item FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `reservation` | `CREATE TRIGGER trg_audit_reservation AFTER INSERT OR DELETE OR UPDATE ON reservation FOR EACH ROW EXECUTE FUNCTION trg_audit('id_reservation')` |
| `reservation` | `CREATE TRIGGER trg_reservation_boundary BEFORE INSERT ON reservation FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Зарезервировано')` |
| `reservation` | `CREATE TRIGGER trg_reservation_keep_keys BEFORE UPDATE ON reservation FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_reservation', 'id_request', 'id_stock', 'ordered_qty')` |
| `reservation` | `CREATE TRIGGER trg_reservation_links BEFORE INSERT OR UPDATE ON reservation FOR EACH ROW EXECUTE FUNCTION trg_reservation_links()` |
| `reservation` | `CREATE TRIGGER trg_reservation_no_delete BEFORE DELETE ON reservation FOR EACH ROW EXECUTE FUNCTION trg_prevent_document_removal()` |
| `reservation` | `CREATE TRIGGER trg_reservation_no_truncate BEFORE TRUNCATE ON reservation FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |
| `reservation` | `CREATE CONSTRAINT TRIGGER trg_reservation_request AFTER INSERT ON reservation DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_request_reservations()` |
| `reservation` | `CREATE CONSTRAINT TRIGGER trg_reservation_shipments AFTER UPDATE ON reservation DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_reservation_shipments()` |
| `reservation` | `CREATE TRIGGER trg_reservation_status BEFORE UPDATE ON reservation FOR EACH ROW EXECUTE FUNCTION trg_check_status('reservation')` |
| `reservation` | `CREATE CONSTRAINT TRIGGER trg_reservation_stock AFTER INSERT OR DELETE OR UPDATE ON reservation DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal()` |
| `reservation` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON reservation FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `shipment` | `CREATE TRIGGER trg_audit_shipment AFTER INSERT OR DELETE OR UPDATE ON shipment FOR EACH ROW EXECUTE FUNCTION trg_audit('id_shipment')` |
| `shipment` | `CREATE TRIGGER trg_dataset_shipment_time BEFORE UPDATE ON shipment FOR EACH ROW EXECUTE FUNCTION trg_dataset_shipment_time()` |
| `shipment` | `CREATE TRIGGER trg_shipment_boundary BEFORE INSERT OR DELETE ON shipment FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Сформирована')` |
| `shipment` | `CREATE CONSTRAINT TRIGGER trg_shipment_contents AFTER INSERT OR UPDATE ON shipment DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_shipment_contents()` |
| `shipment` | `CREATE TRIGGER trg_shipment_keep_keys BEFORE UPDATE ON shipment FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_shipment', 'id_store', 'id_request', 'id_destination', 'id_warehouse', 'id_employee', 'dest_address')` |
| `shipment` | `CREATE TRIGGER trg_shipment_origin BEFORE INSERT ON shipment FOR EACH ROW EXECUTE FUNCTION trg_shipment_origin()` |
| `shipment` | `CREATE TRIGGER trg_shipment_status BEFORE UPDATE ON shipment FOR EACH ROW EXECUTE FUNCTION trg_check_status('shipment')` |
| `shipment` | `CREATE CONSTRAINT TRIGGER trg_shipment_threshold AFTER INSERT ON shipment DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold()` |
| `shipment` | `CREATE TRIGGER trg_sync_shipment_items AFTER UPDATE OF status ON shipment FOR EACH ROW WHEN (old.status::text IS DISTINCT FROM new.status::text) EXECUTE FUNCTION trg_sync_shipment_items()` |
| `shipment` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON shipment FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `shipment_item` | `CREATE TRIGGER trg_shipment_item_guard BEFORE INSERT OR DELETE OR UPDATE ON shipment_item FOR EACH ROW EXECUTE FUNCTION trg_shipment_item_guard()` |
| `shipment_item` | `CREATE TRIGGER trg_shipment_item_no_truncate BEFORE TRUNCATE ON shipment_item FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |
| `shipment_item` | `CREATE CONSTRAINT TRIGGER trg_shipment_item_threshold AFTER INSERT OR UPDATE ON shipment_item DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold()` |
| `shipment_item` | `CREATE CONSTRAINT TRIGGER trg_shipment_item_threshold_after_delete AFTER DELETE ON shipment_item DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold_after_delete()` |
| `shipment_item` | `CREATE CONSTRAINT TRIGGER trg_shipment_items_contents AFTER INSERT OR DELETE OR UPDATE ON shipment_item DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_shipment_contents()` |
| `shipment_item` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON shipment_item FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `status_transition` | `CREATE TRIGGER trg_status_graph_read_only BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON status_transition FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |
| `status_transition` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON status_transition FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `stock` | `CREATE CONSTRAINT TRIGGER trg_stock_journal AFTER INSERT OR UPDATE ON stock DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal()` |
| `stock` | `CREATE TRIGGER trg_stock_keep_keys BEFORE UPDATE ON stock FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_stock', 'id_warehouse', 'id_product')` |
| `stock` | `CREATE TRIGGER trg_stock_no_truncate BEFORE TRUNCATE ON stock FOR EACH STATEMENT EXECUTE FUNCTION trg_stock_nodelete()` |
| `stock` | `CREATE TRIGGER trg_stock_nodelete BEFORE DELETE ON stock FOR EACH ROW EXECUTE FUNCTION trg_stock_nodelete()` |
| `stock` | `CREATE TRIGGER trg_stock_touch BEFORE UPDATE ON stock FOR EACH ROW EXECUTE FUNCTION trg_stock_touch()` |
| `stock` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON stock FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `stock_operation` | `CREATE TRIGGER trg_op_immutable BEFORE DELETE OR UPDATE ON stock_operation FOR EACH ROW EXECUTE FUNCTION trg_immutable()` |
| `stock_operation` | `CREATE TRIGGER trg_operation_no_truncate BEFORE TRUNCATE ON stock_operation FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable()` |
| `stock_operation` | `CREATE CONSTRAINT TRIGGER trg_operation_stock AFTER INSERT ON stock_operation DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal()` |
| `stock_operation` | `CREATE TRIGGER trg_stock_operation_links BEFORE INSERT ON stock_operation FOR EACH ROW EXECUTE FUNCTION trg_stock_operation_links()` |
| `stock_operation` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON stock_operation FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `store` | `CREATE TRIGGER trg_audit_store AFTER INSERT OR DELETE OR UPDATE ON store FOR EACH ROW EXECUTE FUNCTION trg_audit('id_store')` |
| `store` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON store FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `supply_item` | `CREATE TRIGGER trg_supply_item_guard BEFORE INSERT OR DELETE OR UPDATE ON supply_item FOR EACH ROW EXECUTE FUNCTION trg_supply_item_guard()` |
| `supply_item` | `CREATE TRIGGER trg_supply_item_no_truncate BEFORE TRUNCATE ON supply_item FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |
| `supply_item` | `CREATE CONSTRAINT TRIGGER trg_supply_item_postings AFTER INSERT OR DELETE OR UPDATE ON supply_item DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_supply_postings()` |
| `supply_item` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON supply_item FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `supply_notice` | `CREATE TRIGGER trg_audit_supply AFTER INSERT OR DELETE OR UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_audit('id_notice')` |
| `supply_notice` | `CREATE TRIGGER trg_dataset_supply_time BEFORE UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_dataset_supply_time()` |
| `supply_notice` | `CREATE TRIGGER trg_supply_boundary BEFORE INSERT OR DELETE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Пришло')` |
| `supply_notice` | `CREATE TRIGGER trg_supply_completion BEFORE UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_supply_completion()` |
| `supply_notice` | `CREATE TRIGGER trg_supply_keep_keys BEFORE UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_notice', 'id_store', 'id_warehouse')` |
| `supply_notice` | `CREATE TRIGGER trg_supply_keep_reference BEFORE UPDATE OF external_reference ON supply_notice FOR EACH ROW WHEN (old.external_reference IS NOT NULL) EXECUTE FUNCTION trg_keep_business_keys('external_reference')` |
| `supply_notice` | `CREATE CONSTRAINT TRIGGER trg_supply_postings AFTER INSERT OR UPDATE ON supply_notice DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_supply_postings()` |
| `supply_notice` | `CREATE TRIGGER trg_supply_status BEFORE UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_check_status('supply_notice')` |
| `supply_notice` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON supply_notice FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `warehouse` | `CREATE TRIGGER trg_audit_warehouse AFTER INSERT OR DELETE OR UPDATE ON warehouse FOR EACH ROW EXECUTE FUNCTION trg_audit('id_warehouse')` |
| `warehouse` | `CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON warehouse FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()` |
| `warehouse_write_guard` | `CREATE TRIGGER trg_writer_lock_no_delete BEFORE DELETE ON warehouse_write_guard FOR EACH ROW EXECUTE FUNCTION trg_prevent_document_removal()` |
| `warehouse_write_guard` | `CREATE TRIGGER trg_writer_lock_no_truncate BEFORE TRUNCATE ON warehouse_write_guard FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal()` |

## Индексы

| Определение |
|---|
| `CREATE UNIQUE INDEX analytics_snapshot_state_pkey ON public.analytics_snapshot_state USING btree (singleton)` |
| `CREATE UNIQUE INDEX audit_log_pkey ON public.audit_log USING btree (id_audit)` |
| `CREATE INDEX ix_audit_table ON public.audit_log USING btree (table_name, changed_at DESC)` |
| `CREATE UNIQUE INDEX destination_pkey ON public.destination USING btree (id_destination)` |
| `CREATE UNIQUE INDEX employee_pkey ON public.employee USING btree (id_employee)` |
| `CREATE UNIQUE INDEX uq_mv_daily_stock_movement ON public.mv_daily_stock_movement USING btree (id_warehouse, id_store, id_product, movement_day)` |
| `CREATE INDEX ix_product_store ON public.product USING btree (id_store)` |
| `CREATE UNIQUE INDEX product_id_store_sku_key ON public.product USING btree (id_store, sku)` |
| `CREATE UNIQUE INDEX product_pkey ON public.product USING btree (id_product)` |
| `CREATE INDEX ix_report_store ON public.report USING btree (id_store, created_at DESC)` |
| `CREATE UNIQUE INDEX report_pkey ON public.report USING btree (id_report)` |
| `CREATE INDEX ix_request_parent ON public.request USING btree (id_parent_request)` |
| `CREATE INDEX ix_request_store ON public.request USING btree (id_store)` |
| `CREATE INDEX ix_request_warehouse_type_created ON public.request USING btree (id_warehouse, req_type, created_at)` |
| `CREATE UNIQUE INDEX request_pkey ON public.request USING btree (id_request)` |
| `CREATE UNIQUE INDEX request_item_pkey ON public.request_item USING btree (id_request, id_product)` |
| `CREATE INDEX ix_reservation_active_shortage_request ON public.reservation USING btree (id_request) WHERE (((status)::text = 'Зарезервировано'::text) AND ((ordered_qty - reserved_qty) > 0))` |
| `CREATE INDEX ix_reservation_fifo ON public.reservation USING btree (id_stock, status, created_at)` |
| `CREATE INDEX ix_reservation_req ON public.reservation USING btree (id_request)` |
| `CREATE UNIQUE INDEX reservation_id_request_id_stock_key ON public.reservation USING btree (id_request, id_stock)` |
| `CREATE UNIQUE INDEX reservation_pkey ON public.reservation USING btree (id_reservation)` |
| `CREATE INDEX ix_shipment_req ON public.shipment USING btree (id_request)` |
| `CREATE UNIQUE INDEX shipment_pkey ON public.shipment USING btree (id_shipment)` |
| `CREATE INDEX ix_shipitem_res ON public.shipment_item USING btree (id_reservation)` |
| `CREATE UNIQUE INDEX shipment_item_pkey ON public.shipment_item USING btree (id_shipment, id_reservation)` |
| `CREATE UNIQUE INDEX uq_shipment_item_active_reservation ON public.shipment_item USING btree (id_reservation) WHERE is_active` |
| `CREATE UNIQUE INDEX status_transition_pkey ON public.status_transition USING btree (entity, from_status, to_status)` |
| `CREATE INDEX ix_stock_product ON public.stock USING btree (id_product)` |
| `CREATE UNIQUE INDEX stock_id_warehouse_id_product_key ON public.stock USING btree (id_warehouse, id_product)` |
| `CREATE UNIQUE INDEX stock_pkey ON public.stock USING btree (id_stock)` |
| `CREATE INDEX ix_op_stock ON public.stock_operation USING btree (id_stock, created_at)` |
| `CREATE UNIQUE INDEX stock_operation_pkey ON public.stock_operation USING btree (id_operation)` |
| `CREATE UNIQUE INDEX uq_accept_operation_once ON public.stock_operation USING btree (id_notice, id_stock) WHERE ((op_type)::text = 'ACCEPT'::text)` |
| `CREATE UNIQUE INDEX uq_ship_operation_once ON public.stock_operation USING btree (id_shipment, id_reservation) WHERE ((op_type)::text = 'SHIP'::text)` |
| `CREATE UNIQUE INDEX store_inn_key ON public.store USING btree (inn)` |
| `CREATE UNIQUE INDEX store_pkey ON public.store USING btree (id_store)` |
| `CREATE UNIQUE INDEX supply_item_pkey ON public.supply_item USING btree (id_notice, id_product)` |
| `CREATE INDEX ix_supply_status_date ON public.supply_notice USING btree (status, expected_date)` |
| `CREATE INDEX ix_supply_store ON public.supply_notice USING btree (id_store)` |
| `CREATE UNIQUE INDEX supply_notice_pkey ON public.supply_notice USING btree (id_notice)` |
| `CREATE UNIQUE INDEX uq_supply_external_reference ON public.supply_notice USING btree (id_store, id_warehouse, external_reference) WHERE (external_reference IS NOT NULL)` |
| `CREATE UNIQUE INDEX warehouse_code_key ON public.warehouse USING btree (code)` |
| `CREATE UNIQUE INDEX warehouse_pkey ON public.warehouse USING btree (id_warehouse)` |
| `CREATE UNIQUE INDEX warehouse_auth_account_login_key ON public.warehouse_auth_account USING btree (login)` |
| `CREATE UNIQUE INDEX warehouse_auth_account_pkey ON public.warehouse_auth_account USING btree (id_employee)` |
| `CREATE UNIQUE INDEX warehouse_db_principal_pkey ON public.warehouse_db_principal USING btree (login_role)` |
| `CREATE UNIQUE INDEX warehouse_schema_migration_pkey ON public.warehouse_schema_migration USING btree (filename)` |
| `CREATE INDEX ix_web_session_employee ON public.warehouse_web_session USING btree (id_employee)` |
| `CREATE UNIQUE INDEX warehouse_web_session_pkey ON public.warehouse_web_session USING btree (token_digest)` |
| `CREATE UNIQUE INDEX warehouse_write_guard_pkey ON public.warehouse_write_guard USING btree (singleton)` |

## Политики RLS

| Таблица и политика | Роли | Команда | USING | WITH CHECK |
|---|---|---|---|---|
| `audit_log.p_staff_audit` | `warehouse_employee` | SELECT | `(EXISTS ( SELECT 1 FROM employee e WHERE (e.id_employee = audit_log.changed_by)))` | - |
| `destination.p_staff_destination` | `warehouse_employee` | SELECT | `(( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse) IS NOT NULL)` | - |
| `employee.p_staff_employee` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
| `product.p_product` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `product.p_staff_product` | `warehouse_employee` | SELECT | `(( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse) IS NOT NULL)` | - |
| `report.p_report` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `report.p_staff_report` | `warehouse_employee` | SELECT | `((EXISTS ( SELECT 1 FROM request q WHERE (q.id_request = report.id_request))) OR (EXISTS ( SELECT 1 FROM supply_notice n WHERE (n.id_notice = report.id_notice))) OR ((id_request IS NULL) AND (id_notice IS NULL) AND (EXISTS ( SELECT 1 FROM shipment sh WHERE ((sh.id_shipment)::text = (report.content ->> 'shipment_id'::text))))))` | - |
| `request.p_request` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `request.p_staff_request` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
| `request_item.p_reqitem` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM request r WHERE (r.id_request = request_item.id_request)))` | - |
| `request_item.p_staff_request_item` | `warehouse_employee` | SELECT | `(EXISTS ( SELECT 1 FROM request q WHERE (q.id_request = request_item.id_request)))` | - |
| `reservation.p_resv` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM request r WHERE (r.id_request = reservation.id_request)))` | - |
| `reservation.p_staff_reservation` | `warehouse_employee` | SELECT | `((EXISTS ( SELECT 1 FROM stock s WHERE (s.id_stock = reservation.id_stock))) AND (EXISTS ( SELECT 1 FROM request q WHERE (q.id_request = reservation.id_request))))` | - |
| `shipment.p_ship` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `shipment.p_staff_shipment` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
| `shipment_item.p_shipitem` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM shipment s WHERE (s.id_shipment = shipment_item.id_shipment)))` | - |
| `shipment_item.p_staff_shipment_item` | `warehouse_employee` | SELECT | `(EXISTS ( SELECT 1 FROM shipment sh WHERE (sh.id_shipment = shipment_item.id_shipment)))` | - |
| `stock.p_staff_stock` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
| `stock.p_stock` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM product p WHERE (p.id_product = stock.id_product)))` | - |
| `stock_operation.p_op` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM stock s WHERE (s.id_stock = stock_operation.id_stock)))` | - |
| `stock_operation.p_staff_operation` | `warehouse_employee` | SELECT | `(id_stock IN ( SELECT s.id_stock FROM stock s))` | - |
| `store.p_staff_store` | `warehouse_employee` | SELECT | `(( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse) IS NOT NULL)` | - |
| `store.p_store_own` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `supply_item.p_staff_supply_item` | `warehouse_employee` | SELECT | `(EXISTS ( SELECT 1 FROM supply_notice n WHERE (n.id_notice = supply_item.id_notice)))` | - |
| `supply_item.p_supitem` | `store_app` | SELECT | `(EXISTS ( SELECT 1 FROM supply_notice n WHERE (n.id_notice = supply_item.id_notice)))` | - |
| `supply_notice.p_staff_supply` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
| `supply_notice.p_supply` | `store_app` | SELECT | `(id_store = fn_current_store())` | - |
| `warehouse.p_staff_warehouse` | `warehouse_employee` | SELECT | `(id_warehouse = ( SELECT warehouse_current_warehouse() AS warehouse_current_warehouse))` | - |
