ALTER TABLE v2_chain_state
    ADD COLUMN audit_lease_id UUID,
    ADD COLUMN audit_mode TEXT,
    ADD COLUMN audit_expires_at TIMESTAMPTZ,
    ADD CONSTRAINT v3_audit_lease_consistent CHECK (
        (
            audit_lease_id IS NULL
            AND audit_mode IS NULL
            AND audit_expires_at IS NULL
        )
        OR
        (
            audit_lease_id IS NOT NULL
            AND audit_mode IS NOT NULL
            AND audit_mode IN ('ordinary', 'diagnostic')
            AND audit_expires_at IS NOT NULL
        )
    );
