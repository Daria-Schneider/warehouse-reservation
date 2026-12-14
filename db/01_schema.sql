-- =====================================================================
-- Сервис управления складским учётом и резервированием
-- 01. Схема: таблицы, ограничения, индексы, представления
-- PostgreSQL 16
-- =====================================================================

-- ---------- Справочники (D1) ----------
CREATE TABLE warehouse (
    id_warehouse INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code         VARCHAR(20)  NOT NULL UNIQUE,
    name         VARCHAR(100) NOT NULL,
    address      VARCHAR(255) NOT NULL
);

CREATE TABLE store (
    id_store        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name            VARCHAR(150) NOT NULL,
    inn             VARCHAR(12)  NOT NULL UNIQUE,
    email           VARCHAR(150) NOT NULL,
    phone           VARCHAR(30),
    min_ship_qty    INT NOT NULL DEFAULT 1  CHECK (min_ship_qty > 0),   -- BR-7
    ship_deadline_h INT NOT NULL DEFAULT 48 CHECK (ship_deadline_h > 0) -- BR-7
);

CREATE TABLE employee (
    id_employee  INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_warehouse INT NOT NULL REFERENCES warehouse(id_warehouse),
    full_name    VARCHAR(150) NOT NULL,
    role         VARCHAR(10)  NOT NULL CHECK (role IN ('employee','manager')),
    is_active    BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE product (
    id_product INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_store   INT NOT NULL REFERENCES store(id_store),        -- владелец (BR-2)
    sku        VARCHAR(50)  NOT NULL,                          -- артикул (BR-3)
    name       VARCHAR(200) NOT NULL,
    unit       VARCHAR(10)  NOT NULL DEFAULT 'шт',
    UNIQUE (id_store, sku)
);

CREATE TABLE destination (
    id_destination INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dest_type      VARCHAR(10)  NOT NULL CHECK (dest_type IN ('ПВЗ','Склад')),
    name           VARCHAR(150) NOT NULL,
    address        VARCHAR(255) NOT NULL
);

-- ---------- Остатки (D2) ----------
CREATE TABLE stock (
    id_stock     INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_warehouse INT NOT NULL REFERENCES warehouse(id_warehouse),
    id_product   INT NOT NULL REFERENCES product(id_product),
    qty          INT NOT NULL DEFAULT 0,
    reserved     INT NOT NULL DEFAULT 0,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id_warehouse, id_product),
    CONSTRAINT ck_stock_balance CHECK (qty >= 0 AND reserved >= 0 AND reserved <= qty)  -- BR-1
);

-- ---------- Поставки (D3) ----------
CREATE TABLE supply_notice (
    id_notice     INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_store      INT NOT NULL REFERENCES store(id_store),
    supplier_name VARCHAR(150) NOT NULL,
    id_warehouse  INT NOT NULL REFERENCES warehouse(id_warehouse),
    expected_date DATE NOT NULL,
    status        VARCHAR(15) NOT NULL DEFAULT 'Пришло'
                  CHECK (status IN ('Пришло','Выполнено','Просрочено')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    accepted_at   TIMESTAMPTZ,
    id_employee   INT REFERENCES employee(id_employee)
);

CREATE TABLE supply_item (
    id_notice    INT NOT NULL REFERENCES supply_notice(id_notice),
    id_product   INT NOT NULL REFERENCES product(id_product),
    expected_qty INT NOT NULL CHECK (expected_qty > 0),
    accepted_qty INT CHECK (accepted_qty >= 0),
    PRIMARY KEY (id_notice, id_product)
);

-- ---------- Запросы и резервы (D4) ----------
-- req_type: pick (сборка) | ship | wait | cancel (инструкции магазина)
CREATE TABLE request (
    id_request        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_store          INT NOT NULL REFERENCES store(id_store),
    req_type          VARCHAR(10) NOT NULL CHECK (req_type IN ('pick','ship','wait','cancel')),
    id_parent_request INT REFERENCES request(id_request),
    id_destination    INT REFERENCES destination(id_destination),   -- только для ship
    status            VARCHAR(15) NOT NULL DEFAULT 'В работе'
                      CHECK (status IN ('В работе','Выполнен','Отклонён')),
    id_employee       INT REFERENCES employee(id_employee),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_request_parent CHECK ((req_type = 'pick') = (id_parent_request IS NULL)),
    CONSTRAINT ck_request_dest   CHECK ((req_type = 'ship') = (id_destination IS NOT NULL))
);

-- ДОПОЛНЕНИЕ к схеме из записки: позиции запроса на сборку (до проверки резервов нет)
CREATE TABLE request_item (
    id_request  INT NOT NULL REFERENCES request(id_request),
    id_product  INT NOT NULL REFERENCES product(id_product),
    ordered_qty INT NOT NULL CHECK (ordered_qty > 0),
    PRIMARY KEY (id_request, id_product)
);

CREATE TABLE reservation (
    id_reservation      INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_request          INT NOT NULL REFERENCES request(id_request),
    id_stock            INT NOT NULL REFERENCES stock(id_stock),
    ordered_qty         INT NOT NULL CHECK (ordered_qty > 0),          -- N
    reserved_qty        INT NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0), -- M
    shipped_qty         INT NOT NULL DEFAULT 0 CHECK (shipped_qty >= 0),
    status              VARCHAR(15) NOT NULL DEFAULT 'Зарезервировано'
                        CHECK (status IN ('Зарезервировано','Отгружено','Отменено')),
    id_decision_request INT REFERENCES request(id_request),            -- последняя инструкция магазина
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id_request, id_stock),
    CONSTRAINT ck_res_qty CHECK (reserved_qty <= ordered_qty AND shipped_qty <= reserved_qty)
);

