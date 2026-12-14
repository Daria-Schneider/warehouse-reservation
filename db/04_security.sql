-- =====================================================================
-- 04. Межмагазинная изоляция (BR-6, NFR-03): Row-Level Security
-- Заготовка под Store API: роль store_app видит только строки своего магазина.
-- Перед запросами приложение выполняет: SET LOCAL app.store_id = '<id магазина>';
-- Владелец схемы (внутренний контур склада) RLS не затрагивается.
-- =====================================================================
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'store_app') THEN
        CREATE ROLE store_app NOLOGIN;
    END IF;
END $$;

CREATE FUNCTION fn_current_store() RETURNS int LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('app.store_id', true), '')::int $$;

ALTER TABLE product       ENABLE ROW LEVEL SECURITY;
ALTER TABLE supply_notice ENABLE ROW LEVEL SECURITY;
ALTER TABLE supply_item   ENABLE ROW LEVEL SECURITY;
ALTER TABLE request       ENABLE ROW LEVEL SECURITY;
ALTER TABLE request_item  ENABLE ROW LEVEL SECURITY;
ALTER TABLE reservation   ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock         ENABLE ROW LEVEL SECURITY;
ALTER TABLE shipment      ENABLE ROW LEVEL SECURITY;
ALTER TABLE shipment_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE report        ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_operation ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_product  ON product       FOR SELECT TO store_app USING (id_store = fn_current_store());
CREATE POLICY p_supply   ON supply_notice FOR SELECT TO store_app USING (id_store = fn_current_store());
CREATE POLICY p_request  ON request       FOR SELECT TO store_app USING (id_store = fn_current_store());
CREATE POLICY p_report   ON report        FOR SELECT TO store_app USING (id_store = fn_current_store());
CREATE POLICY p_supitem  ON supply_item   FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM supply_notice n WHERE n.id_notice = supply_item.id_notice));
CREATE POLICY p_reqitem  ON request_item  FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM request r WHERE r.id_request = request_item.id_request));
CREATE POLICY p_stock    ON stock         FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM product p WHERE p.id_product = stock.id_product));
CREATE POLICY p_resv     ON reservation   FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM request r WHERE r.id_request = reservation.id_request));
CREATE POLICY p_ship     ON shipment      FOR SELECT TO store_app USING (id_store = fn_current_store());
CREATE POLICY p_shipitem ON shipment_item FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM shipment s WHERE s.id_shipment = shipment_item.id_shipment));
CREATE POLICY p_op       ON stock_operation FOR SELECT TO store_app USING (
    EXISTS (SELECT 1 FROM stock s WHERE s.id_stock = stock_operation.id_stock));

GRANT SELECT ON product, supply_notice, supply_item, request, request_item, reservation,
                stock, shipment, shipment_item, report, stock_operation, store TO store_app;
DO $$ BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO store_app', current_schema());
END $$;
