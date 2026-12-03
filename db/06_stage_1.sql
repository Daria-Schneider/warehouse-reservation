-- Обновление существующей схемы. Все изменения применяются одной транзакцией.

-- Порядок записи общий для функций и прямых DML-команд: сначала блокировка
-- записи склада (на схему), затем блокировки документов, остатков и резервов.
CREATE TABLE warehouse_write_guard (
    singleton boolean PRIMARY KEY CHECK (singleton),
    writer_xid xid8 NOT NULL
);
INSERT INTO warehouse_write_guard(singleton, writer_xid) VALUES (true, pg_current_xact_id());

CREATE FUNCTION fn_lock_warehouse_write() RETURNS void LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE v_xid xid8 := pg_current_xact_id();
BEGIN
    -- Версия строки меняется один раз за транзакцию. Старый снимок
    -- REPEATABLE READ получит 40001 при попытке изменить обновлённую строку.
    UPDATE warehouse_write_guard SET writer_xid = v_xid
    WHERE singleton AND writer_xid IS DISTINCT FROM v_xid;
END $$;

CREATE FUNCTION trg_lock_warehouse_write() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM fn_lock_warehouse_write();
    RETURN NULL;
END $$;

DO $$
DECLARE v_table name;
BEGIN
    FOREACH v_table IN ARRAY ARRAY[
        'warehouse', 'store', 'employee', 'product', 'destination', 'stock',
        'supply_notice', 'supply_item', 'request', 'request_item', 'reservation',
        'shipment', 'shipment_item', 'report', 'stock_operation', 'audit_log', 'status_transition'
    ] LOOP
        EXECUTE format('CREATE TRIGGER trg_warehouse_writer BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE
                        ON %I FOR EACH STATEMENT EXECUTE FUNCTION trg_lock_warehouse_write()', v_table);
    END LOOP;
END $$;

ALTER TABLE shipment ADD COLUMN id_warehouse int REFERENCES warehouse(id_warehouse);
ALTER TABLE shipment DISABLE TRIGGER trg_shipment_status;
ALTER TABLE shipment DISABLE TRIGGER trg_audit_shipment;
UPDATE shipment sh SET id_warehouse = COALESCE(
    (SELECT min(s.id_warehouse) FROM shipment_item si
     JOIN reservation r USING (id_reservation) JOIN stock s USING (id_stock)
     WHERE si.id_shipment = sh.id_shipment),
    (SELECT e.id_warehouse FROM employee e WHERE e.id_employee = sh.id_employee));
ALTER TABLE shipment ENABLE TRIGGER trg_shipment_status;
ALTER TABLE shipment ENABLE TRIGGER trg_audit_shipment;
ALTER TABLE shipment ALTER COLUMN id_warehouse SET NOT NULL;
ALTER TABLE shipment ADD CONSTRAINT ck_shipment_shipped_at
    CHECK ((status = 'Отгружена') = (shipped_at IS NOT NULL));

ALTER TABLE supply_notice ADD CONSTRAINT ck_supply_accepted_at
    CHECK ((status = 'Выполнено') = (accepted_at IS NOT NULL)
           AND (status <> 'Выполнено' OR id_employee IS NOT NULL));

ALTER TABLE reservation ADD CONSTRAINT ck_reservation_shipped_quantity
    CHECK ((status = 'Отгружено' AND shipped_qty > 0 AND shipped_qty = reserved_qty)
           OR (status <> 'Отгружено' AND shipped_qty = 0));

ALTER TABLE shipment_item ADD COLUMN is_active boolean;
DROP TRIGGER trg_shipment_item_guard ON shipment_item;
UPDATE shipment_item si SET is_active = sh.status IN ('Сформирована','Собрана')
FROM shipment sh WHERE sh.id_shipment = si.id_shipment;
ALTER TABLE shipment_item ALTER COLUMN is_active SET NOT NULL;
CREATE UNIQUE INDEX uq_shipment_item_active_reservation
    ON shipment_item (id_reservation) WHERE is_active;

CREATE FUNCTION fn_assert_stock_consistency(p_stock int) RETURNS void LANGUAGE plpgsql AS $$
DECLARE s stock%ROWTYPE; v_qty bigint; v_reserved bigint; v_active bigint;
BEGIN
    SELECT * INTO s FROM stock WHERE id_stock = p_stock;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT COALESCE(sum(qty_delta), 0), COALESCE(sum(reserved_delta), 0) INTO v_qty, v_reserved
    FROM stock_operation WHERE id_stock = p_stock;
    IF (s.qty, s.reserved) IS DISTINCT FROM (v_qty, v_reserved) THEN
        RAISE EXCEPTION 'Остаток % не согласован с журналом: количество % / %, резерв % / %',
            p_stock, s.qty, v_qty, s.reserved, v_reserved;
    END IF;
    SELECT COALESCE(sum(reserved_qty), 0) INTO v_active FROM reservation
    WHERE id_stock = p_stock AND status = 'Зарезервировано';
    IF s.reserved <> v_active THEN
        RAISE EXCEPTION 'Остаток % не согласован с активными резервами: % / %', p_stock, s.reserved, v_active;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_stock_matches_journal() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM fn_assert_stock_consistency(OLD.id_stock);
    ELSE
        PERFORM fn_assert_stock_consistency(NEW.id_stock);
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_operation_stock AFTER INSERT ON stock_operation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal();
CREATE CONSTRAINT TRIGGER trg_reservation_stock AFTER INSERT OR UPDATE OR DELETE ON reservation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal();

CREATE TRIGGER trg_stock_no_truncate BEFORE TRUNCATE ON stock
    FOR EACH STATEMENT EXECUTE FUNCTION trg_stock_nodelete();
CREATE TRIGGER trg_operation_no_truncate BEFORE TRUNCATE ON stock_operation
    FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable();
CREATE TRIGGER trg_report_no_truncate BEFORE TRUNCATE ON report
    FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable();
CREATE TRIGGER trg_audit_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION trg_immutable();

ALTER TABLE stock_operation ADD CONSTRAINT ck_stock_operation_kind CHECK (
    CASE op_type
        WHEN 'ACCEPT' THEN qty_delta > 0 AND reserved_delta = 0 AND id_notice IS NOT NULL
                          AND id_reservation IS NULL AND id_shipment IS NULL
        WHEN 'RESERVE' THEN qty_delta = 0 AND reserved_delta > 0 AND id_reservation IS NOT NULL
                           AND id_notice IS NULL AND id_shipment IS NULL
        WHEN 'AUTO_RESERVE' THEN qty_delta = 0 AND reserved_delta > 0 AND id_reservation IS NOT NULL
                                AND id_notice IS NOT NULL AND id_shipment IS NULL
        WHEN 'RELEASE' THEN qty_delta = 0 AND reserved_delta < 0 AND id_reservation IS NOT NULL
                           AND id_notice IS NULL AND id_shipment IS NULL
        WHEN 'RELEASE_EXPIRED' THEN qty_delta = 0 AND reserved_delta < 0 AND id_reservation IS NOT NULL
                                   AND id_notice IS NULL AND id_shipment IS NULL
        WHEN 'SHIP' THEN qty_delta < 0 AND reserved_delta = qty_delta AND id_reservation IS NOT NULL
                        AND id_shipment IS NOT NULL AND id_notice IS NULL
        WHEN 'ADJUST' THEN qty_delta <> 0 AND reserved_delta = 0 AND NULLIF(btrim(reason), '') IS NOT NULL
                          AND id_reservation IS NULL AND id_notice IS NULL AND id_shipment IS NULL
        ELSE false
    END
);

CREATE FUNCTION fn_operation_links_match(p_op stock_operation) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT
        (p_op.id_reservation IS NULL OR EXISTS (
            SELECT 1 FROM reservation r WHERE r.id_reservation = p_op.id_reservation AND r.id_stock = p_op.id_stock
        ))
        AND (p_op.id_notice IS NULL OR EXISTS (
            SELECT 1 FROM supply_notice n JOIN supply_item i USING (id_notice)
            JOIN stock s ON s.id_product = i.id_product AND s.id_warehouse = n.id_warehouse
            WHERE n.id_notice = p_op.id_notice AND s.id_stock = p_op.id_stock
              AND i.accepted_qty > 0 AND (p_op.op_type <> 'ACCEPT' OR i.accepted_qty = p_op.qty_delta)
        ))
        AND (p_op.id_shipment IS NULL OR EXISTS (
            SELECT 1 FROM shipment_item si WHERE si.id_shipment = p_op.id_shipment
              AND si.id_reservation = p_op.id_reservation AND si.qty = -p_op.qty_delta::bigint
        ));
$$;

CREATE FUNCTION trg_stock_operation_links() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF NOT fn_operation_links_match(NEW) THEN
        RAISE EXCEPTION 'Проводка не соответствует остатку, поставке, резерву или накладной';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_stock_operation_links BEFORE INSERT ON stock_operation
    FOR EACH ROW EXECUTE FUNCTION trg_stock_operation_links();
CREATE UNIQUE INDEX uq_accept_operation_once ON stock_operation(id_notice, id_stock) WHERE op_type = 'ACCEPT';
CREATE UNIQUE INDEX uq_ship_operation_once ON stock_operation(id_shipment, id_reservation) WHERE op_type = 'SHIP';

CREATE FUNCTION trg_prevent_document_removal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Операция % недопустима для таблицы %', TG_OP, TG_TABLE_NAME;
END $$;

CREATE TRIGGER trg_reservation_no_delete BEFORE DELETE ON reservation
    FOR EACH ROW EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_reservation_no_truncate BEFORE TRUNCATE ON reservation
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_supply_item_no_truncate BEFORE TRUNCATE ON supply_item
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_request_item_no_truncate BEFORE TRUNCATE ON request_item
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_shipment_item_no_truncate BEFORE TRUNCATE ON shipment_item
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_writer_lock_no_delete BEFORE DELETE ON warehouse_write_guard
    FOR EACH ROW EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_writer_lock_no_truncate BEFORE TRUNCATE ON warehouse_write_guard
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();
CREATE TRIGGER trg_status_graph_read_only BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON status_transition
    FOR EACH STATEMENT EXECUTE FUNCTION trg_prevent_document_removal();

CREATE FUNCTION trg_keep_business_keys() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_key text;
BEGIN
    FOREACH v_key IN ARRAY TG_ARGV LOOP
        IF (to_jsonb(OLD) -> v_key) IS DISTINCT FROM (to_jsonb(NEW) -> v_key) THEN
            RAISE EXCEPTION 'Столбец %.% нельзя менять после создания записи', TG_TABLE_NAME, v_key;
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_product_keep_keys BEFORE UPDATE ON product
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_product','id_store');
CREATE TRIGGER trg_stock_keep_keys BEFORE UPDATE ON stock
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_stock','id_warehouse','id_product');
CREATE TRIGGER trg_supply_keep_keys BEFORE UPDATE ON supply_notice
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_notice','id_store','id_warehouse');
CREATE TRIGGER trg_request_keep_keys BEFORE UPDATE ON request
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_request','id_store','req_type','id_parent_request','id_destination');
CREATE TRIGGER trg_reservation_keep_keys BEFORE UPDATE ON reservation
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys('id_reservation','id_request','id_stock','ordered_qty');
CREATE TRIGGER trg_shipment_keep_keys BEFORE UPDATE ON shipment
    FOR EACH ROW EXECUTE FUNCTION trg_keep_business_keys(
        'id_shipment','id_store','id_request','id_destination','id_warehouse','id_employee','dest_address');

CREATE FUNCTION trg_document_status_boundary() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status IS DISTINCT FROM TG_ARGV[0] THEN
            RAISE EXCEPTION 'Недопустимый начальный статус %: % (BR-4)', TG_TABLE_NAME, NEW.status;
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status IS DISTINCT FROM TG_ARGV[0] THEN
        RAISE EXCEPTION 'Удаление обработанного документа % запрещено (BR-4)', TG_TABLE_NAME;
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER trg_supply_boundary BEFORE INSERT OR DELETE ON supply_notice
    FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Пришло');
CREATE TRIGGER trg_request_boundary BEFORE INSERT OR DELETE ON request
    FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('В работе');
CREATE TRIGGER trg_reservation_boundary BEFORE INSERT ON reservation
    FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Зарезервировано');
CREATE TRIGGER trg_shipment_boundary BEFORE INSERT OR DELETE ON shipment
    FOR EACH ROW EXECUTE FUNCTION trg_document_status_boundary('Сформирована');

CREATE FUNCTION trg_request_parent_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF NEW.req_type <> 'pick' AND NOT EXISTS (
        SELECT 1 FROM request q WHERE q.id_request = NEW.id_parent_request
           AND q.req_type = 'pick' AND q.id_store = NEW.id_store AND q.status = 'Выполнен'
    ) THEN
        RAISE EXCEPTION 'Инструкция должна относиться к обработанному запросу на сборку своего магазина (BR-6)';
    END IF;
    RETURN NEW;
END $$;

-- Порог проверяется по резервам, которые действительно доступны для включения.
CREATE FUNCTION fn_dispatch_allowed(p_qty bigint, p_min int, p_late boolean)
RETURNS boolean LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT p_qty > 0 AND (p_qty >= p_min OR p_late);
$$;

CREATE FUNCTION fn_shipment_candidates(p_pick_request int)
RETURNS TABLE(id_reservation int, reserved_qty int, id_warehouse int) LANGUAGE sql STABLE AS $$
    SELECT r.id_reservation, r.reserved_qty, s.id_warehouse
    FROM reservation r JOIN stock s USING (id_stock)
    WHERE r.id_request = p_pick_request AND r.status = 'Зарезервировано' AND r.reserved_qty > 0
      AND NOT EXISTS (SELECT 1 FROM shipment_item si WHERE si.id_reservation = r.id_reservation AND si.is_active);
$$;

CREATE OR REPLACE FUNCTION fn_ship_condition(p_pick_request int) RETURNS boolean
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
    SELECT COALESCE((
        SELECT fn_dispatch_allowed(
            (SELECT COALESCE(sum(reserved_qty), 0) FROM fn_shipment_candidates(q.id_request)),
            st.min_ship_qty, now() >= q.created_at + make_interval(hours => st.ship_deadline_h))
        FROM request q JOIN store st USING (id_store)
        WHERE q.id_request = p_pick_request AND q.req_type = 'pick'
    ), false);
$$;

CREATE OR REPLACE VIEW v_ship_tasks AS
SELECT i.id_request AS id_instruction, i.id_parent_request AS id_pick_request, i.id_store,
       st.name AS store_name, i.id_destination, d.name AS destination_name, i.created_at,
       available.reserved_total
FROM request i
JOIN request q ON q.id_request = i.id_parent_request
JOIN store st ON st.id_store = i.id_store
JOIN destination d ON d.id_destination = i.id_destination
CROSS JOIN LATERAL (
    SELECT COALESCE(sum(reserved_qty), 0) AS reserved_total
    FROM fn_shipment_candidates(q.id_request)
) available
WHERE i.req_type = 'ship' AND i.status = 'В работе'
  AND fn_dispatch_allowed(available.reserved_total, st.min_ship_qty,
                          now() >= q.created_at + make_interval(hours => st.ship_deadline_h))
  AND NOT EXISTS (SELECT 1 FROM shipment sh WHERE sh.id_request = i.id_request
                  AND sh.status IN ('Сформирована','Собрана'));

CREATE TRIGGER trg_request_parent_guard BEFORE INSERT ON request
    FOR EACH ROW EXECUTE FUNCTION trg_request_parent_guard();

CREATE OR REPLACE FUNCTION trg_supply_item_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP <> 'INSERT' AND NOT EXISTS (
        SELECT 1 FROM supply_notice WHERE id_notice = OLD.id_notice AND status = 'Пришло'
    ) THEN
        RAISE EXCEPTION 'Состав закрытой поставки изменять нельзя (BR-4)';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF NOT EXISTS (
        SELECT 1 FROM supply_notice n JOIN product p ON p.id_store = n.id_store
        WHERE n.id_notice = NEW.id_notice AND n.status = 'Пришло' AND p.id_product = NEW.id_product
    ) THEN
        RAISE EXCEPTION 'Позиция должна относиться к открытой поставке и товару её магазина (BR-4, BR-6)';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION trg_supply_completion() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF NEW.status = 'Выполнено' AND OLD.status IS DISTINCT FROM NEW.status AND (
        NOT EXISTS (SELECT 1 FROM employee
                    WHERE id_employee = NEW.id_employee AND id_warehouse = NEW.id_warehouse)
        OR NOT EXISTS (SELECT 1 FROM supply_item WHERE id_notice = NEW.id_notice)
        OR EXISTS (SELECT 1 FROM supply_item WHERE id_notice = NEW.id_notice AND accepted_qty IS NULL)
    ) THEN
        RAISE EXCEPTION 'Для закрытия поставки нужны принятые позиции и сотрудник её склада';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_supply_completion BEFORE UPDATE ON supply_notice
    FOR EACH ROW EXECUTE FUNCTION trg_supply_completion();

CREATE FUNCTION fn_assert_supply_postings(p_notice int) RETURNS void LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE n supply_notice%ROWTYPE;
BEGIN
    SELECT * INTO n FROM supply_notice WHERE id_notice = p_notice;
    IF NOT FOUND THEN RETURN; END IF;
    IF n.status = 'Выполнено' AND NOT EXISTS (SELECT 1 FROM supply_item WHERE id_notice = p_notice) THEN
        RAISE EXCEPTION 'В закрытой поставке % нет позиций', p_notice;
    END IF;
    IF EXISTS (
        SELECT 1 FROM supply_item i WHERE i.id_notice = p_notice AND (
            (n.status <> 'Выполнено' AND i.accepted_qty IS NOT NULL)
            OR (n.status = 'Выполнено' AND (
                i.accepted_qty IS NULL OR i.accepted_qty IS DISTINCT FROM COALESCE((
                    SELECT o.qty_delta FROM stock_operation o JOIN stock s USING (id_stock)
                    WHERE o.op_type = 'ACCEPT' AND o.id_notice = p_notice
                      AND s.id_warehouse = n.id_warehouse AND s.id_product = i.id_product
                ), 0)
            ))
        )
    ) THEN
        RAISE EXCEPTION 'Поставка % не согласована с принятыми позициями или проводками', p_notice;
    END IF;
END $$;

CREATE FUNCTION trg_assert_supply_postings() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM fn_assert_supply_postings(OLD.id_notice);
    END IF;
    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.id_notice IS DISTINCT FROM OLD.id_notice) THEN
        PERFORM fn_assert_supply_postings(NEW.id_notice);
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_supply_postings AFTER INSERT OR UPDATE ON supply_notice
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_supply_postings();
CREATE CONSTRAINT TRIGGER trg_supply_item_postings AFTER INSERT OR UPDATE OR DELETE ON supply_item
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_supply_postings();

