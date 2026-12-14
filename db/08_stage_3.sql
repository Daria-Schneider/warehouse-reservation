SELECT set_config('search_path', format('%I, pg_catalog, pg_temp', current_schema()), true);

-- Время операции можно моделировать только при генерации в отдельной тестовой схеме.
CREATE FUNCTION fn_warehouse_event_time() RETURNS timestamptz
LANGUAGE plpgsql STABLE SET search_path FROM CURRENT AS $$
DECLARE v_override text := NULLIF(current_setting('app.dataset_at', true), '');
        v_schema name := current_schema();
BEGIN
    IF v_override IS NULL THEN
        RETURN transaction_timestamp();
    END IF;
    IF current_database() <> 'warehouse_test'
       OR NOT pg_has_role(session_user, 'warehouse_owner', 'MEMBER')
       OR v_schema !~ '^warehouse_data_(demo|standard|performance)(_[a-z0-9]+)*$'
       OR NOT EXISTS (
           SELECT 1 FROM pg_namespace n WHERE n.nspname = v_schema
             AND n.nspowner = 'warehouse_owner'::regrole
             AND obj_description(n.oid, 'pg_namespace') = 'warehouse stage3 dataset:' || v_schema
       ) THEN
        RAISE EXCEPTION 'Моделирование даты доступно только владельцу помеченной тестовой схемы'
            USING ERRCODE = '42501';
    END IF;
    RETURN v_override::timestamptz;
END $$;

ALTER TABLE stock ALTER COLUMN updated_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE supply_notice ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE request ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE reservation ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE shipment ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE report ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE stock_operation ALTER COLUMN created_at SET DEFAULT fn_warehouse_event_time();
ALTER TABLE audit_log ALTER COLUMN changed_at SET DEFAULT fn_warehouse_event_time();

CREATE OR REPLACE FUNCTION trg_stock_touch() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    NEW.updated_at := fn_warehouse_event_time();
    RETURN NEW;
END $$;

CREATE FUNCTION trg_dataset_supply_time() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF NEW.status = 'Выполнено' AND OLD.status <> NEW.status AND NEW.accepted_at IS NOT NULL
       AND NULLIF(current_setting('app.dataset_at', true), '') IS NOT NULL THEN
        NEW.accepted_at := fn_warehouse_event_time();
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION trg_dataset_shipment_time() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF NEW.status = 'Отгружена' AND OLD.status <> NEW.status AND NEW.shipped_at IS NOT NULL
       AND NULLIF(current_setting('app.dataset_at', true), '') IS NOT NULL THEN
        NEW.shipped_at := fn_warehouse_event_time();
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_dataset_supply_time BEFORE UPDATE ON supply_notice
    FOR EACH ROW EXECUTE FUNCTION trg_dataset_supply_time();
CREATE TRIGGER trg_dataset_shipment_time BEFORE UPDATE ON shipment
    FOR EACH ROW EXECUTE FUNCTION trg_dataset_shipment_time();

CREATE OR REPLACE FUNCTION fn_expire_supplies() RETURNS int LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE r record; v_n int := 0;
BEGIN
    PERFORM fn_lock_warehouse_write();
    FOR r IN WITH u AS (
                 UPDATE supply_notice SET status = 'Просрочено'
                 WHERE status = 'Пришло' AND expected_date < fn_warehouse_event_time()::date
                 RETURNING id_notice, id_store)
             SELECT * FROM u LOOP
        PERFORM fn_make_report(r.id_store, 'supply_overdue', NULL, r.id_notice,
                jsonb_build_object('notice_id', r.id_notice));
        v_n := v_n + 1;
    END LOOP;
    RETURN v_n;
END $$;

ALTER TABLE supply_notice ADD COLUMN external_reference varchar(64);
ALTER TABLE supply_notice ADD CONSTRAINT ck_supply_external_reference
    CHECK (external_reference IS NULL OR (external_reference = btrim(external_reference) AND external_reference <> ''));
CREATE UNIQUE INDEX uq_supply_external_reference ON supply_notice(id_store,id_warehouse,external_reference)
    WHERE external_reference IS NOT NULL;