-- ---------- Накладные (D5) ----------
CREATE TABLE shipment (
    id_shipment    INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_store       INT NOT NULL REFERENCES store(id_store),            -- владелец товара в накладной
    id_request     INT REFERENCES request(id_request),                 -- инструкция «отгрузить»; NULL при ручном оформлении из резервов
    id_destination INT NOT NULL REFERENCES destination(id_destination),
    id_employee    INT NOT NULL REFERENCES employee(id_employee),
    dest_address   VARCHAR(255) NOT NULL,                              -- адрес на момент оформления
    status         VARCHAR(15) NOT NULL DEFAULT 'Сформирована'
                   CHECK (status IN ('Сформирована','Собрана','Отгружена','Отменена')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    shipped_at     TIMESTAMPTZ
);

CREATE TABLE shipment_item (
    id_shipment    INT NOT NULL REFERENCES shipment(id_shipment),
    id_reservation INT NOT NULL REFERENCES reservation(id_reservation),
    qty            INT NOT NULL CHECK (qty > 0),
    PRIMARY KEY (id_shipment, id_reservation)
);

-- ---------- Отчёты (D6) ----------
CREATE TABLE report (
    id_report   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_store    INT NOT NULL REFERENCES store(id_store),
    report_type VARCHAR(30) NOT NULL,
    id_request  INT REFERENCES request(id_request),
    id_notice   INT REFERENCES supply_notice(id_notice),
    id_employee INT REFERENCES employee(id_employee),
    content     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- Журналы (D7) ----------
CREATE TABLE stock_operation (
    id_operation   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id_stock       INT NOT NULL REFERENCES stock(id_stock),
    id_employee    INT REFERENCES employee(id_employee),
    op_type        VARCHAR(20) NOT NULL
                   CHECK (op_type IN ('ACCEPT','RESERVE','AUTO_RESERVE','RELEASE','RELEASE_EXPIRED','SHIP','ADJUST')),
    qty_delta      INT NOT NULL DEFAULT 0,
    reserved_delta INT NOT NULL DEFAULT 0,
    id_notice      INT REFERENCES supply_notice(id_notice),
    id_reservation INT REFERENCES reservation(id_reservation),
    id_shipment    INT REFERENCES shipment(id_shipment),
    reason         TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_op_nonzero CHECK (qty_delta <> 0 OR reserved_delta <> 0)  -- как quantity_delta <> 0 в журнале движений
);

CREATE TABLE status_transition (
    entity      VARCHAR(30) NOT NULL,
    from_status VARCHAR(15) NOT NULL,
    to_status   VARCHAR(15) NOT NULL,
    PRIMARY KEY (entity, from_status, to_status)
);

CREATE TABLE audit_log (
    id_audit   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_name VARCHAR(50) NOT NULL,
    operation  VARCHAR(10) NOT NULL,
    row_id     TEXT,
    old_data   JSONB,
    new_data   JSONB,
    changed_by INT,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- Граф допустимых статусов (BR-4, таблица 5 записки) ----------
INSERT INTO status_transition(entity, from_status, to_status) VALUES
 ('supply_notice','Пришло','Выполнено'),
 ('supply_notice','Пришло','Просрочено'),
 ('request','В работе','Выполнен'),
 ('request','В работе','Отклонён'),
 ('reservation','Зарезервировано','Отгружено'),
 ('reservation','Зарезервировано','Отменено'),
 ('shipment','Сформирована','Собрана'),
 ('shipment','Собрана','Отгружена'),
 ('shipment','Сформирована','Отменена'),
 ('shipment','Собрана','Отменена');

-- ---------- Индексы ----------
CREATE INDEX ix_product_store      ON product(id_store);
CREATE INDEX ix_stock_product      ON stock(id_product);
CREATE INDEX ix_supply_store       ON supply_notice(id_store);
CREATE INDEX ix_supply_status_date ON supply_notice(status, expected_date);
CREATE INDEX ix_request_store      ON request(id_store);
CREATE INDEX ix_request_parent     ON request(id_parent_request);
CREATE INDEX ix_reservation_req    ON reservation(id_request);
CREATE INDEX ix_reservation_fifo   ON reservation(id_stock, status, created_at);
CREATE INDEX ix_shipment_req       ON shipment(id_request);
CREATE INDEX ix_shipitem_res       ON shipment_item(id_reservation);
CREATE INDEX ix_report_store       ON report(id_store, created_at DESC);
CREATE INDEX ix_op_stock           ON stock_operation(id_stock, created_at);
CREATE INDEX ix_audit_table        ON audit_log(table_name, changed_at DESC);

-- ---------- Представления ----------
-- Производная величина: доступное количество = qty - reserved (раздел 2.4 записки)
CREATE VIEW stock_available AS
SELECT id_stock, id_warehouse, id_product, qty, reserved, (qty - reserved) AS available
FROM stock;

-- Резервы с вычисленной нехваткой (N - M)
CREATE VIEW v_reservation_state AS
SELECT r.id_reservation, r.id_request, r.id_stock, r.ordered_qty, r.reserved_qty, r.shipped_qty,
       (r.ordered_qty - r.reserved_qty) AS shortage,
       (r.reserved_qty < r.ordered_qty) AS is_partial,
       r.status, r.created_at,
       p.id_product, p.sku, p.name AS product_name, p.id_store, s.id_warehouse
FROM reservation r
JOIN stock s   ON s.id_stock = r.id_stock
JOIN product p ON p.id_product = s.id_product;

-- Условие отгрузки BR-7 для запроса на сборку:
-- зарезервировано >= min_ship_qty магазина ИЛИ с момента запроса прошло ship_deadline_h
CREATE FUNCTION fn_ship_condition(p_pick_request INT) RETURNS BOOLEAN
LANGUAGE sql STABLE AS $$
    SELECT (COALESCE(SUM(r.reserved_qty), 0) >= s.min_ship_qty)
        OR (now() >= q.created_at + make_interval(hours => s.ship_deadline_h))
    FROM request q
    JOIN store s ON s.id_store = q.id_store
    LEFT JOIN reservation r ON r.id_request = q.id_request AND r.status = 'Зарезервировано'
    WHERE q.id_request = p_pick_request
    GROUP BY s.min_ship_qty, s.ship_deadline_h, q.created_at
$$;

-- Задачи сотруднику: инструкции «отгрузить», по которым условие BR-7 выполнено, а накладной ещё нет
CREATE VIEW v_ship_tasks AS
SELECT i.id_request AS id_instruction, i.id_parent_request AS id_pick_request, i.id_store,
       st.name AS store_name, i.id_destination, d.name AS destination_name, i.created_at,
       (SELECT COALESCE(SUM(r.reserved_qty),0) FROM reservation r
         WHERE r.id_request = i.id_parent_request AND r.status = 'Зарезервировано') AS reserved_total
FROM request i
JOIN store st ON st.id_store = i.id_store
JOIN destination d ON d.id_destination = i.id_destination
WHERE i.req_type = 'ship' AND i.status = 'В работе'
  AND fn_ship_condition(i.id_parent_request)
  AND NOT EXISTS (SELECT 1 FROM shipment sh WHERE sh.id_request = i.id_request
                  AND sh.status IN ('Сформирована','Собрана'));

-- Резервы, у которых истёк срок отгрузки магазина (BR-5: сам резерв автоматически не снимается)
CREATE VIEW v_overdue_reservations AS
SELECT r.id_reservation, r.id_request, st.name AS store_name, p.sku, r.reserved_qty,
       q.created_at AS requested_at,
       q.created_at + make_interval(hours => st.ship_deadline_h) AS deadline
FROM reservation r
JOIN request q ON q.id_request = r.id_request
JOIN store st ON st.id_store = q.id_store
JOIN stock s ON s.id_stock = r.id_stock
JOIN product p ON p.id_product = s.id_product
WHERE r.status = 'Зарезервировано' AND r.reserved_qty > 0
  AND now() > q.created_at + make_interval(hours => st.ship_deadline_h);

-- Сверка остатка с журналом (FR-12, A5.3): сумма дельт журнала должна равняться остатку
CREATE VIEW v_stock_reconciliation AS
SELECT s.id_stock, s.id_warehouse, s.id_product, s.qty, s.reserved,
       COALESCE(o.q, 0) AS qty_by_journal, COALESCE(o.r, 0) AS reserved_by_journal,
       (s.qty <> COALESCE(o.q, 0) OR s.reserved <> COALESCE(o.r, 0)) AS mismatch
FROM stock s
LEFT JOIN (SELECT id_stock, SUM(qty_delta) AS q, SUM(reserved_delta) AS r
           FROM stock_operation GROUP BY id_stock) o USING (id_stock);
