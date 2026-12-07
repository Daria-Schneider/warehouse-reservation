-- Cчитывается владельцем в выбранной учебной схеме. Норма для каждого счётчика — 0.
WITH reserved AS (
    SELECT id_stock, sum(reserved_qty) AS quantity FROM reservation
    WHERE status='Зарезервировано' GROUP BY id_stock
), movements AS (
    SELECT o.id_notice,o.id_stock,o.id_operation,r.created_at,r.id_reservation
    FROM stock_operation o JOIN reservation r USING (id_reservation) WHERE o.op_type='AUTO_RESERVE'
), load_sizes AS (
    SELECT sh.id_shipment, sum(si.qty) AS qty,
           bool_or(sh.created_at >= q.created_at + make_interval(hours => st.ship_deadline_h)) AS past_deadline,
           st.min_ship_qty
    FROM shipment sh JOIN shipment_item si USING (id_shipment)
    JOIN reservation r USING (id_reservation) JOIN request q ON q.id_request=r.id_request
    JOIN store st ON st.id_store=sh.id_store
    GROUP BY sh.id_shipment,st.min_ship_qty
)
SELECT 'negative_or_overreserved_stock' AS check_name,count(*) FROM stock
WHERE qty < 0 OR reserved < 0 OR reserved > qty
UNION ALL SELECT 'ledger_mismatch',count(*) FROM v_stock_reconciliation WHERE mismatch
UNION ALL SELECT 'reservation_mismatch',count(*) FROM stock s LEFT JOIN reserved r USING (id_stock)
    WHERE s.reserved <> COALESCE(r.quantity,0)
UNION ALL SELECT 'foreign_supply_product',count(*) FROM supply_item si
    JOIN supply_notice n USING (id_notice) JOIN product p USING (id_product) WHERE n.id_store <> p.id_store
UNION ALL SELECT 'foreign_request_product',count(*) FROM request_item i
    JOIN request q USING (id_request) JOIN product p USING (id_product)
    WHERE q.id_store <> p.id_store OR q.req_type <> 'pick'
UNION ALL SELECT 'wrong_instruction_parent',count(*) FROM request i JOIN request q ON q.id_request=i.id_parent_request
    WHERE q.req_type <> 'pick' OR i.id_store <> q.id_store OR i.id_warehouse IS DISTINCT FROM q.id_warehouse
UNION ALL SELECT 'wrong_reservation_line',count(*) FROM reservation r JOIN stock s USING (id_stock)
    JOIN request q USING (id_request) JOIN product p USING (id_product)
    LEFT JOIN request_item i ON i.id_request=q.id_request AND i.id_product=s.id_product
    WHERE q.id_warehouse IS DISTINCT FROM s.id_warehouse OR q.id_store <> p.id_store
       OR i.ordered_qty IS DISTINCT FROM r.ordered_qty
UNION ALL SELECT 'foreign_shipment_reservation',count(*) FROM shipment_item si
    JOIN shipment sh USING (id_shipment) JOIN reservation r USING (id_reservation)
    JOIN stock s USING (id_stock) JOIN product p USING (id_product)
    WHERE sh.id_warehouse <> s.id_warehouse OR sh.id_store <> p.id_store
       OR si.is_active IS DISTINCT FROM (sh.status IN ('Сформирована','Собрана'))
UNION ALL SELECT 'multiple_active_shipments',count(*) FROM (
    SELECT id_reservation FROM shipment_item WHERE is_active GROUP BY id_reservation HAVING count(*) > 1
) conflicts
UNION ALL SELECT 'invalid_shipment_threshold',count(*) FROM shipment sh LEFT JOIN load_sizes ls USING (id_shipment)
    WHERE COALESCE(ls.qty,0) <= 0 OR (ls.qty < ls.min_ship_qty AND NOT ls.past_deadline)
UNION ALL SELECT 'fifo_inversions',count(*) FROM movements a JOIN movements b
    ON a.id_notice=b.id_notice AND a.id_stock=b.id_stock AND a.id_operation<b.id_operation
    WHERE (a.created_at,a.id_reservation) > (b.created_at,b.id_reservation)
UNION ALL SELECT 'invalid_event_chronology',count(*) FROM stock_operation o
    LEFT JOIN supply_notice n USING (id_notice) LEFT JOIN reservation r USING (id_reservation)
    LEFT JOIN shipment sh USING (id_shipment)
    WHERE o.created_at < n.created_at OR o.created_at < r.created_at OR o.created_at < sh.created_at
       OR (o.op_type='ACCEPT' AND o.created_at IS DISTINCT FROM n.accepted_at)
       OR (o.op_type='SHIP' AND o.created_at IS DISTINCT FROM sh.shipped_at);
