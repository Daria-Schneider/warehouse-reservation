-- =====================================================================
-- 02. Триггеры: граф статусов (BR-4), неизменяемость, аудит
-- =====================================================================

-- Переход статуса возможен только по таблице status_transition;
-- документ в конечном статусе не изменяется вовсе.
CREATE FUNCTION trg_check_status() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_entity text := TG_ARGV[0];
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT EXISTS (SELECT 1 FROM status_transition
                       WHERE entity = v_entity AND from_status = OLD.status AND to_status = NEW.status) THEN
            RAISE EXCEPTION 'Недопустимый переход статуса (%): «%» -> «%» (BR-4)', v_entity, OLD.status, NEW.status;
        END IF;
    ELSIF to_jsonb(NEW) IS DISTINCT FROM to_jsonb(OLD)
          AND NOT EXISTS (SELECT 1 FROM status_transition WHERE entity = v_entity AND from_status = OLD.status) THEN
        RAISE EXCEPTION 'Документ (%) в конечном статусе «%» изменять нельзя (BR-4)', v_entity, OLD.status;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_supply_status      BEFORE UPDATE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_check_status('supply_notice');
CREATE TRIGGER trg_request_status     BEFORE UPDATE ON request       FOR EACH ROW EXECUTE FUNCTION trg_check_status('request');
CREATE TRIGGER trg_reservation_status BEFORE UPDATE ON reservation   FOR EACH ROW EXECUTE FUNCTION trg_check_status('reservation');
CREATE TRIGGER trg_shipment_status    BEFORE UPDATE ON shipment      FOR EACH ROW EXECUTE FUNCTION trg_check_status('shipment');

-- Состав поставки меняется только пока поставка в статусе «Пришло»
CREATE FUNCTION trg_supply_item_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_id int; v_status text;
BEGIN
    v_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.id_notice ELSE NEW.id_notice END;
    SELECT status INTO v_status FROM supply_notice WHERE id_notice = v_id;
    IF v_status IS DISTINCT FROM 'Пришло' THEN
        RAISE EXCEPTION 'Состав закрытой поставки (статус «%») изменять нельзя (BR-4)', v_status;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;

CREATE TRIGGER trg_supply_item_guard BEFORE INSERT OR UPDATE OR DELETE ON supply_item
    FOR EACH ROW EXECUTE FUNCTION trg_supply_item_guard();

-- Накладная: позиции нельзя менять после того, как накладная вышла из «Сформирована»
CREATE FUNCTION trg_shipment_item_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_id int; v_status text;
BEGIN
    v_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.id_shipment ELSE NEW.id_shipment END;
    SELECT status INTO v_status FROM shipment WHERE id_shipment = v_id;
    IF v_status IS DISTINCT FROM 'Сформирована' THEN
        RAISE EXCEPTION 'Состав накладной в статусе «%» изменять нельзя (BR-4)', v_status;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;

CREATE TRIGGER trg_shipment_item_guard BEFORE INSERT OR UPDATE OR DELETE ON shipment_item
    FOR EACH ROW EXECUTE FUNCTION trg_shipment_item_guard();

-- Журналы и отчёты — только добавление
CREATE FUNCTION trg_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Таблица % допускает только добавление записей', TG_TABLE_NAME;
END $$;

CREATE TRIGGER trg_report_immutable BEFORE UPDATE OR DELETE ON report
    FOR EACH ROW EXECUTE FUNCTION trg_immutable();
CREATE TRIGGER trg_op_immutable BEFORE UPDATE OR DELETE ON stock_operation
    FOR EACH ROW EXECUTE FUNCTION trg_immutable();
CREATE TRIGGER trg_audit_immutable BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION trg_immutable();

-- Время последнего изменения остатка
CREATE FUNCTION trg_stock_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

CREATE TRIGGER trg_stock_touch BEFORE UPDATE ON stock FOR EACH ROW EXECUTE FUNCTION trg_stock_touch();

-- Аудит (JSONB-снимки). Кто менял — из сессионной настройки app.employee_id.
CREATE FUNCTION trg_audit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_old jsonb; v_new jsonb; v_pk text := TG_ARGV[0]; v_row text;
BEGIN
    IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD); END IF;
    IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW); END IF;
    IF TG_OP = 'UPDATE' AND v_old = v_new THEN RETURN NULL; END IF;
    v_row := COALESCE(v_new, v_old) ->> v_pk;
    INSERT INTO audit_log(table_name, operation, row_id, old_data, new_data, changed_by)
    VALUES (TG_TABLE_NAME, TG_OP, v_row, v_old, v_new,
            NULLIF(current_setting('app.employee_id', true), '')::int);
    RETURN NULL;