CREATE FUNCTION fn_request_lines_editable(p_request int) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM request WHERE id_request = p_request AND req_type = 'pick' AND status = 'В работе')
       AND NOT EXISTS (SELECT 1 FROM reservation WHERE id_request = p_request);
$$;

CREATE FUNCTION trg_request_item_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP <> 'INSERT' AND NOT fn_request_lines_editable(OLD.id_request) THEN
        RAISE EXCEPTION 'Состав обработанного запроса или запроса с резервами изменять нельзя (BR-4)';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF NOT fn_request_lines_editable(NEW.id_request) OR NOT EXISTS (
        SELECT 1 FROM request q JOIN product p ON p.id_store = q.id_store
        WHERE q.id_request = NEW.id_request AND p.id_product = NEW.id_product
    ) THEN
        RAISE EXCEPTION 'Позиция должна относиться к открытому запросу и товару его магазина (BR-4, BR-6)';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_request_item_guard BEFORE INSERT OR UPDATE OR DELETE ON request_item
    FOR EACH ROW EXECUTE FUNCTION trg_request_item_guard();

CREATE FUNCTION trg_reservation_links() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NOT EXISTS (
        SELECT 1 FROM request q JOIN request_item i USING (id_request)
        JOIN stock s ON s.id_stock = NEW.id_stock AND s.id_product = i.id_product
        JOIN product p ON p.id_product = s.id_product AND p.id_store = q.id_store
        WHERE q.id_request = NEW.id_request AND q.req_type = 'pick' AND q.status = 'В работе'
          AND i.ordered_qty = NEW.ordered_qty
    ) THEN
        RAISE EXCEPTION 'Резерв должен соответствовать позиции открытого запроса своего магазина (BR-6)';
    END IF;
    IF NEW.id_decision_request IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM request q WHERE q.id_request = NEW.id_decision_request
                                  AND q.id_parent_request = NEW.id_request
    ) THEN
        RAISE EXCEPTION 'Инструкция относится к другому резервированию';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_reservation_links BEFORE INSERT OR UPDATE ON reservation
    FOR EACH ROW EXECUTE FUNCTION trg_reservation_links();

