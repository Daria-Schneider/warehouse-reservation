-- Схема склада является доверенной для функций SECURITY DEFINER.
DO $$ BEGIN
    EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app',
                   current_schema());
END $$;
SELECT set_config('search_path', format('%I, pg_catalog, pg_temp', current_schema()), true);

CREATE TABLE warehouse_auth_account (
    id_employee int PRIMARY KEY REFERENCES employee(id_employee),
    login text NOT NULL UNIQUE CHECK (login ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'),
    password_hash text NOT NULL,
    failed_attempts int NOT NULL DEFAULT 0 CHECK (failed_attempts BETWEEN 0 AND 10),
    locked_until timestamptz
);

CREATE TABLE warehouse_web_session (
    token_digest bytea PRIMARY KEY CHECK (octet_length(token_digest) = 32),
    id_employee int NOT NULL REFERENCES employee(id_employee) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE INDEX ix_web_session_employee ON warehouse_web_session(id_employee);

-- PostgreSQL аутентифицирует LOGIN до обращения к этому соответствию.
CREATE TABLE warehouse_db_principal (
    login_role regrole PRIMARY KEY,
    id_employee int REFERENCES employee(id_employee),
    id_store int REFERENCES store(id_store),
    CHECK ((id_employee IS NULL) <> (id_store IS NULL))
);

CREATE FUNCTION warehouse_token_digest(p_token text) RETURNS bytea
LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
    SELECT CASE WHEN p_token ~ '^[0-9a-f]{64}$' THEN sha256(convert_to(p_token, 'UTF8')) END;
$$;

CREATE FUNCTION warehouse_set_password(p_employee int, p_login text, p_password text) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    IF p_password IS NULL OR char_length(p_password) < 12 OR octet_length(p_password) > 72 THEN
        RAISE EXCEPTION 'Пароль должен содержать не менее 12 символов и не более 72 байт UTF-8';
    END IF;
    INSERT INTO warehouse_auth_account(id_employee, login, password_hash)
    VALUES (p_employee, lower(btrim(p_login)), warehouse_crypto.crypt(p_password, warehouse_crypto.gen_salt('bf', 12)))
    ON CONFLICT (id_employee) DO UPDATE SET login=EXCLUDED.login, password_hash=EXCLUDED.password_hash,
        failed_attempts=0, locked_until=NULL;
    DELETE FROM warehouse_web_session WHERE id_employee = p_employee;
END $$;

CREATE FUNCTION warehouse_login(p_login text, p_password text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE a warehouse_auth_account%ROWTYPE; v_token text; v_match boolean; v_attempts int;
BEGIN
    IF session_user <> 'warehouse_app' OR p_login IS NULL OR p_password IS NULL
       OR char_length(p_login) > 64 OR octet_length(p_password) > 72 THEN
        RETURN NULL;
    END IF;
    SELECT a0.* INTO a FROM warehouse_auth_account a0 JOIN employee e USING (id_employee)
    WHERE a0.login = lower(btrim(p_login)) AND e.is_active FOR UPDATE OF a0 FOR SHARE OF e;
    -- Соль-заглушка нужна для сопоставимого вычисления у неизвестного логина.
    v_match := warehouse_crypto.crypt(p_password, COALESCE(a.password_hash, '$2a$12$......................'))
               = a.password_hash;
    IF a.id_employee IS NULL OR a.locked_until > statement_timestamp() THEN RETURN NULL; END IF;
    IF v_match IS DISTINCT FROM true THEN
        v_attempts := CASE WHEN a.locked_until IS NULL THEN a.failed_attempts + 1 ELSE 1 END;
        UPDATE warehouse_auth_account SET failed_attempts = v_attempts,
            locked_until = CASE WHEN v_attempts >= 10 THEN statement_timestamp() + interval '1 minute' END
        WHERE id_employee = a.id_employee;
        RETURN NULL;
    END IF;
    UPDATE warehouse_auth_account SET failed_attempts = 0, locked_until = NULL WHERE id_employee = a.id_employee;
    DELETE FROM warehouse_web_session WHERE id_employee = a.id_employee AND expires_at <= statement_timestamp();
    v_token := replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
    INSERT INTO warehouse_web_session(token_digest, id_employee, expires_at)
    VALUES (warehouse_token_digest(v_token), a.id_employee, statement_timestamp() + interval '8 hours');
    RETURN v_token;
END $$;

CREATE FUNCTION warehouse_logout() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
BEGIN
    IF session_user = 'warehouse_app' THEN
        DELETE FROM warehouse_web_session
        WHERE token_digest = warehouse_token_digest(current_setting('app.session_token', true));
    END IF;
END $$;

CREATE FUNCTION trg_revoke_inactive_sessions() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    DELETE FROM warehouse_web_session WHERE id_employee = NEW.id_employee;
    RETURN NULL;
END $$;
CREATE TRIGGER trg_revoke_inactive_sessions AFTER UPDATE OF is_active ON employee
    FOR EACH ROW WHEN (OLD.is_active AND NOT NEW.is_active) EXECUTE FUNCTION trg_revoke_inactive_sessions();

CREATE FUNCTION warehouse_current_staff()
RETURNS TABLE(id_employee int, id_warehouse int, full_name varchar, role varchar, warehouse_name varchar)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
    SELECT e.id_employee, e.id_warehouse, e.full_name, e.role, w.name
    FROM employee e JOIN warehouse w USING (id_warehouse)
    WHERE e.is_active AND e.id_employee = CASE WHEN session_user = 'warehouse_app' THEN (
        SELECT s.id_employee FROM warehouse_web_session s
        WHERE s.token_digest = warehouse_token_digest(current_setting('app.session_token', true))
          AND s.expires_at > statement_timestamp()
    ) ELSE (
        SELECT p.id_employee FROM warehouse_db_principal p
        WHERE p.login_role = session_user::regrole AND pg_has_role(session_user, 'warehouse_employee', 'MEMBER')
    ) END;
$$;

CREATE FUNCTION warehouse_current_warehouse() RETURNS int
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
    SELECT id_warehouse FROM warehouse_current_staff();
$$;

CREATE OR REPLACE FUNCTION fn_current_store() RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
    SELECT p.id_store FROM warehouse_db_principal p
    WHERE p.login_role = session_user::regrole AND pg_has_role(session_user, 'store_app', 'MEMBER');
$$;

ALTER TABLE request ADD COLUMN id_warehouse int REFERENCES warehouse(id_warehouse);
-- Исторические назначения выводятся из резерва, проверяющего или аудита создания.
ALTER TABLE request DISABLE TRIGGER USER;
UPDATE request q SET id_warehouse = COALESCE(
    (SELECT min(s.id_warehouse) FROM reservation r JOIN stock s USING (id_stock) WHERE r.id_request = q.id_request),
    (SELECT e.id_warehouse FROM employee e WHERE e.id_employee = q.id_employee),
    (SELECT e.id_warehouse FROM audit_log a JOIN employee e ON e.id_employee=a.changed_by
     WHERE a.table_name='request' AND a.row_id=q.id_request::text AND a.operation='INSERT'
     ORDER BY a.id_audit LIMIT 1))
WHERE q.req_type = 'pick';
UPDATE request i SET id_warehouse = q.id_warehouse FROM request q WHERE i.id_parent_request = q.id_request;
ALTER TABLE request ENABLE TRIGGER USER;

CREATE FUNCTION trg_request_warehouse_scope() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE v_warehouse int;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.id_warehouse IS NOT NULL AND NEW.id_warehouse IS DISTINCT FROM OLD.id_warehouse THEN
            RAISE EXCEPTION 'Склад назначенного запроса нельзя менять';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.req_type = 'pick' THEN
        SELECT id_warehouse INTO v_warehouse FROM employee
        WHERE id_employee = NULLIF(current_setting('app.employee_id', true),'')::int;
        NEW.id_warehouse := COALESCE(NEW.id_warehouse, v_warehouse);
    ELSE
        SELECT id_warehouse INTO NEW.id_warehouse FROM request WHERE id_request = NEW.id_parent_request;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_request_warehouse_scope BEFORE INSERT OR UPDATE ON request
    FOR EACH ROW EXECUTE FUNCTION trg_request_warehouse_scope();

-- Доступ к справочникам магазина ограничен его собственной строкой.
ALTER TABLE store ENABLE ROW LEVEL SECURITY;
CREATE POLICY p_store_own ON store FOR SELECT TO store_app USING (id_store = fn_current_store());

ALTER TABLE warehouse ENABLE ROW LEVEL SECURITY;
ALTER TABLE employee ENABLE ROW LEVEL SECURITY;
ALTER TABLE destination ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_staff_warehouse ON warehouse FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_employee ON employee FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_destination ON destination FOR SELECT TO warehouse_employee
    USING ((SELECT warehouse_current_warehouse()) IS NOT NULL);
CREATE POLICY p_staff_store ON store FOR SELECT TO warehouse_employee
    USING ((SELECT warehouse_current_warehouse()) IS NOT NULL);
CREATE POLICY p_staff_product ON product FOR SELECT TO warehouse_employee
    USING ((SELECT warehouse_current_warehouse()) IS NOT NULL);

CREATE POLICY p_staff_supply ON supply_notice FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_supply_item ON supply_item FOR SELECT TO warehouse_employee
    USING (EXISTS (SELECT 1 FROM supply_notice n WHERE n.id_notice = supply_item.id_notice));
CREATE POLICY p_staff_request ON request FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_request_item ON request_item FOR SELECT TO warehouse_employee
    USING (EXISTS (SELECT 1 FROM request q WHERE q.id_request = request_item.id_request));
CREATE POLICY p_staff_stock ON stock FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_reservation ON reservation FOR SELECT TO warehouse_employee USING (
    EXISTS (SELECT 1 FROM stock s WHERE s.id_stock = reservation.id_stock)
    AND EXISTS (SELECT 1 FROM request q WHERE q.id_request = reservation.id_request)
);
CREATE POLICY p_staff_shipment ON shipment FOR SELECT TO warehouse_employee
    USING (id_warehouse = (SELECT warehouse_current_warehouse()));
CREATE POLICY p_staff_shipment_item ON shipment_item FOR SELECT TO warehouse_employee
    USING (EXISTS (SELECT 1 FROM shipment sh WHERE sh.id_shipment = shipment_item.id_shipment));
CREATE POLICY p_staff_report ON report FOR SELECT TO warehouse_employee USING (
    EXISTS (SELECT 1 FROM request q WHERE q.id_request = report.id_request)
    OR EXISTS (SELECT 1 FROM supply_notice n WHERE n.id_notice = report.id_notice)
    OR (report.id_request IS NULL AND report.id_notice IS NULL AND EXISTS (
        SELECT 1 FROM shipment sh WHERE sh.id_shipment::text = report.content->>'shipment_id'
    ))
);
CREATE POLICY p_staff_operation ON stock_operation FOR SELECT TO warehouse_employee
    USING (EXISTS (SELECT 1 FROM stock s WHERE s.id_stock = stock_operation.id_stock));
CREATE POLICY p_staff_audit ON audit_log FOR SELECT TO warehouse_employee
    USING (EXISTS (SELECT 1 FROM employee e WHERE e.id_employee = audit_log.changed_by));

ALTER VIEW stock_available SET (security_invoker = true);
ALTER VIEW v_reservation_state SET (security_invoker = true);
ALTER VIEW v_ship_tasks SET (security_invoker = true);
ALTER VIEW v_overdue_reservations SET (security_invoker = true);
ALTER VIEW v_stock_reconciliation SET (security_invoker = true);

-- Публичные складские операции получают исполнителя из подтверждённого контекста.
CREATE FUNCTION warehouse_require_staff(p_manager boolean DEFAULT false) RETURNS employee
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE e employee%ROWTYPE;
BEGIN
    PERFORM fn_lock_warehouse_write();
    SELECT e0.* INTO e FROM employee e0 JOIN warehouse_current_staff() s USING (id_employee);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Требуется активная учётная запись сотрудника' USING ERRCODE = '42501';
    END IF;
    IF p_manager AND (e.role <> 'manager' OR NOT pg_has_role(session_user, 'warehouse_manager', 'MEMBER')) THEN
        RAISE EXCEPTION 'Операция доступна только менеджеру' USING ERRCODE = '42501';
    END IF;
    RETURN e;
END $$;

CREATE FUNCTION warehouse_check_scope(p_target int, p_warehouse int) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    IF p_target IS DISTINCT FROM p_warehouse THEN
        RAISE EXCEPTION 'Документ или остаток недоступен на вашем складе' USING ERRCODE = '42501';
    END IF;
END $$;

CREATE FUNCTION warehouse_create_supply(p_store int, p_warehouse int, p_supplier text, p_date date, p_items jsonb)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope(p_warehouse, e.id_warehouse);
    RETURN fn_create_supply(e.id_employee, p_store, p_warehouse, p_supplier, p_date, p_items);
END $$;

CREATE FUNCTION warehouse_accept_supply(p_notice int, p_items jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM supply_notice WHERE id_notice=p_notice), e.id_warehouse);
    RETURN fn_accept_supply(e.id_employee, p_notice, p_items);
END $$;

CREATE FUNCTION warehouse_create_request(p_store int, p_items jsonb) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    RETURN fn_create_request(e.id_employee, p_store, p_items);
END $$;

CREATE FUNCTION warehouse_validate_request(p_request int, p_approve boolean, p_reason text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM request WHERE id_request=p_request), e.id_warehouse);
    RETURN fn_validate_request(e.id_employee, p_request, p_approve, p_reason);
END $$;

CREATE FUNCTION warehouse_register_instruction(p_request int, p_action text, p_destination int) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM request WHERE id_request=p_request), e.id_warehouse);
    RETURN fn_register_instruction(e.id_employee, p_request, p_action, p_destination);
