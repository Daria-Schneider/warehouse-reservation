-- 07. Эффективность когорты запросов на сборку. Дата "до" — также предел учёта отгрузок.
WITH period AS NOT MATERIALIZED (
    SELECT (%(date_from)s::date::timestamp AT TIME ZONE 'UTC') AS date_from,
           (%(date_to)s::date::timestamp AT TIME ZONE 'UTC') AS date_to
), cohort AS (
    SELECT q.id_request, q.id_store, q.id_warehouse, q.created_at
    FROM request q CROSS JOIN period t
    WHERE q.req_type = 'pick' AND q.created_at >= t.date_from AND q.created_at < t.date_to
      AND (%(warehouse_id)s::int IS NULL OR q.id_warehouse = %(warehouse_id)s)
      AND (%(store_id)s::int IS NULL OR q.id_store = %(store_id)s)
      AND (%(product_id)s::int IS NULL OR EXISTS (
          SELECT 1 FROM request_item i WHERE i.id_request=q.id_request AND i.id_product=%(product_id)s
      ))
), shipped_by_line AS (
    SELECT c.id_request, s.id_product, sum(si.qty) AS shipped_qty, max(sh.shipped_at) AS last_shipped_at
    FROM cohort c JOIN reservation r USING (id_request)
    JOIN stock s USING (id_stock)
    JOIN shipment_item si USING (id_reservation) JOIN shipment sh USING (id_shipment)
    CROSS JOIN period t
    WHERE sh.status = 'Отгружена' AND sh.shipped_at >= c.created_at AND sh.shipped_at < t.date_to
    GROUP BY c.id_request, s.id_product
), cancelled_by_request AS (
    SELECT c.id_request, count(*) AS cancelled_reservations
    FROM cohort c JOIN reservation r USING (id_request)
    CROSS JOIN period t
    WHERE r.status = 'Отменено' AND EXISTS (
        SELECT 1 FROM request decision
        WHERE decision.id_request = r.id_decision_request
          AND decision.id_parent_request = c.id_request AND decision.req_type = 'cancel'
          AND decision.created_at >= c.created_at AND decision.created_at < t.date_to
    )
    GROUP BY c.id_request
), by_request AS (
    SELECT c.id_request, c.id_store, c.id_warehouse, c.created_at,
           COALESCE(sum(i.ordered_qty),0) AS ordered_qty,
           COALESCE(sum(a.shipped_qty),0) AS shipped_qty,
           count(i.id_product) > 0 AND bool_and(COALESCE(a.shipped_qty,0) >= i.ordered_qty) AS is_complete,
           max(a.last_shipped_at) AS last_shipped_at
    FROM cohort c LEFT JOIN request_item i USING (id_request)
    LEFT JOIN shipped_by_line a ON a.id_request=c.id_request AND a.id_product=i.id_product
    GROUP BY c.id_request, c.id_store, c.id_warehouse, c.created_at
), by_store AS (
    SELECT b.id_store, b.id_warehouse, count(*) AS requests,
           sum(b.ordered_qty) AS ordered_qty, sum(b.shipped_qty) AS shipped_qty,
           count(*) FILTER (WHERE b.is_complete) AS complete_requests,
           sum(COALESCE(x.cancelled_reservations,0)) AS cancelled_reservations,
           avg(extract(epoch FROM b.last_shipped_at - b.created_at) / 3600)
               FILTER (WHERE b.is_complete) AS avg_completion_hours
    FROM by_request b LEFT JOIN cancelled_by_request x USING (id_request)
    GROUP BY b.id_store, b.id_warehouse
), rates AS (
    SELECT s.*, 100.0 * complete_requests / NULLIF(requests,0) AS complete_pct,
           100.0 * shipped_qty / NULLIF(ordered_qty,0) AS quantity_pct
    FROM by_store s
), ranked AS (
    SELECT r.*, rank() OVER (PARTITION BY id_warehouse ORDER BY quantity_pct DESC NULLS LAST) AS place
    FROM rates r
)
SELECT COALESCE(w.code,'Не назначен') AS warehouse, st.name AS store, r.place,
       r.requests, r.ordered_qty, r.shipped_qty, r.complete_requests,
       round(r.complete_pct,2) AS complete_pct, round(r.quantity_pct,2) AS quantity_pct,
       r.cancelled_reservations, round(r.avg_completion_hours,2) AS avg_completion_hours
FROM ranked r JOIN store st USING (id_store)
LEFT JOIN warehouse w ON w.id_warehouse = r.id_warehouse
ORDER BY w.code NULLS LAST, r.place, st.name, st.id_store;