CREATE FUNCTION fn_assert_request_reservations(p_request int) RETURNS void LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE q request%ROWTYPE; v_expected bigint; v_actual bigint; v_warehouses bigint;
BEGIN
    SELECT * INTO q FROM request WHERE id_request = p_request;
    IF NOT FOUND OR q.req_type <> 'pick' THEN RETURN; END IF;
    SELECT count(*), count(DISTINCT s.id_warehouse) INTO v_actual, v_warehouses
    FROM reservation r JOIN stock s USING (id_stock) WHERE r.id_request = p_request;
    IF q.status = 'Выполнен' THEN
        SELECT count(*) INTO v_expected FROM request_item WHERE id_request = p_request;
        IF q.id_employee IS NULL OR v_expected = 0 OR v_actual <> v_expected OR v_warehouses <> 1 OR EXISTS (
            SELECT 1 FROM request_item i WHERE i.id_request = p_request AND NOT EXISTS (
                SELECT 1 FROM reservation r JOIN stock s USING (id_stock)
                WHERE r.id_request = p_request AND s.id_product = i.id_product
            )
        ) THEN
            RAISE EXCEPTION 'Обработанный запрос % должен иметь один резерв на каждую позицию на одном складе', p_request;
        END IF;
    ELSIF v_actual <> 0 THEN
        RAISE EXCEPTION 'Необработанный или отклонённый запрос % не может содержать резервы', p_request;
    END IF;
