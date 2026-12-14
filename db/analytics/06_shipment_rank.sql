-- 06. Рейтинг товаров по списанному при отгрузке количеству.
WITH shipped AS (
    SELECT id_warehouse, id_store, id_product, sum(shipped_qty) AS shipped_qty
    FROM v_daily_stock_movement
    WHERE movement_day >= %(date_from)s::date AND movement_day < %(date_to)s::date
      AND (%(warehouse_id)s::int IS NULL OR id_warehouse = %(warehouse_id)s)
      AND (%(store_id)s::int IS NULL OR id_store = %(store_id)s)
    GROUP BY id_warehouse, id_store, id_product
    HAVING sum(shipped_qty) > 0
), ranked AS (
    SELECT shipped.*, rank() OVER (PARTITION BY id_warehouse, id_store ORDER BY shipped_qty DESC) AS place
    FROM shipped
)
SELECT w.code AS warehouse, st.name AS store, r.place, p.sku, p.name AS product, r.shipped_qty
FROM ranked r JOIN warehouse w USING (id_warehouse) JOIN store st USING (id_store) JOIN product p USING (id_product)
WHERE %(product_id)s::int IS NULL OR r.id_product = %(product_id)s
ORDER BY w.code, st.name, r.place, p.sku, p.id_product;
