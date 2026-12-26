REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO flower_app;

GRANT SELECT ON flowers, bouquets, bouquet_items, customers, employees, suppliers,
    delivery_partners, orders, payments, deliveries, order_items, supplies,
    supply_items, inventory_batches, report_1, report_2, report_3, report_4,
    report_5, report_6, report_7, report_8 TO flower_app;

GRANT INSERT (name, price, active), UPDATE (name, price, active)
    ON flowers, bouquets TO flower_app;
GRANT INSERT (bouquet_id, flower_id, quantity), DELETE ON bouquet_items TO flower_app;
GRANT INSERT (name, phone), UPDATE (name, phone), DELETE ON customers TO flower_app;

REVOKE EXECUTE ON FUNCTION allocate_stock(bigint, timestamptz, boolean),
    record_change(), check_batch(), check_order_transition() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION create_order(jsonb), advance_order(bigint, text, bigint),
    receive_supply(bigint, jsonb), write_off(bigint, integer, text), refresh_sales()
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION create_order(jsonb), advance_order(bigint, text, bigint),
    receive_supply(bigint, jsonb), write_off(bigint, integer, text), refresh_sales()
    TO flower_app;
