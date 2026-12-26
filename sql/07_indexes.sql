CREATE INDEX orders_customer_history ON orders (customer_id, created_at DESC, id DESC);
CREATE INDEX orders_pending_pickup ON orders (scheduled_at, id)
    WHERE fulfillment = 'pickup' AND status IN ('new', 'assembling', 'ready');
CREATE INDEX items_by_order ON order_items (order_id, id);