CREATE TRIGGER trg_supply_keep_reference BEFORE UPDATE OF external_reference ON supply_notice
    FOR EACH ROW WHEN (OLD.external_reference IS NOT NULL)
    EXECUTE FUNCTION trg_keep_business_keys('external_reference');

-- План передаётся одним параметром. Накладные, проводки и резерв формируют
-- штатные функции; при пакетировании ограничения и триггеры работают как обычно.
CREATE FUNCTION fn_dataset_run_batch(p_cycles jsonb, p_as_of date) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    c record;
    v_primary int; v_secondary int;
    v_notice int; v_first int; v_second int; v_extra int; v_shipment int;
    v_stock int; v_qty int;
    v_order jsonb;
    v_previous_time text := COALESCE(current_setting('app.dataset_at', true), '');
    v_previous_actor text := COALESCE(current_setting('app.employee_id', true), '');
BEGIN
    FOR c IN SELECT * FROM jsonb_to_recordset(p_cycles) AS planned(
        event_at timestamptz, warehouse_id int, store_id int, employee_id int,
        manager_id int, destination_id int, sku_primary text, sku_secondary text,
        name_primary text, name_secondary text, supplier text, primary_qty int,
        secondary_qty int, expected_qty int, secondary_order int, first_gap int,
        second_order int, refill_qty int, outcome int, pending boolean,
        multi_line boolean, adjust_qty int
    ) LOOP
        PERFORM set_config('app.dataset_at', c.event_at::text, true);
        PERFORM fn_warehouse_event_time();  -- проверка базы, схемы и роли перед первой записью
        PERFORM set_config('app.employee_id', '', true);  -- справочные строки создаёт генератор
        INSERT INTO product(id_store,sku,name) VALUES (c.store_id,c.sku_primary,c.name_primary)
        RETURNING id_product INTO v_primary;
        INSERT INTO product(id_store,sku,name) VALUES (c.store_id,c.sku_secondary,c.name_secondary)
        RETURNING id_product INTO v_secondary;

        v_notice := fn_create_supply(c.employee_id,c.store_id,c.warehouse_id,c.supplier,c.event_at::date,
            jsonb_build_array(jsonb_build_object('product_id',v_primary,'qty',c.expected_qty),
                              jsonb_build_object('product_id',v_secondary,'qty',c.secondary_qty)));
        PERFORM set_config('app.dataset_at', (c.event_at + interval '2 hours')::text, true);
        PERFORM fn_accept_supply(c.employee_id,v_notice,
            jsonb_build_array(jsonb_build_object('product_id',v_primary,'accepted_qty',c.primary_qty),
                              jsonb_build_object('product_id',v_secondary,'accepted_qty',c.secondary_qty)));

        PERFORM set_config('app.dataset_at', (c.event_at + interval '3 hours')::text, true);
        v_first := fn_create_request(c.employee_id,c.store_id,
            jsonb_build_array(jsonb_build_object('product_id',v_primary,'qty',c.primary_qty+c.first_gap)));
        PERFORM fn_validate_request(c.employee_id,v_first,true);

        PERFORM set_config('app.dataset_at', (c.event_at + interval '4 hours')::text, true);
        v_second := fn_create_request(c.employee_id,c.store_id,
            jsonb_build_array(jsonb_build_object('product_id',v_primary,'qty',c.second_order)));
        PERFORM fn_validate_request(c.employee_id,v_second,true);

        PERFORM set_config('app.dataset_at', (c.event_at + interval '5 hours')::text, true);
        v_order := jsonb_build_array(jsonb_build_object('product_id',v_secondary,'qty',c.secondary_order));
        IF c.multi_line THEN
            v_order := v_order || jsonb_build_array(jsonb_build_object('product_id',v_primary,'qty',2));
        END IF;
        v_extra := fn_create_request(c.employee_id,c.store_id,v_order);
        IF c.outcome <> 7 THEN
            PERFORM fn_validate_request(c.employee_id,v_extra,c.outcome <> 6,
                CASE WHEN c.outcome = 6 THEN 'Магазин отозвал черновик до подтверждения' END);
        END IF;

        PERFORM set_config('app.dataset_at', (c.event_at + interval '8 hours')::text, true);
        IF c.refill_qty > 0 THEN
            v_notice := fn_create_supply(c.employee_id,c.store_id,c.warehouse_id,c.supplier,c.event_at::date + 1,
                jsonb_build_array(jsonb_build_object('product_id',v_primary,'qty',c.refill_qty)));
            PERFORM set_config('app.dataset_at', (c.event_at + interval '10 hours')::text, true);
            PERFORM fn_accept_supply(c.employee_id,v_notice,
                jsonb_build_array(jsonb_build_object('product_id',v_primary,'accepted_qty',c.refill_qty)));
        END IF;

        PERFORM set_config('app.dataset_at', (c.event_at + interval '12 hours')::text, true);
        CASE c.outcome
            WHEN 4 THEN PERFORM fn_register_instruction(c.employee_id,v_first,'cancel');
            WHEN 5 THEN PERFORM fn_register_instruction(c.employee_id,v_first,'wait');
            WHEN 7 THEN PERFORM fn_register_instruction(c.employee_id,v_first,'wait');
            ELSE
                v_shipment := CASE WHEN c.outcome = 6 THEN
                    fn_create_shipment_manual(c.employee_id,c.destination_id,(
                        SELECT jsonb_agg(id_reservation ORDER BY id_reservation) FROM reservation WHERE id_request=v_first
                    ))
                ELSE fn_create_shipment(c.employee_id, (fn_register_instruction(
                    c.employee_id,v_first,'ship',c.destination_id)->>'instruction_id')::int) END;
                PERFORM set_config('app.dataset_at', (c.event_at + interval '13 hours')::text, true);
                IF c.outcome IN (0,1,6) THEN
                    PERFORM fn_shipment_collect(c.employee_id,v_shipment);
                ELSIF c.outcome = 3 THEN
                    PERFORM fn_shipment_cancel(c.employee_id,v_shipment);
                END IF;
                IF c.outcome IN (0,6) THEN
                    PERFORM set_config('app.dataset_at', (c.event_at + interval '15 hours')::text, true);
                    PERFORM fn_shipment_ship(c.employee_id,v_shipment);
                END IF;
        END CASE;

        PERFORM set_config('app.dataset_at', (c.event_at + interval '18 hours')::text, true);
        IF c.adjust_qty <> 0 THEN
            SELECT id_stock,qty INTO v_stock,v_qty FROM stock
            WHERE id_product=v_secondary AND id_warehouse=c.warehouse_id;
            PERFORM fn_adjust_stock(c.manager_id,v_stock,v_qty+c.adjust_qty,'Выборочная сверка складской ячейки');
        END IF;
        PERFORM fn_create_supply(c.employee_id,c.store_id,c.warehouse_id,c.supplier,
            CASE WHEN c.pending THEN p_as_of + 4 ELSE c.event_at::date + 2 END,
            jsonb_build_array(jsonb_build_object('product_id',v_secondary,'qty',c.secondary_qty+4)));
    END LOOP;
    PERFORM set_config('app.dataset_at', v_previous_time, true);
    PERFORM set_config('app.employee_id', v_previous_actor, true);
