CREATE FUNCTION record_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO audit_log(table_name, operation, old_data, new_data)
    VALUES (TG_TABLE_NAME, TG_OP, to_jsonb(OLD), to_jsonb(NEW));
    RETURN NULL;
END;
$$;

CREATE TRIGGER audit_orders AFTER INSERT OR UPDATE OR DELETE ON orders
FOR EACH ROW EXECUTE FUNCTION record_change();

CREATE TRIGGER audit_deliveries AFTER INSERT OR UPDATE OR DELETE ON deliveries
FOR EACH ROW EXECUTE FUNCTION record_change();

CREATE FUNCTION check_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    supplied integer;
    received timestamptz;
BEGIN
    SELECT si.quantity, s.received_at INTO STRICT supplied, received
    FROM supply_items si JOIN supplies s ON s.id = si.supply_id
    WHERE si.id = NEW.supply_item_id;

    IF NEW.quantity > supplied THEN
        RAISE EXCEPTION 'Остаток партии превышает количество в поставке';
    END IF;
    IF NEW.expires_at <= received THEN
        RAISE EXCEPTION 'Срок годности должен истекать после приёмки';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER guard_batch BEFORE INSERT OR UPDATE OF supply_item_id, quantity, expires_at
ON inventory_batches FOR EACH ROW EXECUTE FUNCTION check_batch();

CREATE FUNCTION check_order_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF (OLD.status = 'new' AND NEW.status IN ('assembling', 'cancelled'))
        OR (OLD.status = 'assembling' AND NEW.status = 'ready')
        OR (OLD.status = 'ready' AND OLD.fulfillment = 'pickup' AND NEW.status = 'completed')
        OR (OLD.status = 'ready' AND OLD.fulfillment = 'delivery' AND NEW.status = 'in_transit')
        OR (OLD.status = 'in_transit' AND NEW.status = 'completed') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Недопустимый переход заказа №% из статуса % в %',
        OLD.id, OLD.status, NEW.status;
END;
$$;

CREATE TRIGGER guard_order_status BEFORE UPDATE OF status ON orders
FOR EACH ROW EXECUTE FUNCTION check_order_transition();

