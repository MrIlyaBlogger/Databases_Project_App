SELECT o.id, o.channel, o.fulfillment, o.status, o.subtotal, o.commission,
       d.fee, p.amount, p.status AS payment_status
FROM orders o
JOIN payments p ON p.order_id = o.id
LEFT JOIN deliveries d ON d.order_id = o.id
ORDER BY o.id DESC LIMIT 5;

SELECT id, quantity, reserved, quantity - reserved AS free, expires_at
FROM inventory_batches
WHERE expires_at > now()
ORDER BY expires_at, id LIMIT 20;

SELECT * FROM report_1 ORDER BY "Неделя" DESC, "Канал" LIMIT 6;