END $$;

CREATE FUNCTION trg_assert_request_reservations() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM fn_assert_request_reservations(NEW.id_request);
    IF TG_TABLE_NAME = 'request' AND TG_OP = 'UPDATE' THEN
        IF NEW.req_type = 'pick' AND NEW.status = 'Выполнен' AND OLD.status IS DISTINCT FROM NEW.status
           AND EXISTS (
               SELECT 1 FROM reservation r JOIN stock s USING (id_stock)
               JOIN employee e ON e.id_employee = NEW.id_employee
               WHERE r.id_request = NEW.id_request AND s.id_warehouse <> e.id_warehouse
           ) THEN
            RAISE EXCEPTION 'Резервы должны быть оформлены на складе проверяющего сотрудника';
        END IF;
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_request_reservations AFTER INSERT OR UPDATE ON request
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_request_reservations();
CREATE CONSTRAINT TRIGGER trg_reservation_request AFTER INSERT ON reservation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_request_reservations();

CREATE FUNCTION trg_shipment_origin() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE v_warehouse int;
BEGIN
    SELECT id_warehouse INTO v_warehouse FROM employee WHERE id_employee = NEW.id_employee;
    NEW.id_warehouse := COALESCE(NEW.id_warehouse, v_warehouse);
    IF NEW.id_warehouse IS DISTINCT FROM v_warehouse THEN
        RAISE EXCEPTION 'Накладная должна быть оформлена сотрудником её склада';
    END IF;
    IF NEW.id_request IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM request r WHERE r.id_request = NEW.id_request AND r.req_type = 'ship'
           AND r.status = 'В работе' AND r.id_store = NEW.id_store AND r.id_destination = NEW.id_destination
    ) THEN
        RAISE EXCEPTION 'Накладная должна соответствовать открытой инструкции своего магазина (BR-6)';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_shipment_origin BEFORE INSERT ON shipment
    FOR EACH ROW EXECUTE FUNCTION trg_shipment_origin();

DROP TRIGGER trg_shipment_item_once ON shipment_item;
DROP FUNCTION trg_shipment_item_once();

CREATE OR REPLACE FUNCTION trg_shipment_item_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE sh shipment%ROWTYPE; v_status text;
BEGIN
    IF TG_OP <> 'DELETE' THEN
        SELECT * INTO sh FROM shipment WHERE id_shipment = NEW.id_shipment;
        NEW.is_active := sh.status IN ('Сформирована','Собрана');
        -- Синхронизация признака при закрытии не меняет исторический состав.
        IF TG_OP = 'UPDATE' AND (OLD.id_shipment, OLD.id_reservation, OLD.qty)
                            IS NOT DISTINCT FROM (NEW.id_shipment, NEW.id_reservation, NEW.qty) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        SELECT status INTO v_status FROM shipment WHERE id_shipment = OLD.id_shipment;
        IF v_status IS DISTINCT FROM 'Сформирована' THEN
            RAISE EXCEPTION 'Состав закрытой или собранной накладной изменять нельзя (BR-4)';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF sh.status IS DISTINCT FROM 'Сформирована' THEN
        RAISE EXCEPTION 'Позицию можно включить только в сформированную накладную (BR-4)';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM reservation r JOIN stock s USING (id_stock)
        JOIN product p USING (id_product)
        WHERE r.id_reservation = NEW.id_reservation AND r.status = 'Зарезервировано'
          AND r.reserved_qty = NEW.qty AND s.id_warehouse = sh.id_warehouse AND p.id_store = sh.id_store
          AND (sh.id_request IS NULL OR r.id_request = (
              SELECT id_parent_request FROM request WHERE id_request = sh.id_request))
    ) THEN
        RAISE EXCEPTION 'Позиция накладной не соответствует резерву, складу или магазину';
    END IF;
    -- Частичный уникальный индекс даёт окончательную гарантию при записи из разных снимков.
    IF EXISTS (SELECT 1 FROM shipment_item WHERE id_reservation = NEW.id_reservation AND is_active
                                          AND id_shipment <> NEW.id_shipment) THEN
        RAISE EXCEPTION 'Резерв % уже включён в другую накладную', NEW.id_reservation;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_shipment_item_guard BEFORE INSERT OR UPDATE OR DELETE ON shipment_item
    FOR EACH ROW EXECUTE FUNCTION trg_shipment_item_guard();

CREATE FUNCTION trg_sync_shipment_items() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    UPDATE shipment_item SET is_active = NEW.status IN ('Сформирована','Собрана')
    WHERE id_shipment = NEW.id_shipment AND is_active IS DISTINCT FROM (NEW.status IN ('Сформирована','Собрана'));
    RETURN NULL;
END $$;

CREATE TRIGGER trg_sync_shipment_items AFTER UPDATE OF status ON shipment
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION trg_sync_shipment_items();

CREATE FUNCTION fn_assert_shipment_contents(p_shipment int) RETURNS void LANGUAGE plpgsql AS $$
DECLARE sh shipment%ROWTYPE;
BEGIN
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment;
    IF NOT FOUND THEN RETURN; END IF;
    IF NOT EXISTS (SELECT 1 FROM shipment_item WHERE id_shipment = p_shipment) THEN
        RAISE EXCEPTION 'Нельзя сохранить пустую накладную %', p_shipment;
    END IF;
    IF EXISTS (
        SELECT 1 FROM shipment_item si JOIN reservation r USING (id_reservation)
        JOIN stock s USING (id_stock) JOIN product p USING (id_product)
        WHERE si.id_shipment = p_shipment AND (
            si.is_active IS DISTINCT FROM (sh.status IN ('Сформирована','Собрана'))
            OR s.id_warehouse <> sh.id_warehouse OR p.id_store <> sh.id_store
            OR (sh.id_request IS NOT NULL AND r.id_request IS DISTINCT FROM
                (SELECT id_parent_request FROM request WHERE id_request = sh.id_request))
            OR (si.is_active AND (r.status <> 'Зарезервировано' OR si.qty <> r.reserved_qty))
            OR (sh.status = 'Отгружена' AND (
                r.status <> 'Отгружено' OR si.qty <> r.shipped_qty OR NOT EXISTS (
                    SELECT 1 FROM stock_operation o WHERE o.op_type = 'SHIP'
                      AND o.id_shipment = p_shipment AND o.id_reservation = r.id_reservation AND -o.qty_delta = si.qty
                )
            ))
        )
    ) THEN
        RAISE EXCEPTION 'Накладная % не согласована с резервами, складом или магазином', p_shipment;
    END IF;
END $$;

CREATE FUNCTION trg_assert_shipment_contents() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM fn_assert_shipment_contents(OLD.id_shipment);
    END IF;
    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.id_shipment IS DISTINCT FROM OLD.id_shipment) THEN
        PERFORM fn_assert_shipment_contents(NEW.id_shipment);
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION trg_assert_reservation_shipments() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE v_shipment int;
BEGIN
    FOR v_shipment IN SELECT id_shipment FROM shipment_item
             WHERE id_reservation = NEW.id_reservation AND is_active LOOP
        PERFORM fn_assert_shipment_contents(v_shipment);
    END LOOP;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_shipment_contents AFTER INSERT OR UPDATE ON shipment
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_shipment_contents();
CREATE CONSTRAINT TRIGGER trg_shipment_items_contents AFTER INSERT OR UPDATE OR DELETE ON shipment_item
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_shipment_contents();
CREATE CONSTRAINT TRIGGER trg_reservation_shipments AFTER UPDATE ON reservation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_assert_reservation_shipments();