CREATE FUNCTION receive_supply(p_supplier_id bigint, p_items jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    new_supply_id bigint;
    new_line_id bigint;
    item record;
BEGIN
    IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR p_items = '[]'::jsonb THEN
        RAISE EXCEPTION 'Укажите хотя бы одну позицию поставки';
    END IF;

    INSERT INTO supplies(supplier_id) VALUES (p_supplier_id) RETURNING id INTO new_supply_id;
    FOR item IN
        SELECT * FROM jsonb_to_recordset(p_items)
            AS lines(flower_id bigint, quantity integer, unit_cost numeric, expires_at timestamptz)
    LOOP
        IF item.expires_at IS NULL OR item.expires_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'Нельзя принять цветы с истёкшим или неизвестным сроком годности';
        END IF;
        IF item.quantity IS NULL OR item.quantity <= 0
            OR item.unit_cost IS NULL OR item.unit_cost <= 0 THEN
            RAISE EXCEPTION 'Количество и закупочная цена должны быть положительными';
        END IF;
        INSERT INTO supply_items(supply_id, flower_id, quantity, unit_cost)
        VALUES (new_supply_id, item.flower_id, item.quantity, item.unit_cost)
        RETURNING id INTO new_line_id;

        INSERT INTO inventory_batches(supply_item_id, expires_at, quantity)
        VALUES (new_line_id, item.expires_at, item.quantity);
    END LOOP;
    RETURN new_supply_id;
END;
$$;

CREATE FUNCTION write_off(p_batch_id bigint, p_quantity integer, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF p_quantity IS NULL OR p_quantity <= 0 OR nullif(btrim(p_reason), '') IS NULL THEN
        RAISE EXCEPTION 'Укажите положительное количество и причину списания';
    END IF;

    UPDATE inventory_batches SET quantity = quantity - p_quantity
    WHERE id = p_batch_id AND quantity - reserved >= p_quantity;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'В партии №% недостаточно свободных цветов для списания', p_batch_id;
    END IF;

    INSERT INTO write_offs(batch_id, quantity, reason)
    VALUES (p_batch_id, p_quantity, btrim(p_reason));
END;
$$;

CREATE FUNCTION allocate_stock(p_order_id bigint, p_valid_through timestamptz, p_immediate boolean)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    requirement record;
    batch record;
    remaining bigint;
    taken integer;
BEGIN
    FOR requirement IN
        SELECT coalesce(oi.flower_id, bi.flower_id) AS flower_id,
               sum(oi.quantity::bigint * coalesce(bi.quantity, 1)) AS needed
        FROM order_items oi
        LEFT JOIN bouquet_items bi ON bi.bouquet_id = oi.bouquet_id
        WHERE oi.order_id = p_order_id
        GROUP BY 1 ORDER BY 1
    LOOP
        PERFORM id FROM flowers WHERE id = requirement.flower_id AND active FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'В составе заказа есть недоступный цветок или пустой букет';
        END IF;

        remaining := requirement.needed;
        FOR batch IN
            SELECT b.id, b.quantity - b.reserved AS available
            FROM inventory_batches b JOIN supply_items si ON si.id = b.supply_item_id
            WHERE si.flower_id = requirement.flower_id AND b.quantity > b.reserved
              AND b.expires_at > p_valid_through
            ORDER BY b.expires_at, b.id
            FOR UPDATE OF b
        LOOP
            taken := least(remaining, batch.available);
            IF p_immediate THEN
                UPDATE inventory_batches SET quantity = quantity - taken WHERE id = batch.id;
            ELSE
                UPDATE inventory_batches SET reserved = reserved + taken WHERE id = batch.id;
            END IF;

            INSERT INTO reservations(order_id, batch_id, quantity, status)
            VALUES (p_order_id, batch.id, taken, CASE WHEN p_immediate THEN 'used' ELSE 'reserved' END);
            remaining := remaining - taken;
            EXIT WHEN remaining = 0;
        END LOOP;

        IF remaining > 0 THEN
            RAISE EXCEPTION 'Недостаточно цветов «%» к выбранному времени. Не хватает % шт.',
                (SELECT name FROM flowers WHERE id = requirement.flower_id), remaining;
        END IF;
    END LOOP;
END;
$$;

CREATE FUNCTION create_order(payload jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    sale_channel text := payload->>'channel';
    fulfillment_type text := payload->>'fulfillment';
    pay_method text := payload->>'method';
    partner bigint := (payload->>'partner_id')::bigint;
    partner_number text := nullif(btrim(payload->>'external_id'), '');
    scheduled timestamptz := (payload->>'scheduled_at')::timestamptz;
    shipping jsonb := nullif(payload->'delivery', 'null'::jsonb);
    delivery_end timestamptz := (shipping->>'until_at')::timestamptz;
    customer jsonb := nullif(payload->'customer', 'null'::jsonb);
    buyer bigint;
    new_order_id bigint;
    total numeric(12, 2) := 0;
    fee numeric(12, 2) := 0;
    rate numeric(5, 2) := 0;
    item record;
    price_per_unit numeric(12, 2);
    priced_items jsonb := '[]'::jsonb;
BEGIN
    IF sale_channel IS NULL OR sale_channel NOT IN ('store', 'web', 'marketplace')
        OR fulfillment_type IS NULL OR fulfillment_type NOT IN ('store', 'pickup', 'delivery')
        OR (sale_channel = 'store') <> (fulfillment_type = 'store') THEN
        RAISE EXCEPTION 'Проверьте канал продажи и способ получения';
    END IF;
    IF pay_method IS NULL OR pay_method NOT IN ('cash', 'card')
        OR (pay_method = 'cash' AND sale_channel <> 'store') THEN
        RAISE EXCEPTION 'Для предзаказа нужна оплата картой, в магазине также доступны наличные';
    END IF;
    IF sale_channel = 'store' THEN
        IF scheduled IS NOT NULL THEN
            RAISE EXCEPTION 'Для покупки на кассе время получения не требуется';
        END IF;
    ELSIF customer IS NULL OR scheduled IS NULL OR scheduled <= clock_timestamp() THEN
        RAISE EXCEPTION 'Для предзаказа укажите покупателя и будущее время получения';
    END IF;
    IF (fulfillment_type = 'delivery') <> (shipping IS NOT NULL)
        OR (shipping IS NOT NULL AND (delivery_end IS NULL OR delivery_end <= scheduled)) THEN
        RAISE EXCEPTION 'Только для доставки укажите получателя, адрес и корректный интервал';
    END IF;
    IF (partner IS NOT NULL) <> (sale_channel = 'marketplace' OR fulfillment_type = 'delivery')
        OR (sale_channel = 'marketplace') <> (partner_number IS NOT NULL) THEN
        RAISE EXCEPTION 'Проверьте выбор партнёра и внешний номер заказа маркетплейса';
    END IF;
    IF partner IS NOT NULL THEN
        SELECT CASE WHEN fulfillment_type = 'delivery' THEN delivery_fee ELSE 0 END,
               CASE WHEN sale_channel = 'marketplace' THEN commission_pct ELSE 0 END
        INTO fee, rate FROM delivery_partners WHERE id = partner FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Партнёр не найден';
        END IF;
    END IF;

    IF jsonb_typeof(payload->'items') IS DISTINCT FROM 'array' OR payload->'items' = '[]'::jsonb THEN
        RAISE EXCEPTION 'Добавьте хотя бы один цветок или букет';
    END IF;
    FOR item IN
        SELECT * FROM jsonb_to_recordset(payload->'items')
            AS lines(flower_id bigint, bouquet_id bigint, quantity integer)
        ORDER BY bouquet_id, flower_id
    LOOP
        IF num_nonnulls(item.flower_id, item.bouquet_id) <> 1
            OR item.quantity IS NULL OR item.quantity <= 0 THEN
            RAISE EXCEPTION 'В каждой позиции нужны один вид товара и положительное количество';
        END IF;
        IF item.bouquet_id IS NOT NULL THEN
            SELECT price INTO price_per_unit FROM bouquets
            WHERE id = item.bouquet_id AND active FOR SHARE;
        ELSE
            SELECT price INTO price_per_unit FROM flowers
            WHERE id = item.flower_id AND active FOR SHARE;
        END IF;
        IF price_per_unit IS NULL THEN
            RAISE EXCEPTION 'Один из товаров отсутствует в каталоге или снят с продажи';
        END IF;
        total := total + item.quantity * price_per_unit;
        priced_items := priced_items || jsonb_build_object(
            'flower_id', item.flower_id, 'bouquet_id', item.bouquet_id,
            'quantity', item.quantity, 'unit_price', price_per_unit
        );
    END LOOP;

    IF customer IS NOT NULL THEN
        INSERT INTO customers(name, phone)
        VALUES (btrim(customer->>'name'), customer->>'phone')
        ON CONFLICT (phone) DO NOTHING RETURNING id INTO buyer;
        IF NOT FOUND THEN
            SELECT id INTO STRICT buyer FROM customers
            WHERE phone = customer->>'phone' FOR KEY SHARE;
        END IF;
    END IF;

    INSERT INTO orders(customer_id, employee_id, channel, fulfillment, status, partner_id,
                       external_id, subtotal, commission, scheduled_at, note)
    VALUES (buyer, (payload->>'employee_id')::bigint, sale_channel, fulfillment_type,
            CASE WHEN sale_channel = 'store' THEN 'completed' ELSE 'new' END,
            partner, partner_number, total, round(total * rate / 100, 2), scheduled,
            nullif(btrim(payload->>'note'), ''))
    ON CONFLICT ON CONSTRAINT partner_order_number DO NOTHING
    RETURNING id INTO new_order_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Заказ этого партнёра с таким внешним номером уже оформлен';
    END IF;

    INSERT INTO order_items(order_id, flower_id, bouquet_id, quantity, unit_price)
    SELECT new_order_id, flower_id, bouquet_id, quantity, unit_price
    FROM jsonb_to_recordset(priced_items)
        AS lines(flower_id bigint, bouquet_id bigint, quantity integer, unit_price numeric);

    PERFORM allocate_stock(new_order_id, coalesce(delivery_end, scheduled, clock_timestamp()),
                           sale_channel = 'store');
    IF fulfillment_type = 'delivery' THEN
        INSERT INTO deliveries(order_id, recipient, phone, address, fee, until_at)
        VALUES (new_order_id, btrim(shipping->>'recipient'), shipping->>'phone',
                btrim(shipping->>'address'), fee, delivery_end);
    END IF;
    INSERT INTO payments(order_id, amount, method, status)
    VALUES (new_order_id, total + fee, pay_method, 'paid');
    RETURN new_order_id;
END;
$$;

CREATE FUNCTION advance_order(p_order_id bigint, p_status text, p_employee_id bigint)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    delivery_type text;
    allocation record;
BEGIN
    IF NOT EXISTS (SELECT FROM employees WHERE id = p_employee_id) THEN
        RAISE EXCEPTION 'Выберите сотрудника, который обрабатывает заказ';
    END IF;

    UPDATE orders SET status = p_status, employee_id = p_employee_id
    WHERE id = p_order_id RETURNING fulfillment INTO delivery_type;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Заказ №% не найден', p_order_id;
    END IF;

    IF p_status IN ('assembling', 'cancelled') THEN
        FOR allocation IN
            SELECT r.id, r.batch_id, r.quantity, b.expires_at
            FROM reservations r
            JOIN inventory_batches b ON b.id = r.batch_id
            JOIN supply_items si ON si.id = b.supply_item_id
            WHERE r.order_id = p_order_id AND r.status = 'reserved'
            ORDER BY si.flower_id, b.expires_at, b.id
            FOR UPDATE OF b
        LOOP
            IF p_status = 'assembling' AND allocation.expires_at <= clock_timestamp() THEN
                RAISE EXCEPTION 'Срок годности резерва истёк. Отмените заказ и оформите заново';
            END IF;
            UPDATE inventory_batches
            SET reserved = reserved - allocation.quantity,
                quantity = quantity - CASE WHEN p_status = 'assembling' THEN allocation.quantity ELSE 0 END
            WHERE id = allocation.batch_id;

            UPDATE reservations
            SET status = CASE WHEN p_status = 'assembling' THEN 'used' ELSE 'released' END
            WHERE id = allocation.id;
        END LOOP;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Нет активных резервов заказа №%', p_order_id;
        END IF;
    END IF;

    IF p_status = 'cancelled' THEN
        UPDATE payments SET status = 'refunded' WHERE order_id = p_order_id AND status = 'paid';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Не удалось найти платёж для возврата';
        END IF;
    ELSIF p_status = 'completed' AND delivery_type = 'delivery' THEN
        UPDATE deliveries SET delivered_at = clock_timestamp() WHERE order_id = p_order_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Для заказа не зарегистрирована доставка';
        END IF;
    END IF;
END;
$$;
