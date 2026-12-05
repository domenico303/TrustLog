CREATE TABLE v3_reports (
    report_id TEXT PRIMARY KEY CHECK (length(trim(report_id)) > 0),
    checked_at TIMESTAMPTZ NOT NULL,
    document JSONB NOT NULL CHECK (jsonb_typeof(document) = 'object')
);

CREATE INDEX v3_reports_recent_idx
    ON v3_reports (checked_at DESC, report_id ASC);

CREATE TABLE v3_report_blocks (
    report_id TEXT NOT NULL REFERENCES v3_reports (report_id) ON DELETE CASCADE,
    block_id BIGINT NOT NULL CHECK (block_id >= 1),
    PRIMARY KEY (report_id, block_id)
);

CREATE INDEX v3_report_blocks_lookup_idx
    ON v3_report_blocks (block_id, report_id);