-- Проверить исторические связи без их переписывания.
DO $$ BEGIN
    PERFORM fn_assert_stock_consistency(id_stock) FROM stock;
    PERFORM fn_assert_shipment_contents(id_shipment) FROM shipment;
    PERFORM fn_assert_supply_postings(id_notice) FROM supply_notice;
    PERFORM fn_assert_request_reservations(id_request) FROM request;
    IF EXISTS (SELECT 1 FROM stock_operation op WHERE NOT fn_operation_links_match(op)) THEN
        RAISE EXCEPTION 'Миграция остановлена: найдены проводки с несогласованными ссылками';
    END IF;
    IF EXISTS (SELECT 1 FROM supply_item i JOIN supply_notice n USING (id_notice)
               JOIN product p USING (id_product) WHERE n.id_store <> p.id_store)
       OR EXISTS (SELECT 1 FROM request_item i JOIN request q USING (id_request)
                  JOIN product p USING (id_product) WHERE q.id_store <> p.id_store OR q.req_type <> 'pick')
       OR EXISTS (SELECT 1 FROM request q JOIN request parent ON parent.id_request = q.id_parent_request
                  WHERE parent.req_type <> 'pick' OR parent.id_store <> q.id_store OR parent.status <> 'Выполнен')
       OR EXISTS (
           SELECT 1 FROM reservation r JOIN request q USING (id_request)
           JOIN stock s USING (id_stock) JOIN product p USING (id_product)
           LEFT JOIN request_item i ON i.id_request = q.id_request AND i.id_product = s.id_product
           LEFT JOIN request d ON d.id_request = r.id_decision_request
           WHERE q.req_type <> 'pick' OR q.id_store <> p.id_store
              OR i.ordered_qty IS DISTINCT FROM r.ordered_qty
              OR (r.id_decision_request IS NOT NULL AND d.id_parent_request IS DISTINCT FROM q.id_request)
       ) OR EXISTS (
           SELECT 1 FROM shipment sh JOIN request q ON q.id_request = sh.id_request
           WHERE q.req_type <> 'ship' OR q.id_store <> sh.id_store
              OR q.id_destination IS DISTINCT FROM sh.id_destination
       ) THEN
        RAISE EXCEPTION 'Миграция остановлена: найдены несогласованные связи в исторических документах';
    END IF;
END $$;


-- Обновлённые операции сохраняют прежние сигнатуры.

CREATE FUNCTION fn_check_shipment_employee(p_employee int, p_warehouse int) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM employee
                   WHERE id_employee = p_employee AND id_warehouse = p_warehouse AND is_active) THEN
        RAISE EXCEPTION 'Действие с накладной выполняет сотрудник её склада';
    END IF;
END $$;

CREATE FUNCTION fn_assert_shipment_threshold(p_shipment int) RETURNS void LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE v_qty bigint; v_min int; v_late boolean;
BEGIN
    SELECT sum(i.qty), st.min_ship_qty,
           bool_or(now() >= q.created_at + make_interval(hours => st.ship_deadline_h))
    INTO v_qty, v_min, v_late
    FROM shipment sh JOIN store st USING (id_store) JOIN shipment_item i USING (id_shipment)
    JOIN reservation r USING (id_reservation) JOIN request q ON q.id_request = r.id_request
    WHERE sh.id_shipment = p_shipment
    GROUP BY st.min_ship_qty;
    IF NOT FOUND OR v_qty <= 0 THEN
        RAISE EXCEPTION 'Нельзя сохранить пустую накладную % (BR-7)', p_shipment;
    END IF;
    IF NOT fn_dispatch_allowed(v_qty, v_min, v_late) THEN
        RAISE EXCEPTION 'Условие отгрузки не выполнено (BR-7): объём накладной % ниже минимума %, срок не истёк',
            v_qty, v_min;
    END IF;
END $$;

CREATE FUNCTION trg_check_shipment_threshold() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF EXISTS (SELECT 1 FROM shipment WHERE id_shipment = NEW.id_shipment) THEN
            PERFORM fn_assert_shipment_threshold(NEW.id_shipment);
        END IF;
    ELSIF (OLD.id_shipment, OLD.id_reservation, OLD.qty)
              IS DISTINCT FROM (NEW.id_shipment, NEW.id_reservation, NEW.qty) THEN
        PERFORM fn_assert_shipment_threshold(NEW.id_shipment);
        IF OLD.id_shipment <> NEW.id_shipment THEN
            PERFORM fn_assert_shipment_threshold(OLD.id_shipment);
        END IF;
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_shipment_threshold AFTER INSERT ON shipment
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold();
CREATE CONSTRAINT TRIGGER trg_shipment_item_threshold AFTER INSERT OR UPDATE ON shipment_item
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold();

CREATE FUNCTION trg_check_shipment_threshold_after_delete() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM shipment WHERE id_shipment = OLD.id_shipment) THEN
        PERFORM fn_assert_shipment_threshold(OLD.id_shipment);
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_shipment_item_threshold_after_delete AFTER DELETE ON shipment_item
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_check_shipment_threshold_after_delete();

CREATE OR REPLACE FUNCTION fn_create_shipment(p_employee int, p_instruction int) RETURNS int
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE ins request%ROWTYPE; v_wh int; v_id int; v_addr text;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT id_warehouse INTO v_wh FROM employee WHERE id_employee = p_employee;
    IF v_wh IS NULL THEN RAISE EXCEPTION 'Накладную оформляет сотрудник склада'; END IF;
    SELECT * INTO ins FROM request WHERE id_request = p_instruction FOR UPDATE;
    IF NOT FOUND OR ins.req_type <> 'ship' THEN
        RAISE EXCEPTION 'Инструкция «отгрузить» % не найдена', p_instruction;
    END IF;
    IF ins.status <> 'В работе' THEN RAISE EXCEPTION 'Инструкция % уже в статусе «%»', p_instruction, ins.status; END IF;
    IF EXISTS (SELECT 1 FROM shipment WHERE id_request = p_instruction AND status IN ('Сформирована','Собрана')) THEN
        RAISE EXCEPTION 'По инструкции % накладная уже оформлена', p_instruction;
    END IF;
    IF EXISTS (SELECT 1 FROM fn_shipment_candidates(ins.id_parent_request) c WHERE c.id_warehouse <> v_wh) THEN
        RAISE EXCEPTION 'Часть товара лежит на другом складе';
    END IF;

    PERFORM 1 FROM reservation r JOIN fn_shipment_candidates(ins.id_parent_request) c USING (id_reservation)
    ORDER BY r.id_reservation FOR UPDATE OF r;
    SELECT address INTO v_addr FROM destination WHERE id_destination = ins.id_destination;
    INSERT INTO shipment(id_store, id_request, id_destination, id_employee, dest_address, id_warehouse)
    VALUES (ins.id_store, p_instruction, ins.id_destination, p_employee, v_addr, v_wh) RETURNING id_shipment INTO v_id;
    INSERT INTO shipment_item(id_shipment, id_reservation, qty)
    SELECT v_id, c.id_reservation, c.reserved_qty FROM fn_shipment_candidates(ins.id_parent_request) c
    ORDER BY c.id_reservation;
    PERFORM fn_assert_shipment_threshold(v_id);
    RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION fn_set_actor(p_employee int) RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM fn_lock_warehouse_write();
    IF p_employee IS NOT NULL AND
       NOT EXISTS (SELECT 1 FROM employee WHERE id_employee = p_employee AND is_active) THEN
        RAISE EXCEPTION 'Сотрудник % не найден или неактивен', p_employee;
    END IF;
    PERFORM set_config('app.employee_id', COALESCE(p_employee::text, ''), true);
