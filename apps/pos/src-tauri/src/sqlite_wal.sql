PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS local_catalog (
    assortment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    barcode TEXT,
    price_minor INTEGER NOT NULL,
    tracking_type TEXT NOT NULL DEFAULT 'NONE',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_local_catalog_barcode ON local_catalog (barcode);

CREATE TABLE IF NOT EXISTS offline_receipts (
    sync_id TEXT PRIMARY KEY,
    shift_id TEXT NOT NULL,
    receipt_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    total_minor INTEGER NOT NULL,
    sync_state TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (sync_state IN ('PENDING', 'SENDING', 'SYNCED')),
    synced INTEGER GENERATED ALWAYS AS (CASE WHEN sync_state = 'SYNCED' THEN 1 ELSE 0 END) VIRTUAL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_offline_receipts_sync_created
    ON offline_receipts (sync_state, created_at);
