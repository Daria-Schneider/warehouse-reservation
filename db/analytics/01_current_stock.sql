-- 01. Текущие складские остатки. Интервал дат к текущему состоянию неприменим.
SELECT w.code AS warehouse, st.name AS store, p.sku, p.name AS product,
       a.qty, a.reserved, a.available
FROM stock_available a
JOIN warehouse w USING (id_warehouse)
JOIN product p USING (id_product)
JOIN store st ON st.id_store = p.id_store
WHERE (%(warehouse_id)s::int IS NULL OR w.id_warehouse = %(warehouse_id)s)
  AND (%(store_id)s::int IS NULL OR st.id_store = %(store_id)s)
  AND (%(product_id)s::int IS NULL OR p.id_product = %(product_id)s)
ORDER BY w.code, st.name, p.sku, p.id_product;
