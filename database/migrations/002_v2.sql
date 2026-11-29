CREATE TABLE admins (
    admin_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    login TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE admin_sessions (
    token_digest BYTEA PRIMARY KEY CHECK (octet_length(token_digest) = 32),
    admin_id BIGINT NOT NULL REFERENCES admins (admin_id),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);

CREATE TABLE v2_blocks (
    block_id BIGINT PRIMARY KEY CHECK (block_id >= 1),
    source_id TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version = 2),
    event_count INTEGER NOT NULL CHECK (event_count > 0),
    closed_at TIMESTAMPTZ NOT NULL,
    prev_hash BYTEA NOT NULL CHECK (octet_length(prev_hash) = 32),
    merkle_root BYTEA NOT NULL CHECK (octet_length(merkle_root) = 32),
    block_hash BYTEA NOT NULL CHECK (octet_length(block_hash) = 32),
    signature BYTEA NOT NULL CHECK (octet_length(signature) = 64),
    UNIQUE (source_id, submission_id)
);

CREATE TABLE v2_events (
    block_id BIGINT NOT NULL REFERENCES v2_blocks (block_id),
    position INTEGER NOT NULL CHECK (position >= 0),
    event_id TEXT NOT NULL,
    event_timestamp TIMESTAMPTZ NOT NULL,
    admin_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    metadata JSONB NOT NULL CHECK (jsonb_typeof(metadata) = 'object'),
    nonce BYTEA NOT NULL CHECK (octet_length(nonce) = 12),
    ciphertext BYTEA NOT NULL,
    tag BYTEA NOT NULL CHECK (octet_length(tag) = 16),
    digest BYTEA NOT NULL CHECK (octet_length(digest) = 32),
    PRIMARY KEY (block_id, position)
);

CREATE TABLE v2_chain_state (
    singleton BOOLEAN PRIMARY KEY CHECK (singleton),
    last_block_id BIGINT REFERENCES v2_blocks (block_id),
    acquisition_open BOOLEAN NOT NULL DEFAULT TRUE
);

INSERT INTO v2_chain_state (singleton) VALUES (TRUE);

CREATE TABLE v2_anchors (
    block_id BIGINT PRIMARY KEY REFERENCES v2_blocks (block_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    lease_id TEXT,
    lease_expires_at TIMESTAMPTZ,
    chain_id BIGINT,
    contract_address TEXT,
    tx_nonce BIGINT,
    tx_hash TEXT,
    raw_tx BYTEA,
    broadcast_at TIMESTAMPTZ,
    confirmed_at TIMESTAMPTZ,
    last_error TEXT,
    CHECK ((lease_id IS NULL) = (lease_expires_at IS NULL))
);