-- Активные резервы с нехваткой в порядке поступления запросов.
SELECT row_number() OVER (ORDER BY q.created_at, r.id_reservation) AS queue_position,
       w.code AS warehouse, st.name AS store, r.sku, r.product_name AS product,
       r.id_request, r.ordered_qty, r.reserved_qty, r.shortage,
       round(GREATEST(0, extract(epoch FROM statement_timestamp() - q.created_at)) / 3600, 1) AS wait_hours
FROM v_reservation_state r
JOIN request q USING (id_request)
JOIN store st ON st.id_store = r.id_store
JOIN warehouse w ON w.id_warehouse = r.id_warehouse
WHERE r.status = 'Зарезервировано' AND r.shortage > 0
  AND q.created_at >= (%(date_from)s::date::timestamp AT TIME ZONE 'UTC')
  AND q.created_at < (%(date_to)s::date::timestamp AT TIME ZONE 'UTC')
  AND (%(warehouse_id)s::int IS NULL OR w.id_warehouse = %(warehouse_id)s)
  AND (%(store_id)s::int IS NULL OR st.id_store = %(store_id)s)
  AND (%(product_id)s::int IS NULL OR r.id_product = %(product_id)s)
ORDER BY q.created_at, r.id_reservation;
