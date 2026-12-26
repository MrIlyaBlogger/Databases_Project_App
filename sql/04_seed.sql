SET LOCAL TIME ZONE 'Europe/Moscow';

INSERT INTO flowers (name, price) VALUES
    ('Пион розовый', 540), ('Роза персиковая', 280),
    ('Тюльпан белый', 190), ('Гортензия голубая', 650),
    ('Ранункулюс розовый', 340), ('Эустома белая', 290),
    ('Хризантема белая', 260), ('Альстромерия розовая', 220);

INSERT INTO bouquets (name, price) VALUES
    ('Пудра', 4300), ('Облако', 3600), ('Медовый свет', 3700),
    ('Малиновый мусс', 3700), ('Белый сад', 3400), ('Акварель', 6300);

INSERT INTO bouquet_items (bouquet_id, flower_id, quantity) VALUES
    (1, 1, 5), (1, 2, 5), (2, 4, 3), (2, 6, 5),
    (3, 2, 7), (3, 3, 8), (4, 5, 7), (4, 8, 5),
    (5, 7, 5), (5, 3, 5), (5, 6, 3), (6, 4, 3), (6, 1, 5), (6, 2, 5);

INSERT INTO employees (name) VALUES ('Вера Соколова'), ('Денис Климов'), ('Ольга Гусева');
INSERT INTO suppliers (name) VALUES ('Подмосковные теплицы'), ('Флора опт');
INSERT INTO delivery_partners (name, commission_pct, delivery_fee) VALUES
    ('ЦветМаркет', 12.50, 390), ('Букет рядом', 9, 490);

INSERT INTO customers (name, phone)
SELECT (ARRAY['Ирина','Вера','Алина','Ольга','Анна','Алла','Мария','Яна','Диана','Софья'])[1 + (n-1)%10]
       || ' ' || (ARRAY['Миронова','Котова','Ильина','Ким','Петрова','Никитина'])[1 + (n-1)/10],
       '+7999555' || lpad(n::text, 4, '0')
FROM generate_series(1, 60) AS g(n);

CREATE TEMP TABLE seed_lines ON COMMIT DROP AS
SELECT n AS order_id, b.id AS bouquet_id, NULL::bigint AS flower_id,
       CASE WHEN n % 23 = 0 THEN 2 ELSE 1 END AS quantity, b.price
FROM generate_series(1, 490) AS g(n)
JOIN bouquets b ON b.id = 1 + n % 6
WHERE n % 7 NOT IN (0, 1)
UNION ALL
SELECT n, NULL, f.id, 3 + 2 * (n % 5), f.price
FROM generate_series(1, 490) AS g(n)
JOIN flowers f ON f.id = 1 + n % 8
WHERE n % 7 IN (0, 1) OR n % 5 = 0;

WITH totals AS (
    SELECT order_id AS n, sum(quantity * price) AS subtotal
    FROM seed_lines GROUP BY order_id
), sales AS (
    SELECT n, subtotal,
           CASE WHEN n % 10 IN (0, 3, 6) THEN 'store'
                WHEN n % 10 IN (1, 5, 8) THEN 'marketplace' ELSE 'web' END AS channel,
           CASE WHEN n % 10 IN (0, 3, 6) THEN 'store'
                WHEN n % 10 IN (1, 2, 5, 9) THEN 'delivery' ELSE 'pickup' END AS fulfillment,
           (current_date - 99 + (n - 1) / 5 + time '09:00'
            + ((n - 1) % 5) * interval '2 hours')::timestamptz AS created_at
    FROM totals
)
INSERT INTO orders (id, customer_id, employee_id, channel, fulfillment, status, partner_id,
                    external_id, subtotal, commission, created_at, scheduled_at)
SELECT n, CASE WHEN channel <> 'store' OR n % 2 = 1 THEN 1 + (n * 17 + n/13) % 60 END,
       1 + n % 3, channel, fulfillment,
       CASE WHEN channel <> 'store' AND n % 11 = 0 THEN 'cancelled' ELSE 'completed' END,
       p.id, CASE WHEN channel = 'marketplace' THEN 'DEMO-' || n END, subtotal,
       CASE WHEN channel = 'marketplace' THEN round(subtotal * p.commission_pct / 100, 2) ELSE 0 END,
       created_at, CASE WHEN channel <> 'store' THEN created_at + interval '2 hours' END
FROM sales s
LEFT JOIN delivery_partners p ON p.id = 1 + (n / 4) % 2
    AND (channel = 'marketplace' OR fulfillment = 'delivery');

SELECT setval(pg_get_serial_sequence('orders', 'id'), max(id)) FROM orders;

INSERT INTO order_items (order_id, bouquet_id, flower_id, quantity, unit_price)
SELECT order_id, bouquet_id, flower_id, quantity, price FROM seed_lines;

