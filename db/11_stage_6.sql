-- Справочники меняются через точечные операции, без прав записи на таблицы.
CREATE FUNCTION warehouse_save_reference(p_kind text, p_id int, p_data jsonb)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
    e employee := warehouse_require_staff(true);
    v_name text := nullif(btrim(p_data->>'name'), '');
    v_address text := nullif(btrim(p_data->>'address'), '');
    v_id int;
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    CASE p_kind
    WHEN 'store' THEN
        IF (p_data->>'inn') IS NULL OR (p_data->>'inn') !~ '^([0-9]{10}|[0-9]{12})$'
            OR (p_data->>'email') IS NULL OR (p_data->>'email') !~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'
        THEN
            RAISE EXCEPTION 'Проверьте ИНН и электронную почту' USING ERRCODE = '22023';
        END IF;
        IF p_id IS NULL THEN
            INSERT INTO store(name,inn,email,phone,min_ship_qty,ship_deadline_h)
            VALUES (v_name, p_data->>'inn', p_data->>'email', nullif(btrim(p_data->>'phone'),''),
                    (p_data->>'min_ship_qty')::int, (p_data->>'ship_deadline_h')::int)
            RETURNING id_store INTO v_id;
        ELSE
            UPDATE store SET name=v_name, inn=p_data->>'inn', email=p_data->>'email',
                phone=nullif(btrim(p_data->>'phone'),''), min_ship_qty=(p_data->>'min_ship_qty')::int,
                ship_deadline_h=(p_data->>'ship_deadline_h')::int
            WHERE id_store=p_id RETURNING id_store INTO v_id;
        END IF;
    WHEN 'product' THEN
        IF p_id IS NULL THEN
            INSERT INTO product(id_store,sku,name,unit)
            VALUES ((p_data->>'id_store')::int, nullif(btrim(p_data->>'sku'),''), v_name,
                    nullif(btrim(p_data->>'unit'),''))
            RETURNING id_product INTO v_id;
        ELSE
            UPDATE product SET sku=nullif(btrim(p_data->>'sku'),''), name=v_name,
                unit=nullif(btrim(p_data->>'unit'),'')
            WHERE id_product=p_id RETURNING id_product INTO v_id;
        END IF;
    WHEN 'destination' THEN
        IF p_id IS NULL THEN
            INSERT INTO destination(dest_type,name,address) VALUES (p_data->>'dest_type', v_name, v_address)
            RETURNING id_destination INTO v_id;
        ELSE
            UPDATE destination SET dest_type=p_data->>'dest_type', name=v_name, address=v_address
            WHERE id_destination=p_id RETURNING id_destination INTO v_id;
        END IF;
    WHEN 'warehouse' THEN
        IF p_id IS NULL THEN
            INSERT INTO warehouse(code,name,address) VALUES (nullif(btrim(p_data->>'code'),''), v_name, v_address)
            RETURNING id_warehouse INTO v_id;
        ELSE
            PERFORM warehouse_check_scope(p_id,e.id_warehouse);
            UPDATE warehouse SET code=nullif(btrim(p_data->>'code'),''), name=v_name, address=v_address
            WHERE id_warehouse=p_id RETURNING id_warehouse INTO v_id;
        END IF;
    WHEN 'employee' THEN
        IF p_id IS NULL THEN
            INSERT INTO employee(id_warehouse,full_name,role) VALUES (e.id_warehouse, v_name, 'employee')
            RETURNING id_employee INTO v_id;
        ELSE
            IF NOT EXISTS (
                SELECT 1 FROM employee WHERE id_employee=p_id AND id_warehouse=e.id_warehouse
                    AND (role='employee' OR id_employee=e.id_employee)
            ) THEN
                RAISE EXCEPTION 'Сотрудник недоступен для редактирования' USING ERRCODE = '42501';
            END IF;
            UPDATE employee SET full_name=v_name WHERE id_employee=p_id RETURNING id_employee INTO v_id;
        END IF;
    ELSE
        RAISE EXCEPTION 'Неизвестный справочник' USING ERRCODE = '22023';
    END CASE;
    IF v_id IS NULL THEN RAISE EXCEPTION 'Запись не найдена' USING ERRCODE = 'P0002'; END IF;
    RETURN v_id;
