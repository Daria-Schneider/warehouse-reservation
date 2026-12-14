-- 05. Свободные резервы по действующим инструкциям, прошедшим BR-7.
WITH candidates AS (
    SELECT i.id_request AS id_instruction, q.id_request, i.created_at AS instructed_at,
           q.created_at AS requested_at, i.id_destination, i.id_store, s.id_warehouse, s.id_product,
           r.id_reservation, r.reserved_qty
    FROM request i JOIN request q ON q.id_request = i.id_parent_request
    JOIN reservation r ON r.id_request = q.id_request
    JOIN stock s USING (id_stock)
    WHERE i.req_type = 'ship' AND i.status = 'В работе'
      AND i.created_at >= (%(date_from)s::date::timestamp AT TIME ZONE 'UTC')
      AND i.created_at < (%(date_to)s::date::timestamp AT TIME ZONE 'UTC')
      AND (%(warehouse_id)s::int IS NULL OR s.id_warehouse = %(warehouse_id)s)
      AND (%(store_id)s::int IS NULL OR i.id_store = %(store_id)s)
      AND r.status = 'Зарезервировано' AND r.reserved_qty > 0
      AND NOT EXISTS (SELECT 1 FROM shipment_item si WHERE si.id_reservation = r.id_reservation AND si.is_active)
      AND NOT EXISTS (SELECT 1 FROM shipment sh WHERE sh.id_request = i.id_request
                        AND sh.status IN ('Сформирована','Собрана'))
), eligible AS MATERIALIZED (
    SELECT c.id_instruction, sum(c.reserved_qty) AS available_for_instruction,
           (c.requested_at + make_interval(hours => st.ship_deadline_h)) AS deadline
    FROM candidates c JOIN store st USING (id_store)
    GROUP BY c.id_instruction, c.requested_at, st.min_ship_qty, st.ship_deadline_h
    HAVING fn_dispatch_allowed(sum(c.reserved_qty), st.min_ship_qty,
                statement_timestamp() >= c.requested_at + make_interval(hours => st.ship_deadline_h))
)
SELECT c.id_instruction, c.id_request, c.instructed_at, w.code AS warehouse, st.name AS store,
       d.name AS destination, p.sku, c.id_reservation, c.reserved_qty,
       e.available_for_instruction, e.deadline
FROM candidates c
JOIN eligible e USING (id_instruction)
JOIN warehouse w USING (id_warehouse)
JOIN store st USING (id_store)
JOIN destination d USING (id_destination)
JOIN product p USING (id_product)
WHERE %(product_id)s::int IS NULL OR c.id_product = %(product_id)s
ORDER BY c.instructed_at, c.id_instruction, c.id_reservation;
