-- Дополнительные LOGIN-роли только для проверки матрицы прав.
-- Выполняется администратором в warehouse_test после prepare_access.sql.
BEGIN;
DO $$
DECLARE v_role name;
BEGIN
    IF current_database() <> 'warehouse_test' THEN
        RAISE EXCEPTION 'Тестовые роли настраиваются только из warehouse_test';
    END IF;
    FOREACH v_role IN ARRAY ARRAY['warehouse_test_shop_a','warehouse_test_shop_b',
                                  'warehouse_test_employee','warehouse_test_manager'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=v_role) THEN
            EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', v_role);
        ELSIF EXISTS (
            SELECT 1 FROM pg_roles WHERE rolname=v_role AND
                (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'Тестовая роль % имеет неожиданные привилегии', v_role;
        END IF;
        EXECUTE format('ALTER ROLE %I LOGIN', v_role);
    END LOOP;
END $$;
GRANT store_app TO warehouse_test_shop_a, warehouse_test_shop_b WITH INHERIT TRUE, SET FALSE;
GRANT warehouse_employee TO warehouse_test_employee WITH INHERIT TRUE, SET FALSE;
GRANT warehouse_manager TO warehouse_test_manager WITH INHERIT TRUE, SET FALSE;
COMMIT;