END $$;

CREATE OR REPLACE FUNCTION fn_accept_supply(p_employee int, p_notice int, p_items jsonb) RETURNS jsonb
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    n       supply_notice%ROWTYPE;
    it      record;
    rv      record;
    v_acc   int;
    v_stock int;
    v_free  int;
    v_add   int;
    v_lines jsonb := '[]'::jsonb;
    v_rres  jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO n FROM supply_notice WHERE id_notice = p_notice FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Поставка % не найдена', p_notice; END IF;
    IF n.status <> 'Пришло' THEN
        RAISE EXCEPTION 'Поставка % в статусе «%», приёмка невозможна', p_notice, n.status;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM employee WHERE id_employee = p_employee AND id_warehouse = n.id_warehouse) THEN
        RAISE EXCEPTION 'Сотрудник не работает на складе этой поставки';
    END IF;

    IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR p_items = '[]'::jsonb THEN
        RAISE EXCEPTION 'Укажите непустой список принятых позиций';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_array_elements(p_items) AS e(line)
        WHERE jsonb_typeof(line) <> 'object'
           OR jsonb_typeof(line->'product_id') IS DISTINCT FROM 'number'
           OR COALESCE(line->>'product_id', '') !~ '^[1-9][0-9]*$'
           OR jsonb_typeof(line->'accepted_qty') IS DISTINCT FROM 'number'
           OR COALESCE(line->>'accepted_qty', '') !~ '^[0-9]+$'
    ) THEN
        RAISE EXCEPTION 'Укажите положительный ID товара и целое неотрицательное принятое количество';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_to_recordset(p_items) AS e(product_id int, accepted_qty int)
        GROUP BY product_id HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Товар повторяется в списке принятых позиций';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_to_recordset(p_items) AS e(product_id int, accepted_qty int)
        WHERE NOT EXISTS (SELECT 1 FROM supply_item
                          WHERE id_notice = p_notice AND id_product = e.product_id)
    ) THEN
        RAISE EXCEPTION 'Список приёмки содержит товар, которого нет в поставке';
    END IF;
    IF EXISTS (
        SELECT 1 FROM supply_item si WHERE si.id_notice = p_notice AND NOT EXISTS (
            SELECT 1 FROM jsonb_to_recordset(p_items) AS e(product_id int, accepted_qty int)
            WHERE e.product_id = si.id_product)
    ) THEN
        RAISE EXCEPTION 'Не указано принятое количество для всех позиций поставки';
    END IF;

    FOR it IN SELECT si.id_product, si.expected_qty, p.sku, e.accepted_qty
              FROM supply_item si JOIN product p ON p.id_product = si.id_product
              JOIN jsonb_to_recordset(p_items) AS e(product_id int, accepted_qty int)
                ON e.product_id = si.id_product
              WHERE si.id_notice = p_notice ORDER BY si.id_product LOOP
        v_acc := it.accepted_qty;

        UPDATE supply_item SET accepted_qty = v_acc
        WHERE id_notice = p_notice AND id_product = it.id_product;
        v_lines := v_lines || jsonb_build_object('product_id', it.id_product, 'sku', it.sku,
                                                 'expected_qty', it.expected_qty, 'accepted_qty', v_acc,
                                                 'difference_qty', v_acc - it.expected_qty);
        CONTINUE WHEN v_acc = 0;

        INSERT INTO stock(id_warehouse, id_product, qty, reserved)
        VALUES (n.id_warehouse, it.id_product, 0, 0)
        ON CONFLICT (id_warehouse, id_product) DO NOTHING;
        SELECT id_stock INTO v_stock FROM stock
        WHERE id_warehouse = n.id_warehouse AND id_product = it.id_product FOR UPDATE;

        UPDATE stock SET qty = qty + v_acc WHERE id_stock = v_stock;
        PERFORM fn_log_op(v_stock, 'ACCEPT', v_acc, 0, p_notice, NULL, NULL, NULL);

        -- BR-9: сначала закрываем нехватку активных резервов, по очереди создания (FIFO).
        -- Резервы, уже включённые в накладную, не трогаем: состав накладной зафиксирован.
        FOR rv IN SELECT r.id_reservation, r.ordered_qty, r.reserved_qty
                  FROM reservation r
                  WHERE r.id_stock = v_stock AND r.status = 'Зарезервировано'
                    AND r.reserved_qty < r.ordered_qty
                    AND NOT EXISTS (SELECT 1 FROM shipment_item si
                                    WHERE si.id_reservation = r.id_reservation
                                      AND si.is_active)
                  ORDER BY r.created_at, r.id_reservation
                  FOR UPDATE OF r LOOP
            SELECT qty - reserved INTO v_free FROM stock WHERE id_stock = v_stock;
            EXIT WHEN v_free <= 0;
            v_add := LEAST(v_free, rv.ordered_qty - rv.reserved_qty);
            UPDATE reservation SET reserved_qty = reserved_qty + v_add WHERE id_reservation = rv.id_reservation;
            UPDATE stock SET reserved = reserved + v_add WHERE id_stock = v_stock;
            PERFORM fn_log_op(v_stock, 'AUTO_RESERVE', 0, v_add, p_notice, rv.id_reservation, NULL, NULL);
            v_rres := v_rres || jsonb_build_object('reservation_id', rv.id_reservation, 'added', v_add,
                                                   'reserved_total', rv.reserved_qty + v_add,
                                                   'ordered', rv.ordered_qty);
        END LOOP;
    END LOOP;

    UPDATE supply_notice SET status = 'Выполнено', accepted_at = now(), id_employee = p_employee
    WHERE id_notice = p_notice;
    PERFORM fn_make_report(n.id_store, 'supply', NULL, p_notice,
            jsonb_build_object('notice_id', p_notice, 'items', v_lines, 're_reserved', v_rres));
    RETURN jsonb_build_object('items', v_lines, 're_reserved', v_rres);
END $$;

