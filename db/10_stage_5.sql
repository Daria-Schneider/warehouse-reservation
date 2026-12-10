-- Фильтр склада и типа запроса предшествует диапазону дат.
CREATE INDEX ix_request_warehouse_type_created ON request(id_warehouse, req_type, created_at);

-- Связь со строкой исходного запроса только для действующего дефицита.
CREATE INDEX ix_reservation_active_shortage_request ON reservation(id_request)
    WHERE status = 'Зарезервировано' AND (ordered_qty - reserved_qty) > 0;

-- То же множество строк stock под действующей RLS. Некоррелированное
-- условие позволяет выбрать хеш-проверку вместо обращения на каждую проводку.
ALTER POLICY p_staff_operation ON stock_operation
    USING (id_stock IN (SELECT s.id_stock FROM stock s));
