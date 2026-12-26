CREATE MATERIALIZED VIEW report_1 AS
WITH weekly AS (
    SELECT date_trunc('week', created_at AT TIME ZONE 'Europe/Moscow')::date AS week_start,
           channel,
           count(*) FILTER (WHERE status = 'completed') AS sales,
           count(*) FILTER (WHERE status = 'cancelled') AS cancellations,
           coalesce(sum(subtotal) FILTER (WHERE status = 'completed'), 0) AS gross,
           coalesce(sum(commission) FILTER (WHERE status = 'completed'), 0) AS fees
    FROM orders
    WHERE status IN ('completed', 'cancelled')
    GROUP BY 1, 2
), trend AS (
    SELECT *, gross - fees AS net,
           lag(gross - fees) OVER by_channel AS previous_net,
           lag(week_start) OVER by_channel AS previous_week
    FROM weekly
    WINDOW by_channel AS (PARTITION BY channel ORDER BY week_start)
)
SELECT week_start AS "Неделя",
       CASE channel WHEN 'store' THEN 'Касса' WHEN 'web' THEN 'Сайт'
                    WHEN 'marketplace' THEN 'Маркетплейс' END AS "Канал",
       sales AS "Продажи", cancellations AS "Отмены", gross AS "Выручка, ₽",
       fees AS "Комиссия, ₽", net AS "После комиссии, ₽",
       CASE WHEN week_start - previous_week = 7
            THEN round(100 * (net - previous_net) / nullif(previous_net, 0), 1)
       END AS "К прошлой неделе, %"
FROM trend ORDER BY 1 DESC, 2;

CREATE UNIQUE INDEX report_1_week_channel ON report_1 ("Неделя", "Канал");

CREATE FUNCTION refresh_sales() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$
    REFRESH MATERIALIZED VIEW public.report_1;
$$;
REVOKE ALL ON FUNCTION refresh_sales() FROM PUBLIC;

CREATE VIEW report_2 AS
WITH delivered AS (
    SELECT date_trunc('month', d.until_at AT TIME ZONE 'Europe/Moscow')::date AS month_start,
           o.partner_id, d.fee,
           extract(epoch FROM d.delivered_at - d.until_at) / 60 AS lateness
    FROM deliveries d JOIN orders o ON o.id = d.order_id
    WHERE o.status = 'completed' AND d.delivered_at IS NOT NULL
), monthly AS (
    SELECT month_start, partner_id, count(*) AS deliveries,
           count(*) FILTER (WHERE lateness > 0) AS late,
           round(avg(lateness) FILTER (WHERE lateness > 0), 1) AS mean_delay,
           sum(fee) AS fees
    FROM delivered GROUP BY month_start, partner_id
)
SELECT m.month_start AS "Месяц", p.name AS "Партнёр", m.deliveries AS "Доставлено",
       m.late AS "Опозданий", round(100.0 * m.late / m.deliveries, 1) AS "Опоздания, %",
       coalesce(m.mean_delay, 0) AS "Среднее опоздание, мин", m.fees AS "Доставка, ₽"
FROM monthly m JOIN delivery_partners p ON p.id = m.partner_id
ORDER BY 1 DESC, 5, 2;

CREATE VIEW report_3 AS
SELECT dense_rank() OVER (ORDER BY sum(i.quantity) DESC) AS "Место",
       b.name AS "Букет", sum(i.quantity) AS "Продано, шт.",
       sum(i.quantity * i.unit_price) AS "Сумма, ₽"
FROM bouquets b
JOIN order_items i ON i.bouquet_id = b.id
JOIN orders o ON o.id = i.order_id
WHERE o.status = 'completed'
GROUP BY b.id ORDER BY 1, 2;

CREATE VIEW report_4 AS
SELECT date_trunc('week', o.created_at AT TIME ZONE 'Europe/Moscow')::date AS "Неделя",
       f.name AS "Цветок", count(DISTINCT r.order_id) AS "Заказов",
       sum(r.quantity) AS "Стеблей", sum(r.quantity * si.unit_cost) AS "Себестоимость, ₽"
FROM reservations r
JOIN orders o ON o.id = r.order_id
JOIN inventory_batches b ON b.id = r.batch_id
JOIN supply_items si ON si.id = b.supply_item_id
JOIN flowers f ON f.id = si.flower_id
WHERE r.status = 'used'
GROUP BY 1, f.id ORDER BY 1 DESC, 4 DESC, 2;

CREATE VIEW report_5 AS
SELECT f.name AS "Цветок",
       coalesce(sum(b.quantity - b.reserved) FILTER (WHERE b.expires_at > now()), 0) AS "Доступно",
       coalesce(sum(b.reserved), 0) AS "В резерве",
       coalesce(sum(b.quantity) FILTER (WHERE b.expires_at <= now()), 0) AS "Просрочено",
       min(b.expires_at AT TIME ZONE 'Europe/Moscow') FILTER
           (WHERE b.quantity > b.reserved AND b.expires_at > now()) AS "Ближайший срок, МСК"
FROM flowers f
LEFT JOIN supply_items si ON si.flower_id = f.id
LEFT JOIN inventory_batches b ON b.supply_item_id = si.id
GROUP BY f.id ORDER BY 2, 1;

CREATE VIEW report_6 AS
SELECT o.id AS "Заказ", o.scheduled_at AT TIME ZONE 'Europe/Moscow' AS "Срок, МСК",
       CASE o.fulfillment WHEN 'pickup' THEN 'Самовывоз' ELSE 'Доставка' END AS "Получение",
       c.name AS "Покупатель", p.name AS "Партнёр",
       CASE o.status WHEN 'new' THEN 'Новый' WHEN 'assembling' THEN 'Собирается'
                     WHEN 'ready' THEN 'Готов' END AS "Статус"
FROM orders o
JOIN customers c ON c.id = o.customer_id
LEFT JOIN delivery_partners p ON p.id = o.partner_id
WHERE o.status IN ('new', 'assembling', 'ready')
ORDER BY o.scheduled_at, o.id;

CREATE VIEW report_7 AS
SELECT c.id AS "Код", c.name AS "Покупатель", count(*) AS "Покупок",
       sum(o.subtotal) AS "Сумма, ₽", round(avg(o.subtotal), 2) AS "Средний чек, ₽",
       max(o.created_at AT TIME ZONE 'Europe/Moscow')::date AS "Последняя покупка"
FROM customers c JOIN orders o ON o.customer_id = c.id
WHERE o.status = 'completed'
GROUP BY c.id HAVING count(*) >= 2
ORDER BY 3 DESC, 4 DESC, 1;

CREATE VIEW report_8 AS
SELECT f.name AS "Цветок", sum(b.quantity - b.reserved) AS "Без продаж за сутки, шт.",
       min(b.expires_at AT TIME ZONE 'Europe/Moscow') AS "Годен до, МСК"
FROM flowers f
JOIN supply_items si ON si.flower_id = f.id
JOIN inventory_batches b ON b.supply_item_id = si.id
WHERE b.quantity > b.reserved AND b.expires_at > now()
  AND NOT EXISTS (
      SELECT 1
      FROM reservations r
      JOIN orders o ON o.id = r.order_id
      JOIN inventory_batches sold ON sold.id = r.batch_id
      JOIN supply_items source ON source.id = sold.supply_item_id
      WHERE source.flower_id = f.id AND r.status = 'used' AND o.status = 'completed'
        AND o.created_at >= now() - interval '24 hours'
  )
GROUP BY f.id ORDER BY 3, 2 DESC, 1;
