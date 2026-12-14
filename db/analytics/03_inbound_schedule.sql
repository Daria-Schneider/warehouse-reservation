-- 03. Незакрытые поставки по ожидаемой дате. Просрочка видна и до ручной отметки.
SELECT n.id_notice, w.code AS warehouse, st.name AS store, n.supplier_name,
       n.expected_date,
       CASE WHEN n.status = 'Просрочено'
                  OR n.expected_date < (statement_timestamp() AT TIME ZONE 'UTC')::date
            THEN 'Просрочено' ELSE 'Ожидается' END AS status,
       count(i.id_product) AS positions, COALESCE(sum(i.expected_qty), 0) AS expected_qty
FROM supply_notice n
JOIN warehouse w USING (id_warehouse)
JOIN store st USING (id_store)
LEFT JOIN supply_item i ON i.id_notice = n.id_notice
                         AND (%(product_id)s::int IS NULL OR i.id_product = %(product_id)s)
WHERE n.status IN ('Пришло','Просрочено')
  AND n.expected_date >= %(date_from)s::date AND n.expected_date < %(date_to)s::date
  AND (%(warehouse_id)s::int IS NULL OR w.id_warehouse = %(warehouse_id)s)
  AND (%(store_id)s::int IS NULL OR st.id_store = %(store_id)s)
  AND (%(product_id)s::int IS NULL OR i.id_product IS NOT NULL)
GROUP BY n.id_notice, w.code, st.name
ORDER BY n.expected_date, n.id_notice;
