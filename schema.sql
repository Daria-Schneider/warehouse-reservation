-- Складской учёт с резервированием товара
-- Схема БД (PostgreSQL 16), версия 1

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Справочники 

CREATE TABLE product_category (
    category_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         VARCHAR(100) NOT NULL UNIQUE,
    parent_id    BIGINT REFERENCES product_category(category_id) ON DELETE RESTRICT,
    CHECK (parent_id IS NULL OR parent_id <> category_id)
);

CREATE TABLE product (
    product_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku          VARCHAR(30) NOT NULL UNIQUE,
    name         VARCHAR(200) NOT NULL,
    category_id  BIGINT NOT NULL REFERENCES product_category(category_id) ON DELETE RESTRICT,
    unit         VARCHAR(10) NOT NULL DEFAULT 'шт',
    is_active    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (unit IN ('шт', 'кг', 'л', 'м', 'уп'))
);

-- Связь 1:1 с product
CREATE TABLE product_details (
    product_id       BIGINT PRIMARY KEY REFERENCES product(product_id) ON DELETE CASCADE,
    weight_kg        NUMERIC(8,3) CHECK (weight_kg > 0),
    length_cm        NUMERIC(7,1) CHECK (length_cm > 0),
    width_cm         NUMERIC(7,1) CHECK (width_cm > 0),
    height_cm        NUMERIC(7,1) CHECK (height_cm > 0),
    shelf_life_days  INTEGER CHECK (shelf_life_days > 0)
);

-- История цен (SCD Type 2, периоды действия)
CREATE TABLE product_price (
    price_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id  BIGINT NOT NULL REFERENCES product(product_id) ON DELETE RESTRICT,
    price       NUMERIC(12,2) NOT NULL CHECK (price >= 0),
    valid_from  TIMESTAMPTZ NOT NULL,
    valid_to    TIMESTAMPTZ,
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT product_price_no_overlap EXCLUDE USING gist (
        product_id WITH =,
        tstzrange(valid_from, valid_to, '[)') WITH &&
    )
);

CREATE TABLE supplier (
    supplier_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         VARCHAR(200) NOT NULL,
    inn          VARCHAR(12) NOT NULL UNIQUE CHECK (inn ~ '^([0-9]{10}|[0-9]{12})$'),
    phone        VARCHAR(20),
    email        VARCHAR(100)
);

-- Связь M:N поставщик ↔ товар
CREATE TABLE supplier_product (
    supplier_id     BIGINT NOT NULL REFERENCES supplier(supplier_id) ON DELETE CASCADE,
    product_id      BIGINT NOT NULL REFERENCES product(product_id) ON DELETE RESTRICT,
    supplier_sku    VARCHAR(50),
    purchase_price  NUMERIC(12,2) NOT NULL CHECK (purchase_price >= 0),
    PRIMARY KEY (supplier_id, product_id)
);

CREATE TABLE warehouse (
    warehouse_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code          VARCHAR(10) NOT NULL UNIQUE,
    name          VARCHAR(100) NOT NULL,
    address       TEXT NOT NULL,
    is_active     BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE employee (
    employee_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    full_name     VARCHAR(150) NOT NULL,
    position      VARCHAR(50) NOT NULL,
    warehouse_id  BIGINT REFERENCES warehouse(warehouse_id) ON DELETE SET NULL,
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    CHECK (position IN ('storekeeper', 'manager', 'admin'))
);

CREATE TABLE customer (
    customer_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name           VARCHAR(200) NOT NULL,
    customer_type  VARCHAR(10) NOT NULL CHECK (customer_type IN ('person', 'company')),
    phone          VARCHAR(20),
    email          VARCHAR(100) UNIQUE
);

-- Резервирование

CREATE TABLE reservation (
    reservation_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id     BIGINT NOT NULL REFERENCES customer(customer_id) ON DELETE RESTRICT,
    warehouse_id    BIGINT NOT NULL REFERENCES warehouse(warehouse_id) ON DELETE RESTRICT,
    created_by      BIGINT NOT NULL REFERENCES employee(employee_id) ON DELETE RESTRICT,
    status          VARCHAR(10) NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'fulfilled', 'cancelled', 'expired')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    closed_at       TIMESTAMPTZ,
    CHECK (expires_at > created_at),
    CHECK ((status = 'active') = (closed_at IS NULL))
);