END $$;

-- Временная COPY-таблица находится у клиента. Защищённая функция принимает
-- только значения и не разыменовывает объекты из pg_temp вызывающего.
CREATE FUNCTION fn_supply_csv_errors(p_rows jsonb, p_staff_warehouse int) RETURNS jsonb
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
    WITH source AS (
        SELECT e.item, e.ordinal,
               CASE WHEN (e.item->>'line_no') ~ '^[1-9][0-9]{0,8}$'
                    THEN (e.item->>'line_no')::int ELSE e.ordinal::int + 1 END AS line_no
        FROM jsonb_array_elements(p_rows) WITH ORDINALITY AS e(item,ordinal)
    ), fields AS (
        SELECT source.*,
               btrim(item->>'reference') AS reference, btrim(item->>'store_inn') AS store_inn,
               btrim(item->>'warehouse_code') AS warehouse_code, btrim(item->>'supplier_name') AS supplier_name,
               btrim(item->>'expected_date') AS expected_date, btrim(item->>'sku') AS sku,
               btrim(item->>'expected_qty') AS expected_qty
        FROM source
    ), parsed AS (
        SELECT fields.*,
               CASE WHEN expected_qty ~ '^[0-9]{1,10}$' AND pg_input_is_valid(expected_qty, 'integer')
                    THEN expected_qty::int END AS quantity,
               CASE WHEN expected_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid(expected_date, 'date')
                    THEN expected_date::date END AS delivery_date,
               st.id_store, w.id_warehouse, p.id_product
        FROM fields LEFT JOIN store st ON st.inn = fields.store_inn
        LEFT JOIN warehouse w ON w.code = fields.warehouse_code
        LEFT JOIN product p ON p.id_store = st.id_store AND p.sku = fields.sku
    ), duplicates AS (
        SELECT store_inn,warehouse_code,reference,sku FROM parsed
        WHERE reference <> '' AND sku <> ''
        GROUP BY store_inn,warehouse_code,reference,sku HAVING count(*) > 1
    ), conflicting AS (
        SELECT store_inn,warehouse_code,reference FROM parsed WHERE reference <> ''
        GROUP BY store_inn,warehouse_code,reference HAVING count(DISTINCT (supplier_name,delivery_date)) > 1
    )
    SELECT COALESCE(jsonb_agg(jsonb_build_object('line',p.line_no,'reason',err.reason)
                              ORDER BY p.line_no,p.ordinal,err.reason), '[]'::jsonb)
    FROM parsed p
    CROSS JOIN LATERAL (VALUES
        (CASE WHEN jsonb_typeof(p.item) <> 'object' OR COALESCE(p.item->>'line_no','') !~ '^[1-9][0-9]{0,8}$'
            THEN 'Неверная структура строки' END),
        (CASE WHEN p.reference IS NULL OR char_length(p.reference) NOT BETWEEN 1 AND 64
            THEN 'reference: требуется от 1 до 64 символов' END),
        (CASE WHEN p.store_inn IS NULL OR char_length(p.store_inn) NOT BETWEEN 1 AND 12 OR p.id_store IS NULL
            THEN 'store_inn: магазин не найден или ИНН не заполнен' END),
        (CASE WHEN p.id_warehouse IS DISTINCT FROM p_staff_warehouse
            THEN 'warehouse_code: склад не найден или недоступен сотруднику' END),
        (CASE WHEN p.supplier_name IS NULL OR char_length(p.supplier_name) NOT BETWEEN 1 AND 150
            THEN 'supplier_name: требуется от 1 до 150 символов' END),
        (CASE WHEN p.delivery_date IS NULL THEN 'expected_date: требуется существующая дата ГГГГ-ММ-ДД' END),
        (CASE WHEN p.sku IS NULL OR char_length(p.sku) NOT BETWEEN 1 AND 50 OR p.id_product IS NULL
            THEN 'sku: товар не найден у указанного магазина или артикул пуст' END),
        (CASE WHEN p.quantity IS NULL OR p.quantity <= 0 THEN 'expected_qty: требуется положительное целое число' END),
        (CASE WHEN EXISTS (SELECT 1 FROM duplicates d WHERE (d.store_inn,d.warehouse_code,d.reference,d.sku)
                         = (p.store_inn,p.warehouse_code,p.reference,p.sku))
            THEN 'Артикул повторяется в одном уведомлении' END),
        (CASE WHEN EXISTS (SELECT 1 FROM conflicting c WHERE (c.store_inn,c.warehouse_code,c.reference)
                         = (p.store_inn,p.warehouse_code,p.reference))
            THEN 'В строках одного уведомления различаются поставщик или дата' END),
        (CASE WHEN p.id_warehouse = p_staff_warehouse AND EXISTS (
            SELECT 1 FROM supply_notice n WHERE (n.id_store,n.id_warehouse,n.external_reference)
                                             = (p.id_store,p.id_warehouse,p.reference))
            THEN 'Уведомление с таким reference уже загружено для этого магазина и склада' END)
    ) err(reason)
    WHERE err.reason IS NOT NULL;
