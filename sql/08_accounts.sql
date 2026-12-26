CREATE TABLE buyer_accounts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 100),
    phone text NOT NULL UNIQUE CHECK (phone ~ '^[+]7[0-9]{10}$'),
    password_salt bytea NOT NULL,
    password_hash bytea NOT NULL
);

CREATE TABLE buyer_sessions (
    token_hash bytea PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES buyer_accounts ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE INDEX buyer_sessions_expiry ON buyer_sessions (expires_at);

CREATE TABLE order_access (
    order_id bigint PRIMARY KEY REFERENCES orders ON DELETE CASCADE,
    account_id bigint REFERENCES buyer_accounts ON DELETE RESTRICT,
    claim_hash bytea UNIQUE,
    CHECK (num_nonnulls(account_id, claim_hash) = 1)
);
CREATE INDEX account_orders ON order_access (account_id, order_id DESC);

GRANT SELECT, INSERT ON buyer_accounts TO flower_app;
GRANT SELECT, INSERT, DELETE ON buyer_sessions TO flower_app;
GRANT SELECT, INSERT, UPDATE (account_id, claim_hash) ON order_access TO flower_app;