END $$;

CREATE FUNCTION warehouse_create_shipment(p_instruction int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM request WHERE id_request=p_instruction), e.id_warehouse);
    RETURN fn_create_shipment(e.id_employee, p_instruction);
END $$;

CREATE FUNCTION warehouse_create_shipment_manual(p_destination int, p_reservations jsonb) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    IF jsonb_typeof(p_reservations) = 'array' AND EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(p_reservations) AS candidate(id)
        LEFT JOIN reservation r ON r.id_reservation = candidate.id::int
        LEFT JOIN stock s ON s.id_stock = r.id_stock
        LEFT JOIN request q ON q.id_request = r.id_request
        WHERE s.id_warehouse IS DISTINCT FROM e.id_warehouse OR q.id_warehouse IS DISTINCT FROM e.id_warehouse
    ) THEN
        RAISE EXCEPTION 'Резерв недоступен на вашем складе' USING ERRCODE = '42501';
    END IF;
    RETURN fn_create_shipment_manual(e.id_employee, p_destination, p_reservations);
END $$;

CREATE FUNCTION warehouse_shipment_action(p_shipment int, p_action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff();
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM shipment WHERE id_shipment=p_shipment), e.id_warehouse);
    CASE p_action
        WHEN 'collect' THEN PERFORM fn_shipment_collect(e.id_employee, p_shipment);
        WHEN 'ship' THEN PERFORM fn_shipment_ship(e.id_employee, p_shipment);
        WHEN 'cancel' THEN PERFORM fn_shipment_cancel(e.id_employee, p_shipment);
        ELSE RAISE EXCEPTION 'Неизвестное действие с накладной';
    END CASE;
