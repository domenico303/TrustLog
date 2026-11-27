CREATE TABLE submissions (
    source_id     TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    CONSTRAINT submissions_pkey
        PRIMARY KEY (source_id, submission_id)
);

CREATE TABLE events (
    source_id     TEXT        NOT NULL,
    submission_id TEXT        NOT NULL,
    position      INTEGER     NOT NULL CHECK (position >= 0),
    event_id      TEXT        NOT NULL,
    timestamp     TIMESTAMPTZ NOT NULL,
    payload       JSONB       NOT NULL,
    metadata      JSONB       NOT NULL,

    PRIMARY KEY (source_id, submission_id, position),

    FOREIGN KEY (source_id, submission_id)
        REFERENCES submissions (source_id, submission_id)
);