END $$;

CREATE TRIGGER trg_audit_warehouse   AFTER INSERT OR UPDATE OR DELETE ON warehouse     FOR EACH ROW EXECUTE FUNCTION trg_audit('id_warehouse');
CREATE TRIGGER trg_audit_store       AFTER INSERT OR UPDATE OR DELETE ON store         FOR EACH ROW EXECUTE FUNCTION trg_audit('id_store');
CREATE TRIGGER trg_audit_employee    AFTER INSERT OR UPDATE OR DELETE ON employee      FOR EACH ROW EXECUTE FUNCTION trg_audit('id_employee');
CREATE TRIGGER trg_audit_product     AFTER INSERT OR UPDATE OR DELETE ON product       FOR EACH ROW EXECUTE FUNCTION trg_audit('id_product');
CREATE TRIGGER trg_audit_destination AFTER INSERT OR UPDATE OR DELETE ON destination   FOR EACH ROW EXECUTE FUNCTION trg_audit('id_destination');
CREATE TRIGGER trg_audit_supply      AFTER INSERT OR UPDATE OR DELETE ON supply_notice FOR EACH ROW EXECUTE FUNCTION trg_audit('id_notice');
CREATE TRIGGER trg_audit_request     AFTER INSERT OR UPDATE OR DELETE ON request       FOR EACH ROW EXECUTE FUNCTION trg_audit('id_request');
CREATE TRIGGER trg_audit_reservation AFTER INSERT OR UPDATE OR DELETE ON reservation   FOR EACH ROW EXECUTE FUNCTION trg_audit('id_reservation');
CREATE TRIGGER trg_audit_shipment    AFTER INSERT OR UPDATE OR DELETE ON shipment      FOR EACH ROW EXECUTE FUNCTION trg_audit('id_shipment');

-- ---------------------------------------------------------------------
-- Согласованность «журнал + остаток» (Ledger + баланс): остаток всегда равен сумме движений.
-- Проверка отложенная — на COMMIT, когда журнал и остаток уже изменены вместе.
-- Прямая правка stock в обход процедур (UPDATE/DELETE руками, чужой скрипт) не пройдёт.
-- ---------------------------------------------------------------------
CREATE FUNCTION trg_stock_matches_journal() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s record; j record;
BEGIN
    SELECT qty, reserved INTO s FROM stock WHERE id_stock = NEW.id_stock;   -- итоговое состояние строки
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT COALESCE(SUM(qty_delta), 0) AS q, COALESCE(SUM(reserved_delta), 0) AS r INTO j
    FROM stock_operation WHERE id_stock = NEW.id_stock;
    IF s.qty <> j.q OR s.reserved <> j.r THEN
        RAISE EXCEPTION 'Остаток (id_stock=%) не согласован с журналом: qty % против %, reserved % против %. Меняйте остатки только хранимыми процедурами',
                        NEW.id_stock, s.qty, j.q, s.reserved, j.r;
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_stock_journal AFTER INSERT OR UPDATE ON stock
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_stock_matches_journal();

CREATE FUNCTION trg_stock_nodelete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Строки остатков не удаляются: история движений должна сохраняться'; END $$;
CREATE TRIGGER trg_stock_nodelete BEFORE DELETE ON stock FOR EACH ROW EXECUTE FUNCTION trg_stock_nodelete();

-- Резерв входит не более чем в одну активную накладную — на уровне БД, а не только в функциях
-- (правило над набором строк нельзя выразить CHECK; блокируем резерв и перепроверяем под блокировкой).
CREATE FUNCTION trg_shipment_item_once() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_reserved int;
BEGIN
    SELECT reserved_qty INTO v_reserved FROM reservation WHERE id_reservation = NEW.id_reservation FOR UPDATE;
    IF EXISTS (SELECT 1 FROM shipment_item si JOIN shipment s ON s.id_shipment = si.id_shipment
               WHERE si.id_reservation = NEW.id_reservation AND si.id_shipment <> NEW.id_shipment
                 AND s.status IN ('Сформирована','Собрана')) THEN
        RAISE EXCEPTION 'Резерв % уже включён в другую накладную', NEW.id_reservation;
    END IF;
    IF NEW.qty <> v_reserved THEN
        RAISE EXCEPTION 'Количество в накладной (%) не равно резерву (%) — резерв изменился, повторите оформление', NEW.qty, v_reserved;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_shipment_item_once BEFORE INSERT ON shipment_item
    FOR EACH ROW EXECUTE FUNCTION trg_shipment_item_once();