CREATE OR REPLACE FUNCTION fn_validate_request(p_employee int, p_request int, p_approve boolean,
                                    p_reason text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    q       request%ROWTYPE;
    v_wh    int;
    it      record;
    v_stock int;
    v_avail int;
    v_m     int;
    v_res   int;
    v_lines jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT id_warehouse INTO v_wh FROM employee WHERE id_employee = p_employee;
    IF v_wh IS NULL THEN RAISE EXCEPTION 'Запрос проверяет сотрудник склада'; END IF;

    SELECT * INTO q FROM request WHERE id_request = p_request FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Запрос % не найден', p_request; END IF;
    IF q.req_type <> 'pick' THEN RAISE EXCEPTION 'Запрос % не является запросом на сборку', p_request; END IF;
    IF q.status <> 'В работе' THEN
        RAISE EXCEPTION 'Запрос % в статусе «%», повторная обработка невозможна', p_request, q.status;
    END IF;

    IF p_approve IS NULL THEN RAISE EXCEPTION 'Укажите решение по запросу'; END IF;
    IF NOT p_approve THEN
        UPDATE request SET status = 'Отклонён', id_employee = p_employee WHERE id_request = p_request;
        PERFORM fn_make_report(q.id_store, 'request_rejected', p_request, NULL,
                jsonb_build_object('request_id', p_request, 'reason', p_reason));
        RETURN jsonb_build_object('rejected', true);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM request_item WHERE id_request = p_request) THEN
        RAISE EXCEPTION 'В запросе нет позиций';
    END IF;

    FOR it IN SELECT ri.id_product, ri.ordered_qty, p.sku
              FROM request_item ri JOIN product p ON p.id_product = ri.id_product
              WHERE ri.id_request = p_request ORDER BY ri.id_product LOOP
        INSERT INTO stock(id_warehouse, id_product, qty, reserved)
        VALUES (v_wh, it.id_product, 0, 0) ON CONFLICT (id_warehouse, id_product) DO NOTHING;
        SELECT id_stock, qty - reserved INTO v_stock, v_avail FROM stock
        WHERE id_warehouse = v_wh AND id_product = it.id_product FOR UPDATE;

        v_m := LEAST(it.ordered_qty, GREATEST(v_avail, 0));
        INSERT INTO reservation(id_request, id_stock, ordered_qty, reserved_qty)
        VALUES (p_request, v_stock, it.ordered_qty, v_m) RETURNING id_reservation INTO v_res;
        IF v_m > 0 THEN
            UPDATE stock SET reserved = reserved + v_m WHERE id_stock = v_stock;
            PERFORM fn_log_op(v_stock, 'RESERVE', 0, v_m, NULL, v_res, NULL, NULL);
        END IF;
        v_lines := v_lines || jsonb_build_object('product_id', it.id_product, 'sku', it.sku,
                        'ordered', it.ordered_qty, 'reserved', v_m, 'shortage', it.ordered_qty - v_m);
    END LOOP;

    UPDATE request SET status = 'Выполнен', id_employee = p_employee WHERE id_request = p_request;
    PERFORM fn_make_report(q.id_store, 'reservation', p_request, NULL,
            jsonb_build_object('request_id', p_request, 'lines', v_lines));
    RETURN jsonb_build_object('rejected', false, 'lines', v_lines);
END $$;

