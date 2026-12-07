-- Одна формула дневных движений для живого чтения и исторического снимка.
CREATE VIEW v_daily_stock_movement WITH (security_invoker = true) AS
SELECT (o.created_at AT TIME ZONE 'UTC')::date AS movement_day,
       s.id_warehouse, p.id_store, s.id_product,
       COALESCE(sum(o.qty_delta) FILTER (WHERE o.op_type = 'ACCEPT'), 0) AS received_qty,
       COALESCE(-sum(o.qty_delta) FILTER (WHERE o.op_type = 'SHIP'), 0) AS shipped_qty,
       COALESCE(sum(o.qty_delta) FILTER (WHERE o.op_type = 'ADJUST'), 0) AS adjustment_qty,
       sum(o.qty_delta) AS qty_delta, sum(o.reserved_delta) AS reserved_delta
FROM stock_operation o JOIN stock s USING (id_stock) JOIN product p USING (id_product)
GROUP BY 1, 2, 3, 4;

CREATE MATERIALIZED VIEW mv_daily_stock_movement AS
SELECT * FROM v_daily_stock_movement
WITH NO DATA;

CREATE UNIQUE INDEX uq_mv_daily_stock_movement
    ON mv_daily_stock_movement(id_warehouse, id_store, id_product, movement_day);

CREATE TABLE analytics_snapshot_state (
    singleton boolean PRIMARY KEY CHECK (singleton),
    refreshed_at timestamptz
);
INSERT INTO analytics_snapshot_state(singleton) VALUES (true);

-- Обновление запускает владелец или мигратор. Метка фиксируется вместе со снимком.
CREATE FUNCTION fn_refresh_daily_stock_movement(p_concurrently boolean DEFAULT true) RETURNS timestamptz
LANGUAGE plpgsql AS $$
DECLARE v_at timestamptz;
BEGIN
    PERFORM 1 FROM analytics_snapshot_state WHERE singleton FOR UPDATE;
    IF p_concurrently AND (SELECT relispopulated FROM pg_class WHERE oid = 'mv_daily_stock_movement'::regclass) THEN
        REFRESH MATERIALIZED VIEW CONCURRENTLY mv_daily_stock_movement;
    ELSE
        REFRESH MATERIALIZED VIEW mv_daily_stock_movement;
    END IF;
    UPDATE analytics_snapshot_state SET refreshed_at = clock_timestamp() WHERE singleton
    RETURNING refreshed_at INTO v_at;
    RETURN v_at;
END $$;

CREATE FUNCTION warehouse_analytics_refreshed_at() RETURNS timestamptz
LANGUAGE sql STABLE SECURITY DEFINER AS $$
    SELECT refreshed_at FROM analytics_snapshot_state
    WHERE singleton AND (
        pg_has_role(session_user, 'warehouse_owner', 'MEMBER')
        OR warehouse_current_warehouse() IS NOT NULL OR fn_current_store() IS NOT NULL
    );
$$;

-- Сам снимок содержит строки всех складов и магазинов. Защита задаётся здесь,
-- независимо от политик таблиц, использованных при его обновлении.
CREATE FUNCTION warehouse_daily_stock_snapshot(p_warehouse int, p_store int, p_product int, p_before date)
RETURNS SETOF mv_daily_stock_movement
LANGUAGE plpgsql STABLE SECURITY DEFINER AS $$
DECLARE v_admin boolean := pg_has_role(session_user, 'warehouse_owner', 'MEMBER');
        v_warehouse int := warehouse_current_warehouse();
        v_store int := fn_current_store();
BEGIN
    IF NOT (v_admin OR v_warehouse IS NOT NULL OR v_store IS NOT NULL)
       OR warehouse_analytics_refreshed_at() IS NULL THEN
        RETURN;
    END IF;
    RETURN QUERY SELECT m.* FROM mv_daily_stock_movement m
      WHERE (v_admin OR CASE WHEN v_warehouse IS NOT NULL THEN m.id_warehouse = v_warehouse
                            ELSE m.id_store = v_store END)
        AND (p_warehouse IS NULL OR m.id_warehouse = p_warehouse)
        AND (p_store IS NULL OR m.id_store = p_store)
        AND (p_product IS NULL OR m.id_product = p_product)
        AND m.movement_day < p_before;
END $$;

ALTER VIEW v_daily_stock_movement OWNER TO warehouse_owner;
ALTER MATERIALIZED VIEW mv_daily_stock_movement OWNER TO warehouse_owner;
ALTER TABLE analytics_snapshot_state OWNER TO warehouse_owner;
ALTER FUNCTION fn_refresh_daily_stock_movement(boolean) OWNER TO warehouse_owner;
ALTER FUNCTION warehouse_analytics_refreshed_at() OWNER TO warehouse_owner;
ALTER FUNCTION warehouse_daily_stock_snapshot(int,int,int,date) OWNER TO warehouse_owner;

DO $$
DECLARE v_schema name := current_schema();
BEGIN
    EXECUTE format('ALTER FUNCTION fn_refresh_daily_stock_movement(boolean)
                    SET search_path TO pg_catalog,%I,pg_temp', v_schema);
    EXECUTE format('ALTER FUNCTION warehouse_analytics_refreshed_at()
                    SET search_path TO pg_catalog,%I,pg_temp', v_schema);
    EXECUTE format('ALTER FUNCTION warehouse_daily_stock_snapshot(int,int,int,date)
                    SET search_path TO pg_catalog,%I,pg_temp', v_schema);
END $$;

REVOKE ALL ON mv_daily_stock_movement, analytics_snapshot_state
    FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app;
REVOKE ALL ON v_daily_stock_movement FROM PUBLIC;
GRANT SELECT ON v_daily_stock_movement TO warehouse_employee, store_app;

REVOKE EXECUTE ON FUNCTION fn_refresh_daily_stock_movement(boolean),
    warehouse_analytics_refreshed_at(), warehouse_daily_stock_snapshot(int,int,int,date)
    FROM PUBLIC, warehouse_app, warehouse_employee, warehouse_manager, store_app;
GRANT EXECUTE ON FUNCTION warehouse_analytics_refreshed_at(), warehouse_daily_stock_snapshot(int,int,int,date)
    TO warehouse_employee, store_app;
