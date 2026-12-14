-- Один раз на целевой базе, от имени администратора PostgreSQL.
-- Пароли LOGIN-ролей задаются отдельно командой \password.
BEGIN;

DO $$
DECLARE v_role name;
BEGIN
    FOREACH v_role IN ARRAY ARRAY['warehouse_owner','warehouse_migrator','warehouse_app',
                                  'warehouse_employee','warehouse_manager','store_app'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
            EXECUTE format('CREATE ROLE %I %s NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
                v_role, CASE WHEN v_role IN ('warehouse_migrator','warehouse_app') THEN 'LOGIN' ELSE 'NOLOGIN' END);
        ELSIF EXISTS (
            SELECT 1 FROM pg_roles WHERE rolname = v_role AND
                (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                 OR rolcanlogin IS DISTINCT FROM (v_role IN ('warehouse_migrator','warehouse_app')))
        ) THEN
            RAISE EXCEPTION 'Существующая роль % имеет неожиданные привилегии', v_role;
        END IF;
    END LOOP;
END $$;

GRANT warehouse_owner TO warehouse_migrator WITH INHERIT TRUE, SET TRUE;
-- Старый пользователь нужен только для первоначального перехода с прежней схемы.
GRANT warehouse_owner TO warehouse WITH INHERIT TRUE, SET TRUE;
GRANT warehouse_employee TO warehouse_manager WITH INHERIT TRUE, SET FALSE;
GRANT warehouse_manager TO warehouse_app WITH INHERIT TRUE, SET FALSE;

CREATE SCHEMA IF NOT EXISTS warehouse_crypto AUTHORIZATION warehouse_owner;
REVOKE ALL ON SCHEMA warehouse_crypto FROM PUBLIC;
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA warehouse_crypto;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'pgcrypto' AND n.nspname = 'warehouse_crypto'
    ) THEN
        RAISE EXCEPTION 'pgcrypto уже установлен вне warehouse_crypto; установка ролей отменена';
    END IF;
END $$;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA warehouse_crypto FROM PUBLIC;
GRANT EXECUTE ON FUNCTION warehouse_crypto.crypt(text,text),
    warehouse_crypto.gen_salt(text,integer) TO warehouse_owner;
ALTER DEFAULT PRIVILEGES FOR ROLE warehouse_owner, warehouse_migrator
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

COMMIT;