CREATE OR REPLACE FUNCTION fn_register_instruction(p_employee int, p_parent int, p_type text,
                                        p_destination int DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    q       request%ROWTYPE;
    v_id    int;
    rv      record;
    v_total bigint;
    v_list  jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    IF p_type IS NULL OR p_type NOT IN ('cancel','wait','ship') THEN RAISE EXCEPTION 'Неизвестная инструкция «%»', p_type; END IF;
    IF p_type = 'ship' AND p_destination IS NULL THEN
        RAISE EXCEPTION 'Для инструкции «отгрузить» нужен конечный пункт';
    END IF;

    SELECT * INTO q FROM request WHERE id_request = p_parent FOR UPDATE;
    IF NOT FOUND OR q.req_type <> 'pick' THEN RAISE EXCEPTION 'Запрос на сборку % не найден', p_parent; END IF;
    IF q.status <> 'Выполнен' THEN
        RAISE EXCEPTION 'Инструкция возможна только по обработанному запросу (статус «Выполнен»), сейчас «%»', q.status;
    END IF;
    SELECT COALESCE(SUM(reserved_qty), 0) INTO v_total FROM reservation
    WHERE id_request = p_parent AND status = 'Зарезервировано';
    IF NOT EXISTS (SELECT 1 FROM reservation WHERE id_request = p_parent AND status = 'Зарезервировано') THEN
        RAISE EXCEPTION 'По запросу % нет активных резервов', p_parent;
    END IF;
    IF p_type = 'ship' THEN
        IF v_total = 0 THEN RAISE EXCEPTION 'Нечего отгружать: зарезервировано 0 единиц'; END IF;
        IF EXISTS (SELECT 1 FROM request WHERE id_parent_request = p_parent
                   AND req_type = 'ship' AND status = 'В работе') THEN
            RAISE EXCEPTION 'По запросу % уже есть незавершённая инструкция «отгрузить»', p_parent;
        END IF;
    END IF;

    IF p_type = 'cancel' THEN
        PERFORM 1 FROM stock WHERE id_stock IN
            (SELECT id_stock FROM reservation WHERE id_request = p_parent AND status = 'Зарезервировано')
            ORDER BY id_stock FOR UPDATE;
    END IF;

    INSERT INTO request(id_store, req_type, id_parent_request, id_destination, id_employee)
    VALUES (q.id_store, p_type, p_parent, p_destination, p_employee) RETURNING id_request INTO v_id;
    UPDATE reservation SET id_decision_request = v_id
    WHERE id_request = p_parent AND status = 'Зарезервировано';

    IF p_type = 'wait' THEN
        UPDATE request SET status = 'Выполнен' WHERE id_request = v_id;

    ELSIF p_type = 'cancel' THEN
        -- накладные по этим резервам отменяются вместе с резервом
        UPDATE shipment SET status = 'Отменена'
        WHERE status IN ('Сформирована','Собрана') AND id_shipment IN
            (SELECT si.id_shipment FROM shipment_item si
             JOIN reservation r ON r.id_reservation = si.id_reservation WHERE r.id_request = p_parent);
        FOR rv IN SELECT id_reservation, id_stock, reserved_qty FROM reservation
                  WHERE id_request = p_parent AND status = 'Зарезервировано'
                  ORDER BY id_stock FOR UPDATE LOOP
            IF rv.reserved_qty > 0 THEN
                UPDATE stock SET reserved = reserved - rv.reserved_qty WHERE id_stock = rv.id_stock;
                PERFORM fn_log_op(rv.id_stock, 'RELEASE', 0, -rv.reserved_qty, NULL, rv.id_reservation, NULL,
                                  'Инструкция магазина: отмена');
            END IF;
            UPDATE reservation SET status = 'Отменено' WHERE id_reservation = rv.id_reservation;
            v_list := v_list || jsonb_build_object('reservation_id', rv.id_reservation, 'released', rv.reserved_qty);
        END LOOP;
        -- более ранние незавершённые инструкции теряют смысл
        UPDATE request SET status = 'Выполнен'
        WHERE id_parent_request = p_parent AND status = 'В работе';
        PERFORM fn_make_report(q.id_store, 'cancel', v_id, NULL,
                jsonb_build_object('request_id', p_parent, 'released', v_list));
    END IF;
    -- ship: инструкция остаётся «В работе», пока условие BR-7 не выполнено и накладная не отгружена

    RETURN jsonb_build_object('instruction_id', v_id, 'ship_condition_met',
                              CASE WHEN p_type = 'ship' THEN fn_ship_condition(p_parent) ELSE NULL END);
END $$;

CREATE OR REPLACE FUNCTION fn_shipment_collect(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE sh shipment%ROWTYPE;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
    PERFORM fn_check_shipment_employee(p_employee, sh.id_warehouse);
    IF sh.status = 'Собрана' THEN RETURN; END IF;
    IF sh.status <> 'Сформирована' THEN
        RAISE EXCEPTION 'Собрать можно только сформированную накладную, сейчас «%»', sh.status;
    END IF;
    UPDATE shipment SET status = 'Собрана' WHERE id_shipment = p_shipment;
    PERFORM fn_make_report(sh.id_store, 'ready_to_ship', sh.id_request, NULL,
            jsonb_build_object('shipment_id', p_shipment, 'destination', sh.dest_address));
END $$;

CREATE OR REPLACE FUNCTION fn_shipment_ship(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE sh shipment%ROWTYPE; it record; v_lines jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
    PERFORM fn_check_shipment_employee(p_employee, sh.id_warehouse);
    IF sh.status <> 'Собрана' THEN
        RAISE EXCEPTION 'Отгрузить можно только собранную накладную, сейчас «%»', sh.status;
    END IF;

    PERFORM 1 FROM stock WHERE id_stock IN
        (SELECT r.id_stock FROM shipment_item si JOIN reservation r ON r.id_reservation = si.id_reservation
         WHERE si.id_shipment = p_shipment) ORDER BY id_stock FOR UPDATE;

    FOR it IN SELECT si.id_reservation, si.qty, r.id_stock FROM shipment_item si
              JOIN reservation r ON r.id_reservation = si.id_reservation
              WHERE si.id_shipment = p_shipment ORDER BY r.id_stock, r.id_reservation LOOP
        UPDATE stock SET qty = qty - it.qty, reserved = reserved - it.qty WHERE id_stock = it.id_stock;
        UPDATE reservation SET shipped_qty = it.qty, status = 'Отгружено' WHERE id_reservation = it.id_reservation;
        PERFORM fn_log_op(it.id_stock, 'SHIP', -it.qty, -it.qty, NULL, it.id_reservation, p_shipment, NULL);
        v_lines := v_lines || jsonb_build_object('reservation_id', it.id_reservation, 'shipped', it.qty);
    END LOOP;

    UPDATE shipment SET status = 'Отгружена', shipped_at = now() WHERE id_shipment = p_shipment;
    UPDATE request SET status = 'Выполнен' WHERE id_request = sh.id_request AND status = 'В работе';
    -- инструкции «отгрузить» по этим запросам, для которых отгружать больше нечего, закрываем
    UPDATE request SET status = 'Выполнен'
    WHERE req_type = 'ship' AND status = 'В работе' AND id_parent_request IN
          (SELECT r.id_request FROM shipment_item si JOIN reservation r ON r.id_reservation = si.id_reservation
           WHERE si.id_shipment = p_shipment)
      AND NOT EXISTS (SELECT 1 FROM reservation r WHERE r.id_request = request.id_parent_request
                      AND r.status = 'Зарезервировано' AND r.reserved_qty > 0);
    PERFORM fn_make_report(sh.id_store, 'shipment', sh.id_request, NULL,
            jsonb_build_object('shipment_id', p_shipment, 'destination', sh.dest_address, 'lines', v_lines));
END $$;

CREATE OR REPLACE FUNCTION fn_expire_supplies() RETURNS int LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE r record; v_n int := 0;
BEGIN
    PERFORM fn_lock_warehouse_write();
    FOR r IN WITH u AS (
                 UPDATE supply_notice SET status = 'Просрочено'
                 WHERE status = 'Пришло' AND expected_date < current_date
                 RETURNING id_notice, id_store)
             SELECT * FROM u LOOP
        PERFORM fn_make_report(r.id_store, 'supply_overdue', NULL, r.id_notice,
                jsonb_build_object('notice_id', r.id_notice));
        v_n := v_n + 1;
    END LOOP;
    RETURN v_n;
END $$;

CREATE OR REPLACE FUNCTION fn_create_shipment_manual(p_employee int, p_destination int, p_reservations jsonb)
RETURNS int LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    v_wh int; v_id int; v_addr text; v_ids int[];
    v_cnt int; v_stores int; v_store int; v_total bigint; v_min int; v_late boolean;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT id_warehouse INTO v_wh FROM employee WHERE id_employee = p_employee;
    IF v_wh IS NULL THEN RAISE EXCEPTION 'Накладную оформляет сотрудник склада'; END IF;
    IF p_reservations IS NULL OR jsonb_typeof(p_reservations) <> 'array' OR jsonb_array_length(p_reservations) = 0 THEN
        RAISE EXCEPTION 'Не выбрано ни одного резерва';
    END IF;
    SELECT array_agg(DISTINCT x::int) INTO v_ids FROM jsonb_array_elements_text(p_reservations) x;
    SELECT address INTO v_addr FROM destination WHERE id_destination = p_destination;
    IF v_addr IS NULL THEN RAISE EXCEPTION 'Выберите конечный пункт'; END IF;

    PERFORM 1 FROM reservation WHERE id_reservation = ANY(v_ids) ORDER BY id_reservation FOR UPDATE;

    SELECT count(*), count(DISTINCT p.id_store), min(p.id_store), COALESCE(sum(r.reserved_qty), 0)
    INTO v_cnt, v_stores, v_store, v_total
    FROM reservation r
    JOIN stock s ON s.id_stock = r.id_stock
    JOIN product p ON p.id_product = s.id_product
    WHERE r.id_reservation = ANY(v_ids) AND r.status = 'Зарезервировано'
      AND r.reserved_qty > 0 AND s.id_warehouse = v_wh;
    IF v_cnt <> array_length(v_ids, 1) THEN
        RAISE EXCEPTION 'Часть выбранных резервов недоступна: не активна, пуста или лежит на другом складе';
    END IF;
    IF v_stores <> 1 THEN
        RAISE EXCEPTION 'В одну накладную можно включать товар только одного магазина (BR-6)';
    END IF;
    IF EXISTS (SELECT 1 FROM shipment_item si WHERE si.id_reservation = ANY(v_ids) AND si.is_active) THEN
        RAISE EXCEPTION 'Часть выбранных резервов уже включена в другую накладную';
    END IF;

    SELECT min_ship_qty INTO v_min FROM store WHERE id_store = v_store;
    SELECT EXISTS (SELECT 1 FROM reservation r
                   JOIN request q ON q.id_request = r.id_request
                   JOIN store st ON st.id_store = q.id_store
                   WHERE r.id_reservation = ANY(v_ids)
                     AND now() >= q.created_at + make_interval(hours => st.ship_deadline_h)) INTO v_late;
    IF NOT fn_dispatch_allowed(v_total, v_min, v_late) THEN
        RAISE EXCEPTION 'Условие отгрузки не выполнено (BR-7): выбрано % ед., минимальный объём магазина — %, срок магазина не истёк',
                        v_total, v_min;
    END IF;

    INSERT INTO shipment(id_store, id_request, id_destination, id_employee, dest_address, id_warehouse)
    VALUES (v_store, NULL, p_destination, p_employee, v_addr, v_wh) RETURNING id_shipment INTO v_id;
    INSERT INTO shipment_item(id_shipment, id_reservation, qty)
    SELECT v_id, id_reservation, reserved_qty FROM reservation WHERE id_reservation = ANY(v_ids);
    RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION fn_shipment_cancel(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE sh shipment%ROWTYPE;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
    PERFORM fn_check_shipment_employee(p_employee, sh.id_warehouse);
    IF sh.status = 'Отменена' THEN RETURN; END IF;
    IF sh.status NOT IN ('Сформирована','Собрана') THEN
        RAISE EXCEPTION 'Отменить можно только активную накладную, сейчас «%»', sh.status;
    END IF;
    UPDATE shipment SET status = 'Отменена' WHERE id_shipment = p_shipment;
    PERFORM fn_make_report(sh.id_store, 'shipment_cancelled', sh.id_request, NULL,
            jsonb_build_object('shipment_id', p_shipment));
END $$;
