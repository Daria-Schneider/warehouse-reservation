-- =====================================================================
-- 03. Хранимые процедуры: вся бизнес-логика склада живёт в БД.
-- Каждая функция выполняется в одной транзакции; остатки блокируются
-- SELECT ... FOR UPDATE (порядок блокировок: остаток -> резерв).
-- =====================================================================

-- ---------- служебные ----------
CREATE FUNCTION fn_set_actor(p_employee int) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF p_employee IS NOT NULL AND
       NOT EXISTS (SELECT 1 FROM employee WHERE id_employee = p_employee AND is_active) THEN
        RAISE EXCEPTION 'Сотрудник % не найден или неактивен', p_employee;
    END IF;
    PERFORM set_config('app.employee_id', COALESCE(p_employee::text, ''), true);
END $$;

CREATE FUNCTION fn_log_op(p_stock int, p_type text, p_qty int, p_res int, p_notice int,
                          p_reservation int, p_shipment int, p_reason text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO stock_operation(id_stock, id_employee, op_type, qty_delta, reserved_delta,
                                id_notice, id_reservation, id_shipment, reason)
    VALUES (p_stock, NULLIF(current_setting('app.employee_id', true), '')::int, p_type, p_qty, p_res,
            p_notice, p_reservation, p_shipment, p_reason);
END $$;

CREATE FUNCTION fn_make_report(p_store int, p_type text, p_request int, p_notice int, p_content jsonb)
RETURNS int LANGUAGE plpgsql AS $$
DECLARE v_id int;
BEGIN
    INSERT INTO report(id_store, report_type, id_request, id_notice, id_employee, content)
    VALUES (p_store, p_type, p_request, p_notice,
            NULLIF(current_setting('app.employee_id', true), '')::int, p_content)
    RETURNING id_report INTO v_id;
    RETURN v_id;
END $$;

-- ---------- FR-01: регистрация уведомления о поставке ----------
-- p_items: [{"product_id": 1, "qty": 10}, ...]
-- (пока вводится сотрудником от имени магазина; Store API подключим позже)
CREATE FUNCTION fn_create_supply(p_employee int, p_store int, p_warehouse int, p_supplier text,
                                 p_expected date, p_items jsonb) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE v_id int; it jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    IF p_items IS NULL OR jsonb_typeof(p_items) <> 'array' OR jsonb_array_length(p_items) = 0 THEN
        RAISE EXCEPTION 'Состав поставки пуст';
    END IF;
    INSERT INTO supply_notice(id_store, supplier_name, id_warehouse, expected_date)
    VALUES (p_store, p_supplier, p_warehouse, p_expected) RETURNING id_notice INTO v_id;
    FOR it IN SELECT * FROM jsonb_array_elements(p_items) LOOP
        IF NOT EXISTS (SELECT 1 FROM product
                       WHERE id_product = (it->>'product_id')::int AND id_store = p_store) THEN
            RAISE EXCEPTION 'Товар % не принадлежит магазину % (BR-6)', it->>'product_id', p_store;
        END IF;
        INSERT INTO supply_item(id_notice, id_product, expected_qty)
        VALUES (v_id, (it->>'product_id')::int, (it->>'qty')::int);
    END LOOP;
    RETURN v_id;
END $$;

-- ---------- FR-02, FR-03: приёмка + FIFO-дорезервирование (BR-9) ----------
-- p_items: [{"product_id": 1, "accepted_qty": 10}, ...] — по всем позициям поставки
CREATE FUNCTION fn_accept_supply(p_employee int, p_notice int, p_items jsonb) RETURNS jsonb
LANGUAGE plpgsql AS $$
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

    FOR it IN SELECT si.id_product, si.expected_qty, p.sku
              FROM supply_item si JOIN product p ON p.id_product = si.id_product
              WHERE si.id_notice = p_notice ORDER BY si.id_product LOOP
        v_acc := NULL;
        SELECT (e->>'accepted_qty')::int INTO v_acc
        FROM jsonb_array_elements(p_items) e WHERE (e->>'product_id')::int = it.id_product;
        IF v_acc IS NULL THEN RAISE EXCEPTION 'Не указано принятое количество для артикула %', it.sku; END IF;
        IF v_acc < 0 THEN RAISE EXCEPTION 'Принятое количество не может быть отрицательным (%)', it.sku; END IF;

        UPDATE supply_item SET accepted_qty = v_acc
        WHERE id_notice = p_notice AND id_product = it.id_product;
        v_lines := v_lines || jsonb_build_object('product_id', it.id_product, 'sku', it.sku,
                                                 'expected_qty', it.expected_qty, 'accepted_qty', v_acc);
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
                    AND NOT EXISTS (SELECT 1 FROM shipment_item si JOIN shipment s ON s.id_shipment = si.id_shipment
                                    WHERE si.id_reservation = r.id_reservation
                                      AND s.status IN ('Сформирована','Собрана'))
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

-- ---------- FR-04: регистрация запроса на сборку ----------
-- p_items: [{"product_id": 1, "qty": 5}, ...]
CREATE FUNCTION fn_create_request(p_employee int, p_store int, p_items jsonb) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE v_id int; it jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    IF p_items IS NULL OR jsonb_typeof(p_items) <> 'array' OR jsonb_array_length(p_items) = 0 THEN
        RAISE EXCEPTION 'В запросе нет позиций';
    END IF;
    INSERT INTO request(id_store, req_type) VALUES (p_store, 'pick') RETURNING id_request INTO v_id;
    FOR it IN SELECT * FROM jsonb_array_elements(p_items) LOOP
        IF NOT EXISTS (SELECT 1 FROM product
                       WHERE id_product = (it->>'product_id')::int AND id_store = p_store) THEN
            RAISE EXCEPTION 'Товар % не принадлежит магазину % (BR-6)', it->>'product_id', p_store;
        END IF;
        INSERT INTO request_item(id_request, id_product, ordered_qty)
        VALUES (v_id, (it->>'product_id')::int, (it->>'qty')::int);
    END LOOP;
    RETURN v_id;
END $$;

-- ---------- FR-05: проверка запроса и резервирование (BR-8) ----------
-- Резервируется M = min(N, доступно); при M < N остаток нехватки ждёт поставки.
CREATE FUNCTION fn_validate_request(p_employee int, p_request int, p_approve boolean,
                                    p_reason text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql AS $$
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

    IF NOT p_approve THEN
        UPDATE request SET status = 'Отклонён', id_employee = p_employee WHERE id_request = p_request;
        PERFORM fn_make_report(q.id_store, 'request_rejected', p_request, NULL,
                jsonb_build_object('request_id', p_request, 'reason', p_reason));
        RETURN jsonb_build_object('rejected', true);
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

-- ---------- FR-06: инструкция магазина (BR-5: решает Магазин) ----------
-- p_type: 'cancel' | 'wait' | 'ship' (для ship нужен конечный пункт)
CREATE FUNCTION fn_register_instruction(p_employee int, p_parent int, p_type text,
                                        p_destination int DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE
    q       request%ROWTYPE;
    v_id    int;
    rv      record;
    v_total int;
    v_list  jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    IF p_type NOT IN ('cancel','wait','ship') THEN RAISE EXCEPTION 'Неизвестная инструкция «%»', p_type; END IF;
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

    INSERT INTO request(id_store, req_type, id_parent_request, id_destination, id_employee)
    VALUES (q.id_store, p_type, p_parent, p_destination, p_employee) RETURNING id_request INTO v_id;
    UPDATE reservation SET id_decision_request = v_id
    WHERE id_request = p_parent AND status = 'Зарезервировано';

    IF p_type = 'wait' THEN
        UPDATE request SET status = 'Выполнен' WHERE id_request = v_id;

    ELSIF p_type = 'cancel' THEN
        -- сначала блокируем остатки, затем резервы (общий порядок с приёмкой)
        PERFORM 1 FROM stock WHERE id_stock IN
            (SELECT id_stock FROM reservation WHERE id_request = p_parent AND status = 'Зарезервировано')
            ORDER BY id_stock FOR UPDATE;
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

-- ---------- FR-07: расходная накладная ----------
CREATE FUNCTION fn_create_shipment(p_employee int, p_instruction int) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE
    ins   request%ROWTYPE;
    v_wh  int;
    v_id  int;
    v_n   int;
    v_addr text;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT id_warehouse INTO v_wh FROM employee WHERE id_employee = p_employee;
    IF v_wh IS NULL THEN RAISE EXCEPTION 'Накладную оформляет сотрудник склада'; END IF;

    SELECT * INTO ins FROM request WHERE id_request = p_instruction FOR UPDATE;
    IF NOT FOUND OR ins.req_type <> 'ship' THEN RAISE EXCEPTION 'Инструкция «отгрузить» % не найдена', p_instruction; END IF;
    IF ins.status <> 'В работе' THEN RAISE EXCEPTION 'Инструкция % уже в статусе «%»', p_instruction, ins.status; END IF;
    IF NOT fn_ship_condition(ins.id_parent_request) THEN
        RAISE EXCEPTION 'Условие отгрузки не выполнено: набрано меньше минимального объёма и срок магазина не истёк (BR-7)';
    END IF;
    IF EXISTS (SELECT 1 FROM shipment WHERE id_request = p_instruction AND status IN ('Сформирована','Собрана')) THEN
        RAISE EXCEPTION 'По инструкции % накладная уже оформлена', p_instruction;
    END IF;
    IF EXISTS (SELECT 1 FROM reservation r JOIN stock s ON s.id_stock = r.id_stock
               WHERE r.id_request = ins.id_parent_request AND r.status = 'Зарезервировано'
                 AND r.reserved_qty > 0 AND s.id_warehouse <> v_wh) THEN
        RAISE EXCEPTION 'Часть товара лежит на другом складе';
    END IF;

    SELECT address INTO v_addr FROM destination WHERE id_destination = ins.id_destination;
    INSERT INTO shipment(id_store, id_request, id_destination, id_employee, dest_address)
    VALUES (ins.id_store, p_instruction, ins.id_destination, p_employee, v_addr) RETURNING id_shipment INTO v_id;

    INSERT INTO shipment_item(id_shipment, id_reservation, qty)
    SELECT v_id, r.id_reservation, r.reserved_qty FROM reservation r
    WHERE r.id_request = ins.id_parent_request AND r.status = 'Зарезервировано' AND r.reserved_qty > 0
      AND NOT EXISTS (SELECT 1 FROM shipment_item si JOIN shipment s ON s.id_shipment = si.id_shipment
                      WHERE si.id_reservation = r.id_reservation AND s.status IN ('Сформирована','Собрана'));
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN RAISE EXCEPTION 'Нет зарезервированных позиций для накладной'; END IF;
    RETURN v_id;
END $$;

-- Накладная «Сформирована» -> «Собрана» + отчёт о готовности к отгрузке
CREATE FUNCTION fn_shipment_collect(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE sh shipment%ROWTYPE;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
    UPDATE shipment SET status = 'Собрана' WHERE id_shipment = p_shipment;  -- переход проверит триггер
    PERFORM fn_make_report(sh.id_store, 'ready_to_ship', sh.id_request, NULL,
            jsonb_build_object('shipment_id', p_shipment, 'destination', sh.dest_address));
END $$;

-- ---------- FR-08: фактическая отгрузка ----------
CREATE FUNCTION fn_shipment_ship(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE sh shipment%ROWTYPE; it record; v_lines jsonb := '[]'::jsonb;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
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

-- ---------- FR-10: инвентаризация ----------
CREATE FUNCTION fn_adjust_stock(p_employee int, p_stock int, p_qty_fact int, p_reason text) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE s stock%ROWTYPE; v_delta int;
BEGIN
    PERFORM fn_set_actor(p_employee);
    IF NOT EXISTS (SELECT 1 FROM employee WHERE id_employee = p_employee AND role = 'manager') THEN
        RAISE EXCEPTION 'Корректировать остатки может только менеджер склада';
    END IF;
    IF p_reason IS NULL OR btrim(p_reason) = '' THEN RAISE EXCEPTION 'Укажите причину корректировки'; END IF;
    SELECT * INTO s FROM stock WHERE id_stock = p_stock FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Остаток % не найден', p_stock; END IF;
    IF p_qty_fact < s.reserved THEN
        RAISE EXCEPTION 'Фактический остаток % меньше резерва % (BR-1)', p_qty_fact, s.reserved;
    END IF;
    v_delta := p_qty_fact - s.qty;
    IF v_delta <> 0 THEN
        UPDATE stock SET qty = p_qty_fact WHERE id_stock = p_stock;
        PERFORM fn_log_op(p_stock, 'ADJUST', v_delta, 0, NULL, NULL, NULL, p_reason);
    END IF;
    RETURN v_delta;
END $$;

-- ---------- FR-11 / A1.6: просроченные поставки (для Worker или ручного запуска) ----------
CREATE FUNCTION fn_expire_supplies() RETURNS int LANGUAGE plpgsql AS $$
DECLARE r record; v_n int := 0;
BEGIN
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

-- ---------- Накладная из выбранных резервов (без инструкции-посредника) ----------
-- p_reservations: [id_reservation, ...]; резерв отгружается целиком (reserved_qty).
-- В одну накладную — товар одного магазина (BR-6) и одного склада; условие BR-7 проверяется
-- по накладной в целом: сумма >= min_ship_qty магазина ИЛИ у любого из запросов истёк срок.
CREATE FUNCTION fn_create_shipment_manual(p_employee int, p_destination int, p_reservations jsonb)
RETURNS int LANGUAGE plpgsql AS $$
DECLARE
    v_wh int; v_id int; v_addr text; v_ids int[];
    v_cnt int; v_stores int; v_store int; v_total int; v_min int; v_late boolean;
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
    IF EXISTS (SELECT 1 FROM shipment_item si JOIN shipment sh ON sh.id_shipment = si.id_shipment
               WHERE si.id_reservation = ANY(v_ids) AND sh.status IN ('Сформирована','Собрана')) THEN
        RAISE EXCEPTION 'Часть выбранных резервов уже включена в другую накладную';
    END IF;

    SELECT min_ship_qty INTO v_min FROM store WHERE id_store = v_store;
    SELECT EXISTS (SELECT 1 FROM reservation r
                   JOIN request q ON q.id_request = r.id_request
                   JOIN store st ON st.id_store = q.id_store
                   WHERE r.id_reservation = ANY(v_ids)
                     AND now() >= q.created_at + make_interval(hours => st.ship_deadline_h)) INTO v_late;
    IF v_total < v_min AND NOT v_late THEN
        RAISE EXCEPTION 'Условие отгрузки не выполнено (BR-7): выбрано % ед., минимальный объём магазина — %, срок магазина не истёк',
                        v_total, v_min;
    END IF;

    INSERT INTO shipment(id_store, id_request, id_destination, id_employee, dest_address)
    VALUES (v_store, NULL, p_destination, p_employee, v_addr) RETURNING id_shipment INTO v_id;
    INSERT INTO shipment_item(id_shipment, id_reservation, qty)
    SELECT v_id, id_reservation, reserved_qty FROM reservation WHERE id_reservation = ANY(v_ids);
    RETURN v_id;
END $$;

-- Отмена накладной («Сформирована»/«Собрана»): резерв СОХРАНЯЕТСЯ (BR-5), товар остаётся на складе
CREATE FUNCTION fn_shipment_cancel(p_employee int, p_shipment int) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE sh shipment%ROWTYPE;
BEGIN
    PERFORM fn_set_actor(p_employee);
    SELECT * INTO sh FROM shipment WHERE id_shipment = p_shipment FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Накладная % не найдена', p_shipment; END IF;
    UPDATE shipment SET status = 'Отменена' WHERE id_shipment = p_shipment;  -- переход проверит триггер
    PERFORM fn_make_report(sh.id_store, 'shipment_cancelled', sh.id_request, NULL,
            jsonb_build_object('shipment_id', p_shipment));
END $$;