END $$;

CREATE FUNCTION warehouse_adjust_stock(p_stock int, p_qty int, p_reason text) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM warehouse_check_scope((SELECT id_warehouse FROM stock WHERE id_stock=p_stock), e.id_warehouse);
    RETURN fn_adjust_stock(e.id_employee, p_stock, p_qty, p_reason);
END $$;

CREATE FUNCTION warehouse_expire_supplies() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true); r record; v_count int := 0;
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    FOR r IN UPDATE supply_notice SET status='Просрочено'
             WHERE id_warehouse=e.id_warehouse AND status='Пришло' AND expected_date < current_date
             RETURNING id_notice,id_store LOOP
        PERFORM fn_make_report(r.id_store, 'supply_overdue', NULL, r.id_notice,
                              jsonb_build_object('notice_id', r.id_notice));
        v_count := v_count + 1;
    END LOOP;
    RETURN v_count;
END $$;

CREATE FUNCTION warehouse_add_store(p_name text, p_inn text, p_email text, p_phone text, p_min int, p_deadline int)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    INSERT INTO store(name,inn,email,phone,min_ship_qty,ship_deadline_h)
    VALUES (p_name,p_inn,p_email,p_phone,p_min,p_deadline);
END $$;

CREATE FUNCTION warehouse_add_product(p_store int, p_sku text, p_name text, p_unit text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    INSERT INTO product(id_store,sku,name,unit) VALUES (p_store,p_sku,p_name,p_unit);
END $$;

CREATE FUNCTION warehouse_add_destination(p_type text, p_name text, p_address text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE e employee := warehouse_require_staff(true);
BEGIN
    PERFORM fn_set_actor(e.id_employee);
    INSERT INTO destination(dest_type,name,address) VALUES (p_type,p_name,p_address);
END $$;

-- К моменту COMMIT функция операции уже вернулась под ограниченную роль.
-- Отложенные проверки читают полные данные от имени владельца, без доступного
-- внешнему вызывающему EXECUTE и с тем же фиксированным путём поиска.
ALTER FUNCTION trg_stock_matches_journal() SECURITY DEFINER;
ALTER FUNCTION trg_assert_supply_postings() SECURITY DEFINER;
ALTER FUNCTION trg_assert_request_reservations() SECURITY DEFINER;
ALTER FUNCTION trg_assert_shipment_contents() SECURITY DEFINER;
ALTER FUNCTION trg_assert_reservation_shipments() SECURITY DEFINER;
ALTER FUNCTION trg_check_shipment_threshold() SECURITY DEFINER;
ALTER FUNCTION trg_check_shipment_threshold_after_delete() SECURITY DEFINER;

-- Снять унаследованные ACL и передать только текущую схему владельцу без LOGIN.
DO $$
DECLARE v_schema name := current_schema(); obj record;
BEGIN
    EXECUTE format('ALTER SCHEMA %I OWNER TO warehouse_owner', v_schema);
    EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app', v_schema);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app', v_schema);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app', v_schema);
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app', v_schema);
    FOR obj IN SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname=v_schema AND c.relkind IN ('r','v') AND c.relowner <> 'warehouse_owner'::regrole LOOP
        EXECUTE format('ALTER %s %I.%I OWNER TO warehouse_owner',
                       CASE WHEN obj.relkind='v' THEN 'VIEW' ELSE 'TABLE' END, v_schema, obj.relname);
    END LOOP;
    FOR obj IN SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args, p.proowner
               FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
               WHERE n.nspname=v_schema LOOP
        IF obj.proowner <> 'warehouse_owner'::regrole THEN
            EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO warehouse_owner', v_schema, obj.proname, obj.args);
        END IF;
        -- Также закрепляем путь функций ядра, вызываемых из SECURITY DEFINER.
        EXECUTE format('ALTER FUNCTION %I.%I(%s) SET search_path TO pg_catalog,%I,pg_temp',
                       v_schema, obj.proname, obj.args, v_schema);
    END LOOP;
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO warehouse_employee, store_app', v_schema);
END $$;

GRANT SELECT ON warehouse, employee, store, product, destination, stock, supply_notice, supply_item,
                request, request_item, reservation, shipment, shipment_item, report, stock_operation, audit_log,
                stock_available, v_reservation_state, v_ship_tasks, v_overdue_reservations, v_stock_reconciliation
    TO warehouse_employee;
GRANT SELECT ON store, product, stock, supply_notice, supply_item, request, request_item, reservation,
                shipment, shipment_item, report, stock_operation, stock_available, v_reservation_state
    TO store_app;

GRANT EXECUTE ON FUNCTION fn_current_store() TO store_app;
GRANT EXECUTE ON FUNCTION warehouse_login(text,text), warehouse_logout() TO warehouse_app;
GRANT EXECUTE ON FUNCTION warehouse_current_staff(), warehouse_current_warehouse(),
    fn_ship_condition(int), fn_dispatch_allowed(bigint,int,boolean), fn_shipment_candidates(int),
    warehouse_create_supply(int,int,text,date,jsonb), warehouse_accept_supply(int,jsonb),
    warehouse_create_request(int,jsonb), warehouse_validate_request(int,boolean,text),
    warehouse_register_instruction(int,text,int), warehouse_create_shipment(int),
    warehouse_create_shipment_manual(int,jsonb), warehouse_shipment_action(int,text)
    TO warehouse_employee;
GRANT EXECUTE ON FUNCTION warehouse_adjust_stock(int,int,text), warehouse_expire_supplies(),
    warehouse_add_store(text,text,text,text,int,int), warehouse_add_product(int,text,text,text),
    warehouse_add_destination(text,text,text)
    TO warehouse_manager;