CREATE TABLE reservation_item (
    reservation_id  BIGINT NOT NULL REFERENCES reservation(reservation_id) ON DELETE CASCADE,
    product_id      BIGINT NOT NULL REFERENCES product(product_id) ON DELETE RESTRICT,
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    fulfilled_qty   INTEGER NOT NULL DEFAULT 0 CHECK (fulfilled_qty >= 0),
    unit_price      NUMERIC(12,2) NOT NULL CHECK (unit_price >= 0),
    PRIMARY KEY (reservation_id, product_id),
    CHECK (fulfilled_qty <= quantity)
);

-- Учёт движений 

CREATE TABLE stock_operation (
    operation_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operation_type   VARCHAR(15) NOT NULL
                     CHECK (operation_type IN ('receipt', 'shipment', 'transfer', 'adjustment', 'write_off')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    employee_id      BIGINT NOT NULL REFERENCES employee(employee_id) ON DELETE RESTRICT,
    supplier_id      BIGINT REFERENCES supplier(supplier_id) ON DELETE RESTRICT,
    reservation_id   BIGINT REFERENCES reservation(reservation_id) ON DELETE RESTRICT,
    corrects_operation_id BIGINT REFERENCES stock_operation(operation_id) ON DELETE RESTRICT,
    reason           TEXT,
    CHECK ((operation_type = 'receipt')  = (supplier_id IS NOT NULL)),
    CHECK ((operation_type = 'shipment') = (reservation_id IS NOT NULL)),
    CHECK (operation_type NOT IN ('adjustment', 'write_off') OR reason IS NOT NULL)
);

CREATE TABLE stock_entry (
    entry_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operation_id    BIGINT NOT NULL REFERENCES stock_operation(operation_id) ON DELETE RESTRICT,
    warehouse_id    BIGINT NOT NULL REFERENCES warehouse(warehouse_id) ON DELETE RESTRICT,
    product_id      BIGINT NOT NULL REFERENCES product(product_id) ON DELETE RESTRICT,
    quantity_delta  INTEGER NOT NULL CHECK (quantity_delta <> 0)
);

-- Производное представление: текущие остатки (контролируемая избыточность)
CREATE TABLE stock_balance (
    warehouse_id  BIGINT NOT NULL REFERENCES warehouse(warehouse_id) ON DELETE RESTRICT,
    product_id    BIGINT NOT NULL REFERENCES product(product_id) ON DELETE RESTRICT,
    on_hand       INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved      INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (warehouse_id, product_id),
    CHECK (reserved <= on_hand)
);

-- Служебные таблицы 

CREATE TABLE reservation_status_history (
    history_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reservation_id  BIGINT NOT NULL REFERENCES reservation(reservation_id) ON DELETE CASCADE,
    old_status      VARCHAR(10),
    new_status      VARCHAR(10) NOT NULL,
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    audit_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_name  TEXT NOT NULL,
    operation   CHAR(1) NOT NULL CHECK (operation IN ('I', 'U', 'D')),
    row_pk      TEXT NOT NULL,
    old_data    JSONB,
    new_data    JSONB,
    changed_by  TEXT NOT NULL DEFAULT current_user,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Журнал движений: только добавление
CREATE FUNCTION forbid_ledger_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Таблица % ведётся только на добавление; используйте корректирующую операцию', TG_TABLE_NAME
        USING ERRCODE = 'P0001';
END $$;

CREATE TRIGGER stock_entry_append_only
    BEFORE UPDATE OR DELETE ON stock_entry
    FOR EACH ROW EXECUTE FUNCTION forbid_ledger_change();

CREATE TRIGGER stock_operation_append_only
    BEFORE UPDATE OR DELETE ON stock_operation
    FOR EACH ROW EXECUTE FUNCTION forbid_ledger_change();

-- Индексы под внешние ключи и типовые запросы
CREATE INDEX stock_entry_wh_prod_idx      ON stock_entry(warehouse_id, product_id);
CREATE INDEX stock_entry_operation_idx    ON stock_entry(operation_id);
CREATE INDEX reservation_active_exp_idx   ON reservation(expires_at) WHERE status = 'active';
CREATE INDEX reservation_item_product_idx ON reservation_item(product_id);
CREATE INDEX product_category_idx         ON product(category_id);
