-- 04. Сверка факта приёмки с уведомлениями. Недостача и излишек отдельно.
SELECT w.code AS warehouse, st.name AS store, p.sku, p.name AS product,
       count(*) AS received_lines,
       sum(i.expected_qty) AS expected_qty, sum(i.accepted_qty) AS accepted_qty,
       sum(i.accepted_qty - i.expected_qty) AS net_difference,
       sum(GREATEST(i.expected_qty - i.accepted_qty, 0)) AS shortage_qty,
       sum(GREATEST(i.accepted_qty - i.expected_qty, 0)) AS surplus_qty
FROM supply_item i
JOIN supply_notice n USING (id_notice)
JOIN product p USING (id_product)
JOIN warehouse w ON w.id_warehouse = n.id_warehouse
JOIN store st ON st.id_store = n.id_store
WHERE n.status = 'Выполнено'
  AND n.accepted_at >= (%(date_from)s::date::timestamp AT TIME ZONE 'UTC')
  AND n.accepted_at < (%(date_to)s::date::timestamp AT TIME ZONE 'UTC')
  AND (%(warehouse_id)s::int IS NULL OR w.id_warehouse = %(warehouse_id)s)
  AND (%(store_id)s::int IS NULL OR st.id_store = %(store_id)s)
  AND (%(product_id)s::int IS NULL OR p.id_product = %(product_id)s)
GROUP BY w.id_warehouse, st.id_store, p.id_product
HAVING bool_or(i.accepted_qty <> i.expected_qty)
ORDER BY w.code, st.name, p.sku, p.id_product;
