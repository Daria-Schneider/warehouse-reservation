-- 08. Дневные остатки UTC по проводкам до и внутри выбранного интервала.
WITH parameters AS (
    SELECT %(date_from)s::date AS date_from, %(date_to)s::date AS date_to,
           %(warehouse_id)s::int AS id_warehouse, %(store_id)s::int AS id_store,
           %(product_id)s::int AS id_product, %(use_snapshot)s::boolean AS use_snapshot
), settings AS NOT MATERIALIZED (
    SELECT p.*, CASE WHEN use_snapshot THEN warehouse_analytics_refreshed_at() IS NOT NULL
                     ELSE true END AS source_ready
    FROM parameters p
), scope AS MATERIALIZED (
    SELECT w.id_warehouse, st.id_store
    FROM warehouse w CROSS JOIN store st CROSS JOIN settings t
    WHERE t.source_ready
      AND (t.id_warehouse IS NULL OR w.id_warehouse = t.id_warehouse)
      AND (t.id_store IS NULL OR st.id_store = t.id_store)
      AND EXISTS (
          SELECT 1 FROM stock s JOIN product p USING (id_product)
          WHERE s.id_warehouse = w.id_warehouse AND p.id_store = st.id_store
            AND (t.id_product IS NULL OR s.id_product = t.id_product)
      )
), movements AS (
    SELECT v.*
    FROM v_daily_stock_movement v CROSS JOIN settings t
    WHERE NOT t.use_snapshot AND v.movement_day < t.date_to
      AND (t.id_warehouse IS NULL OR v.id_warehouse = t.id_warehouse)
      AND (t.id_store IS NULL OR v.id_store = t.id_store)
      AND (t.id_product IS NULL OR v.id_product = t.id_product)
    UNION ALL
    SELECT v.*
    FROM (SELECT * FROM settings WHERE use_snapshot AND source_ready) t
    CROSS JOIN LATERAL warehouse_daily_stock_snapshot(t.id_warehouse,t.id_store,t.id_product,t.date_to) v
), balances AS MATERIALIZED (
    SELECT m.id_warehouse, m.id_store,
           CASE WHEN m.movement_day >= t.date_from THEN m.movement_day END AS movement_day,
           sum(received_qty) AS received_qty, sum(shipped_qty) AS shipped_qty,
           sum(adjustment_qty) AS adjustment_qty, sum(qty_delta) AS qty_delta,
           sum(reserved_delta) AS reserved_delta
    FROM movements m CROSS JOIN settings t
    GROUP BY 1, 2, 3
), calendar AS (
    SELECT %(date_from)s::date + d.day_offset AS movement_day
    FROM generate_series(0, %(date_to)s::date - %(date_from)s::date - 1) d(day_offset)
), timeline AS (
    SELECT s.id_warehouse, s.id_store, c.movement_day, COALESCE(o.qty_delta,0) AS opening_qty,
           COALESCE(o.reserved_delta,0) AS opening_reserved,
           COALESCE(d.received_qty,0) AS received_qty, COALESCE(d.shipped_qty,0) AS shipped_qty,
           COALESCE(d.adjustment_qty,0) AS adjustment_qty, COALESCE(d.qty_delta,0) AS qty_delta,
           COALESCE(d.reserved_delta,0) AS reserved_delta
    FROM scope s CROSS JOIN calendar c
    LEFT JOIN balances o ON o.id_warehouse = s.id_warehouse AND o.id_store = s.id_store
                         AND o.movement_day IS NULL
    LEFT JOIN balances d ON d.id_warehouse = s.id_warehouse AND d.id_store = s.id_store
                         AND d.movement_day = c.movement_day
), running AS (
    SELECT x.*, opening_qty + sum(qty_delta) OVER days AS closing_qty,
           opening_reserved + sum(reserved_delta) OVER days AS closing_reserved
    FROM timeline x
    WINDOW days AS (PARTITION BY id_warehouse,id_store ORDER BY movement_day ROWS UNBOUNDED PRECEDING)
), comparison AS (
    SELECT x.*, lag(closing_qty) OVER days AS previous_closing_qty,
           lag(received_qty) OVER days AS previous_received_qty,
           lag(shipped_qty) OVER days AS previous_shipped_qty
    FROM running x WINDOW days AS (PARTITION BY id_warehouse,id_store ORDER BY movement_day)
)
SELECT c.movement_day, w.code AS warehouse, st.name AS store,
       c.closing_qty-c.qty_delta AS opening_qty, c.received_qty, c.shipped_qty, c.adjustment_qty,
       c.closing_reserved-c.reserved_delta AS opening_reserved, c.reserved_delta,
       c.closing_qty, c.closing_reserved, c.previous_closing_qty, c.previous_received_qty, c.previous_shipped_qty
FROM comparison c JOIN warehouse w USING (id_warehouse) JOIN store st USING (id_store)
ORDER BY w.code, st.name, st.id_store, c.movement_day;