$$;

CREATE FUNCTION warehouse_import_supplies(p_rows jsonb, p_dry_run boolean) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee%ROWTYPE; v_errors jsonb; v_lines int; v_docs int := 0; v_notice int; d record;
BEGIN
    SELECT e0.* INTO e FROM employee e0 JOIN warehouse_current_staff() s USING (id_employee);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Импорт доступен активному сотруднику склада' USING ERRCODE = '42501';
    END IF;
    IF p_dry_run IS NULL OR jsonb_typeof(p_rows) IS DISTINCT FROM 'array' OR p_rows = '[]'::jsonb THEN
        RAISE EXCEPTION 'Импорт требует непустого массива строк и признака предварительной проверки';
    END IF;
    v_lines := jsonb_array_length(p_rows);
    v_errors := fn_supply_csv_errors(p_rows,e.id_warehouse);
    IF v_errors <> '[]'::jsonb THEN
        RETURN jsonb_build_object('lines',v_lines,'documents',0,'loaded',false,'errors',v_errors);
    END IF;
    SELECT count(*) INTO v_docs FROM (
        SELECT DISTINCT btrim(x.store_inn),btrim(x.warehouse_code),btrim(x.reference)
        FROM jsonb_to_recordset(p_rows) AS x(store_inn text,warehouse_code text,reference text)
    ) docs;
    IF p_dry_run THEN
        RETURN jsonb_build_object('lines',v_lines,'documents',v_docs,'loaded',false,'errors',v_errors);
    END IF;

    e := warehouse_require_staff();
    v_errors := fn_supply_csv_errors(p_rows,e.id_warehouse);
    IF v_errors <> '[]'::jsonb THEN
        RETURN jsonb_build_object('lines',v_lines,'documents',0,'loaded',false,'errors',v_errors);
    END IF;
    FOR d IN
        SELECT st.id_store,btrim(x.reference) AS reference,btrim(x.supplier_name) AS supplier_name,
               btrim(x.expected_date)::date AS expected_date,min(x.line_no) AS first_line,
               jsonb_agg(jsonb_build_object('product_id',p.id_product,'qty',btrim(x.expected_qty)::int)
                         ORDER BY p.id_product) AS items
        FROM jsonb_to_recordset(p_rows) AS x(line_no int, reference text, store_inn text, warehouse_code text,
                                           supplier_name text, expected_date text, sku text, expected_qty text)
        JOIN store st ON st.inn=btrim(x.store_inn)
        JOIN product p ON p.id_store=st.id_store AND p.sku=btrim(x.sku)
        GROUP BY st.id_store,btrim(x.reference),btrim(x.supplier_name),btrim(x.expected_date)::date
        ORDER BY min(x.line_no)
    LOOP
        BEGIN
            v_notice := fn_create_supply(e.id_employee,d.id_store,e.id_warehouse,d.supplier_name,d.expected_date,d.items);
            UPDATE supply_notice SET external_reference=d.reference WHERE id_notice=v_notice;
        EXCEPTION WHEN check_violation OR unique_violation OR foreign_key_violation OR raise_exception THEN
            RAISE EXCEPTION 'Строка %, уведомление %: %', d.first_line, d.reference, SQLERRM USING ERRCODE = SQLSTATE;
        END;
    END LOOP;
    RETURN jsonb_build_object('lines',v_lines,'documents',v_docs,'loaded',true,'errors','[]'::jsonb);
END $$;

ALTER FUNCTION fn_warehouse_event_time() OWNER TO warehouse_owner;
ALTER FUNCTION trg_dataset_supply_time() OWNER TO warehouse_owner;
ALTER FUNCTION trg_dataset_shipment_time() OWNER TO warehouse_owner;
ALTER FUNCTION fn_dataset_run_batch(jsonb,date) OWNER TO warehouse_owner;
ALTER FUNCTION fn_supply_csv_errors(jsonb,int) OWNER TO warehouse_owner;
ALTER FUNCTION warehouse_import_supplies(jsonb,boolean) OWNER TO warehouse_owner;

DO $$ BEGIN
    EXECUTE format('ALTER FUNCTION warehouse_import_supplies(jsonb,boolean)
                    SET search_path TO pg_catalog,%I,pg_temp', current_schema());
END $$;

REVOKE EXECUTE ON FUNCTION fn_warehouse_event_time(), trg_dataset_supply_time(), trg_dataset_shipment_time(),
    fn_dataset_run_batch(jsonb,date), fn_supply_csv_errors(jsonb,int), warehouse_import_supplies(jsonb,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION warehouse_import_supplies(jsonb,boolean) TO warehouse_employee;