END $$;

CREATE FUNCTION warehouse_set_employee_active(p_id int, p_active boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    UPDATE employee SET is_active=p_active
    WHERE id_employee=p_id AND id_warehouse=e.id_warehouse AND role='employee';
    IF NOT FOUND THEN RAISE EXCEPTION 'Сотрудник недоступен' USING ERRCODE = '42501'; END IF;
END $$;

CREATE FUNCTION warehouse_remove_destination(p_id int)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    DELETE FROM destination WHERE id_destination=p_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Пункт назначения не найден' USING ERRCODE = 'P0002'; END IF;
END $$;

-- Позиции черновика заменяются целиком только в рамках транзакции.
CREATE FUNCTION warehouse_edit_draft(p_kind text, p_id int, p_supplier text, p_expected date, p_items jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
    e employee := warehouse_require_staff();
    n supply_notice;
    q request;
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    IF p_items IS NULL OR jsonb_typeof(p_items) <> 'array' THEN
        RAISE EXCEPTION 'Укажите позиции документа' USING ERRCODE = '22023';
    END IF;
    IF jsonb_array_length(p_items) = 0 THEN
        RAISE EXCEPTION 'Укажите позиции документа' USING ERRCODE = '22023';
    END IF;
    CASE p_kind
    WHEN 'supply' THEN
        SELECT * INTO n FROM supply_notice WHERE id_notice=p_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Поставка не найдена' USING ERRCODE = 'P0002'; END IF;
        PERFORM warehouse_check_scope(n.id_warehouse,e.id_warehouse);
        IF n.status <> 'Пришло' OR n.external_reference IS NOT NULL THEN
            RAISE EXCEPTION 'Поставка недоступна для редактирования' USING ERRCODE = '55000';
        END IF;
        UPDATE supply_notice SET supplier_name=nullif(btrim(p_supplier),''), expected_date=p_expected
        WHERE id_notice=p_id;
        DELETE FROM supply_item WHERE id_notice=p_id;
        INSERT INTO supply_item(id_notice,id_product,expected_qty)
        SELECT p_id, i.product_id, i.qty FROM jsonb_to_recordset(p_items) AS i(product_id int, qty int);
    WHEN 'request' THEN
        SELECT * INTO q FROM request WHERE id_request=p_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Запрос не найден' USING ERRCODE = 'P0002'; END IF;
        PERFORM warehouse_check_scope(q.id_warehouse,e.id_warehouse);
        IF NOT fn_request_lines_editable(p_id) THEN
            RAISE EXCEPTION 'Запрос недоступен для редактирования' USING ERRCODE = '55000';
        END IF;
        DELETE FROM request_item WHERE id_request=p_id;
        INSERT INTO request_item(id_request,id_product,ordered_qty)
        SELECT p_id, i.product_id, i.qty FROM jsonb_to_recordset(p_items) AS i(product_id int, qty int);
    ELSE
        RAISE EXCEPTION 'Неизвестный вид документа' USING ERRCODE = '22023';
    END CASE;
END $$;

DO $$
DECLARE
    v_schema name := current_schema();
    v_function text;
BEGIN
    FOREACH v_function IN ARRAY ARRAY[
        'warehouse_save_reference(text,int,jsonb)', 'warehouse_set_employee_active(int,boolean)',
        'warehouse_remove_destination(int)', 'warehouse_edit_draft(text,int,text,date,jsonb)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %s OWNER TO warehouse_owner', v_function);
        EXECUTE format('ALTER FUNCTION %s SET search_path TO pg_catalog,%I,pg_temp', v_function, v_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', v_function);
    END LOOP;
END $$;

GRANT EXECUTE ON FUNCTION warehouse_save_reference(text,int,jsonb), warehouse_set_employee_active(int,boolean),
    warehouse_remove_destination(int) TO warehouse_manager;
GRANT EXECUTE ON FUNCTION warehouse_edit_draft(text,int,text,date,jsonb) TO warehouse_employee;