INSERT INTO deliveries (order_id, recipient, phone, address, fee, until_at, delivered_at)
SELECT o.id, c.name, c.phone,
       (ARRAY['ул. Тверская','ул. Покровка','ул. Арбат','Ленинский проспект'])[1 + o.id % 4]
       || ', д. ' || (1 + o.id % 47),
       p.delivery_fee, o.scheduled_at + interval '1 hour',
       CASE WHEN o.status = 'completed'
            THEN o.scheduled_at + (15 + o.id % 51) * interval '1 minute' END
FROM orders o
JOIN customers c ON c.id = o.customer_id
JOIN delivery_partners p ON p.id = o.partner_id
WHERE o.fulfillment = 'delivery';

INSERT INTO payments (order_id, amount, method, status)
SELECT o.id, o.subtotal + coalesce(d.fee, 0),
       CASE WHEN o.channel = 'store' AND o.id % 2 = 0 THEN 'cash' ELSE 'card' END,
       CASE WHEN o.status = 'completed' THEN 'paid' ELSE 'refunded' END
FROM orders o LEFT JOIN deliveries d ON d.order_id = o.id;

CREATE TEMP TABLE seed_stems ON COMMIT DROP AS
SELECT o.id AS order_id, date_trunc('week', o.created_at) AS week_start, o.status,
       coalesce(i.flower_id, bi.flower_id) AS flower_id,
       sum(i.quantity * coalesce(bi.quantity, 1))::integer AS stems
FROM orders o
JOIN order_items i ON i.order_id = o.id
LEFT JOIN bouquet_items bi ON bi.bouquet_id = i.bouquet_id
GROUP BY o.id, coalesce(i.flower_id, bi.flower_id);

INSERT INTO supplies (supplier_id, received_at)
SELECT 1 + extract(week FROM week_start)::int % 2, week_start
FROM seed_stems GROUP BY week_start ORDER BY week_start;

INSERT INTO supply_items (supply_id, flower_id, quantity, unit_cost)
SELECT s.id, f.id, coalesce(sum(t.stems) FILTER (WHERE t.status = 'completed'), 0) + 3,
       round(f.price * 0.55, 2)
FROM seed_stems t
JOIN supplies s ON s.received_at = t.week_start
JOIN flowers f ON f.id = t.flower_id
GROUP BY s.id, f.id;

INSERT INTO inventory_batches (supply_item_id, expires_at, quantity, reserved)
SELECT i.id, s.received_at + interval '8 days', 0, 0
FROM supply_items i JOIN supplies s ON s.id = i.supply_id;

INSERT INTO reservations (order_id, batch_id, quantity, status)
SELECT t.order_id, b.id, t.stems, CASE WHEN t.status = 'completed' THEN 'used' ELSE 'released' END
FROM seed_stems t
JOIN supplies s ON s.received_at = t.week_start
JOIN supply_items i ON i.supply_id = s.id AND i.flower_id = t.flower_id
JOIN inventory_batches b ON b.supply_item_id = i.id;

INSERT INTO write_offs (batch_id, quantity, reason, created_at)
SELECT id, 3, 'Потеря товарного вида', least(expires_at - interval '1 day', now() - interval '6 hours')
FROM inventory_batches;

SELECT receive_supply(1, jsonb_agg(jsonb_build_object(
    'flower_id', id, 'quantity', 80, 'unit_cost', round(price * 0.51, 2),
    'expires_at', now() + interval '3 days'
) ORDER BY id)) FROM flowers;
SELECT receive_supply(2, jsonb_agg(jsonb_build_object(
    'flower_id', id, 'quantity', 400, 'unit_cost', round(price * 0.56, 2),
    'expires_at', now() + interval '14 days'
) ORDER BY id)) FROM flowers;

SELECT create_order(jsonb_build_object(
    'channel', 'web', 'fulfillment', 'pickup', 'method', 'card',
    'customer', jsonb_build_object('name', name, 'phone', phone),
    'scheduled_at', current_date + time '13:00' + interval '1 day',
    'items', '[{"bouquet_id": 1, "quantity": 1}]'::jsonb
)) FROM customers WHERE id = 1;
SELECT create_order(jsonb_build_object(
    'channel', 'marketplace', 'fulfillment', 'delivery', 'method', 'card',
    'partner_id', 1, 'external_id', 'DEMO-SHIPPING',
    'customer', jsonb_build_object('name', name, 'phone', phone),
    'scheduled_at', current_date + time '15:00' + interval '1 day',
    'delivery', jsonb_build_object('recipient', name, 'phone', phone, 'address', 'Новинский б-р, д. 8',
                                   'until_at', current_date + time '17:00' + interval '1 day'),
    'items', '[{"bouquet_id": 3, "quantity": 1}]'::jsonb
)) FROM customers WHERE id = 2;
