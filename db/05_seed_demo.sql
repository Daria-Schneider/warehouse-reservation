-- =====================================================================
-- 05. Демо-данные (выполнять только на чистой БД: id начинаются с 1).
-- Начальные остатки вносятся штатно — через поставку и приёмку,
-- поэтому журнал stock_operation сразу согласован с остатками.
-- =====================================================================
INSERT INTO warehouse(code, name, address) VALUES
 ('MSK-1', 'Склад Москва-1',          'Москва, ул. Складская, 1'),
 ('SPB-1', 'Склад Санкт-Петербург-1', 'Санкт-Петербург, Индустриальный пр., 12');

INSERT INTO store(name, inn, email, phone, min_ship_qty, ship_deadline_h) VALUES
 ('ИМ «Техно-Лето»',   '7701234567', 'orders@techno-leto.example', '+7 495 000-00-01', 5, 48),
 ('ООО «Книжный двор»', '7807654321', 'shop@bookyard.example',      '+7 812 000-00-02', 3, 24);

INSERT INTO employee(id_warehouse, full_name, role) VALUES
 (1, 'Иванов Пётр',     'employee'),
 (1, 'Петрова Анна',    'manager'),
 (2, 'Сидоров Алексей', 'employee');

INSERT INTO product(id_store, sku, name) VALUES
 (1, 'TL-001', 'Наушники беспроводные'),
 (1, 'TL-002', 'Зарядное устройство 65 Вт'),
 (1, 'TL-003', 'Кабель USB-C 1 м'),
 (2, 'BD-001', 'Роман «Дом на набережной»'),
 (2, 'BD-002', 'Блокнот А5 в линейку');

INSERT INTO destination(dest_type, name, address) VALUES
 ('ПВЗ',   'ПВЗ Тверская',        'Москва, ул. Тверская, 10'),
 ('ПВЗ',   'ПВЗ Невский',         'Санкт-Петербург, Невский пр., 50'),
 ('Склад', 'Региональный склад Казань', 'Казань, ул. Тихая, 5');

-- Поставка магазина №1 (склад MSK-1) и её приёмка сотрудником №1
SELECT fn_create_supply(1, 1, 1, 'ООО «Поставка-Центр»', current_date,
    '[{"product_id":1,"qty":20},{"product_id":2,"qty":10},{"product_id":3,"qty":3}]'::jsonb);
SELECT fn_accept_supply(1, 1,
    '[{"product_id":1,"accepted_qty":20},{"product_id":2,"accepted_qty":10},{"product_id":3,"accepted_qty":3}]'::jsonb);

-- Поставка магазина №2
SELECT fn_create_supply(1, 2, 1, 'ИП Книжников', current_date,
    '[{"product_id":4,"qty":15},{"product_id":5,"qty":30}]'::jsonb);
SELECT fn_accept_supply(1, 2,
    '[{"product_id":4,"accepted_qty":15},{"product_id":5,"accepted_qty":30}]'::jsonb);

-- Ожидаемая поставка для демонстрации приёмки
SELECT fn_create_supply(1, 1, 1, 'ООО «Поставка-Центр»', current_date + 3,
    '[{"product_id":3,"qty":50}]'::jsonb);
