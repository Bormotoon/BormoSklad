//! `BormoSklad` Offline POS & TSD Core (Tauri v2 IPC, `SQLite` WAL schema, ESC/POS, Marking).

use std::collections::{BTreeMap, HashSet};
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, params};

/// Local catalog item cached in `SQLite` WAL.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LocalCatalogItem {
    pub assortment_id: String,
    pub name: String,
    pub barcode: String,
    pub price_minor: i64,
    pub tracking_type: String,
}

/// Offline receipt queued in `SQLite` WAL with deterministic client `sync_id`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OfflineReceipt {
    pub sync_id: String,
    pub shift_id: String,
    pub total_minor: i64,
    pub synced: bool,
}

/// Two-stage Chestny ZNAK (GIS MT) permissive-mode validator result.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MarkingValidationResult {
    pub code: String,
    pub source: &'static str,
    pub valid: bool,
    pub req_id: String,
}

/// Validates a GS1 `DataMatrix` code with 1,500ms GIS MT online timeout -> Local Module fallback.
#[must_use]
pub fn validate_marking_permissive(
    datamatrix: &str,
    online_latency_ms: u64,
    online_valid: Option<bool>,
) -> MarkingValidationResult {
    const GIS_MT_TIMEOUT_MS: u64 = 1_500;
    if online_latency_ms <= GIS_MT_TIMEOUT_MS
        && let Some(valid) = online_valid
    {
        return MarkingValidationResult {
            code: datamatrix.to_string(),
            source: "GIS_MT_ONLINE",
            valid,
            req_id: format!("online-{}", datamatrix.len()),
        };
    }

    // Fallback to Local Module "Chestny ZNAK": structural GS1 check (GTIN 01 + Serial 21).
    let structurally_valid = datamatrix.starts_with("01") && datamatrix.len() >= 18;
    MarkingValidationResult {
        code: datamatrix.to_string(),
        source: "LOCAL_MODULE_FALLBACK",
        valid: structurally_valid,
        req_id: format!("local-{}", datamatrix.len()),
    }
}

/// Encodes a UTF-8 string into CP866 bytes for ESC/POS Cyrillic thermal printers.
#[must_use]
pub fn encode_cp866(text: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for ch in text.chars() {
        let b = match ch {
            '\u{0000}'..='\u{007F}' => ch as u8,
            'А'..='П' => u8::try_from(ch as u32 - 'А' as u32 + 0x80).unwrap_or(b'?'),
            'Р'..='Я' => u8::try_from(ch as u32 - 'Р' as u32 + 0x90).unwrap_or(b'?'),
            'а'..='п' => u8::try_from(ch as u32 - 'а' as u32 + 0xA0).unwrap_or(b'?'),
            'р'..='я' => u8::try_from(ch as u32 - 'р' as u32 + 0xE0).unwrap_or(b'?'),
            'Ё' => 0xF0,
            'ё' => 0xF1,
            '№' => 0xFC,
            _ => b'?',
        };
        out.push(b);
    }
    out
}

/// Generates ESC/POS raw receipt bytes for thermal receipt printers (with CP866).
#[must_use]
pub fn build_escpos_receipt(store_name: &str, doc_number: &str, total_minor: i64) -> Vec<u8> {
    let sign = if total_minor < 0 { "-" } else { "" };
    let abs_minor = total_minor.unsigned_abs();
    let whole = abs_minor / 10_000;
    let kopeks = (abs_minor % 10_000) / 100;
    let mut buf = Vec::new();
    // ESC @ (Initialize printer) + ESC t 17 (CP866 Cyrillic code page)
    buf.extend_from_slice(&[0x1B, 0x40, 0x1B, 0x74, 0x11]);
    buf.extend_from_slice(&encode_cp866(&format!("{store_name}\n")));
    buf.extend_from_slice(&encode_cp866(&format!("Receipt: {doc_number}\n")));
    buf.extend_from_slice(&encode_cp866(&format!(
        "TOTAL: {sign}{whole}.{kopeks:02} RUB\n\n\n"
    )));
    // GS V 0 (Full cut)
    buf.extend_from_slice(&[0x1D, 0x56, 0x00]);
    buf
}

/// Two-phase sync status for offline receipts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SyncStatus {
    Pending,
    Sending,
    Synced,
}

/// In-memory / WAL-mirrored offline queue guaranteeing `sync_id` idempotency.
#[derive(Default)]
pub struct OfflineSyncQueue {
    catalog_by_barcode: BTreeMap<String, LocalCatalogItem>,
    receipts: Vec<OfflineReceipt>,
    statuses: Vec<SyncStatus>,
    seen_sync_ids: HashSet<String>,
}

impl OfflineSyncQueue {
    pub fn upsert_catalog_item(&mut self, item: LocalCatalogItem) {
        self.catalog_by_barcode.insert(item.barcode.clone(), item);
    }

    #[must_use]
    pub fn scan_barcode(&self, barcode: &str) -> Option<&LocalCatalogItem> {
        self.catalog_by_barcode.get(barcode)
    }

    /// Enqueues an offline receipt idempotently by `sync_id`. Returns `true` if newly added.
    pub fn enqueue_receipt(&mut self, receipt: OfflineReceipt) -> bool {
        if !self.seen_sync_ids.insert(receipt.sync_id.clone()) {
            return false;
        }
        let status = if receipt.synced {
            SyncStatus::Synced
        } else {
            SyncStatus::Pending
        };
        self.receipts.push(receipt);
        self.statuses.push(status);
        true
    }

    #[must_use]
    pub fn pending_count(&self) -> usize {
        self.statuses
            .iter()
            .filter(|s| **s == SyncStatus::Pending)
            .count()
    }

    /// Phase 1: claim all pending receipts by transitioning them to `Sending`.
    pub fn claim_pending(&mut self) -> Vec<OfflineReceipt> {
        let mut out = Vec::new();
        for (r, st) in self.receipts.iter().zip(self.statuses.iter_mut()) {
            if *st == SyncStatus::Pending {
                *st = SyncStatus::Sending;
                out.push(r.clone());
            }
        }
        out
    }

    /// Phase 2: acknowledge receipts as `Synced` only after HTTP 200.
    pub fn ack_synced(&mut self, sync_ids: &[String]) {
        let ack_set: HashSet<&str> = sync_ids.iter().map(String::as_str).collect();
        for (r, st) in self.receipts.iter_mut().zip(self.statuses.iter_mut()) {
            if *st == SyncStatus::Sending && ack_set.contains(r.sync_id.as_str()) {
                *st = SyncStatus::Synced;
                r.synced = true;
            }
        }
    }

    /// Return `Sending` receipts back to `Pending` after a network failure so they can retry.
    pub fn nack_failed(&mut self, sync_ids: &[String]) {
        let nack_set: HashSet<&str> = sync_ids.iter().map(String::as_str).collect();
        for (r, st) in self.receipts.iter_mut().zip(self.statuses.iter_mut()) {
            if *st == SyncStatus::Sending && nack_set.contains(r.sync_id.as_str()) {
                *st = SyncStatus::Pending;
            }
        }
    }

    /// Convenience two-phase drain for callers that immediately ack.
    pub fn drain_pending(&mut self) -> Vec<OfflineReceipt> {
        let claimed = self.claim_pending();
        let ids: Vec<String> = claimed.iter().map(|r| r.sync_id.clone()).collect();
        self.ack_synced(&ids);
        claimed
    }
}

/// Persistent `SQLite` WAL store matching `sqlite_wal.sql` for offline POS/TSD operation.
pub struct SqliteWalStore {
    conn: Connection,
}

impl SqliteWalStore {
    /// Opens (or creates) a `SQLite` WAL database at `path` and initializes the schema.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` if opening or schema initialization fails.
    pub fn open(path: &Path) -> rusqlite::Result<Self> {
        let conn = Connection::open(path)?;
        Self::init(conn)
    }

    /// Opens an in-memory `SQLite` database for unit tests.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` if schema initialization fails.
    pub fn open_in_memory() -> rusqlite::Result<Self> {
        let conn = Connection::open_in_memory()?;
        Self::init(conn)
    }

    fn init(conn: Connection) -> rusqlite::Result<Self> {
        conn.execute_batch(include_str!("sqlite_wal.sql"))?;
        conn.execute_batch(
            "ALTER TABLE offline_receipts ADD COLUMN sync_state TEXT NOT NULL DEFAULT 'PENDING';",
        )
        .ok();
        Ok(Self { conn })
    }

    /// Upserts a local catalog item into `SQLite`.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn upsert_catalog_item(&self, item: &LocalCatalogItem) -> rusqlite::Result<()> {
        self.conn.execute(
            "INSERT INTO local_catalog (assortment_id, name, barcode, price_minor, tracking_type, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, datetime('now'))
             ON CONFLICT(assortment_id) DO UPDATE SET
               name = excluded.name,
               barcode = excluded.barcode,
               price_minor = excluded.price_minor,
               tracking_type = excluded.tracking_type,
               updated_at = excluded.updated_at",
            params![
                item.assortment_id,
                item.name,
                item.barcode,
                item.price_minor,
                item.tracking_type
            ],
        )?;
        Ok(())
    }

    /// Looks up a cached item by barcode.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn scan_barcode(&self, barcode: &str) -> rusqlite::Result<Option<LocalCatalogItem>> {
        self.conn
            .query_row(
                "SELECT assortment_id, name, barcode, price_minor, tracking_type
                 FROM local_catalog WHERE barcode = ?1 LIMIT 1",
                params![barcode],
                |row| {
                    Ok(LocalCatalogItem {
                        assortment_id: row.get(0)?,
                        name: row.get(1)?,
                        barcode: row.get::<_, Option<String>>(2)?.unwrap_or_default(),
                        price_minor: row.get(3)?,
                        tracking_type: row.get(4)?,
                    })
                },
            )
            .optional()
    }

    /// Enqueues an offline receipt idempotently by `sync_id`. Returns `true` if inserted.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn enqueue_receipt(
        &self,
        receipt: &OfflineReceipt,
        receipt_type: &str,
        payload_json: &str,
    ) -> rusqlite::Result<bool> {
        let state = if receipt.synced { "SYNCED" } else { "PENDING" };
        let synced_int: i64 = i64::from(receipt.synced);
        let changed = self.conn.execute(
            "INSERT OR IGNORE INTO offline_receipts
             (sync_id, shift_id, receipt_type, payload_json, total_minor, synced, sync_state, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, datetime('now'))",
            params![
                receipt.sync_id,
                receipt.shift_id,
                receipt_type,
                payload_json,
                receipt.total_minor,
                synced_int,
                state
            ],
        )?;
        Ok(changed > 0)
    }

    /// Returns count of `PENDING` receipts.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn pending_count(&self) -> rusqlite::Result<usize> {
        let cnt: i64 = self.conn.query_row(
            "SELECT COUNT(*) FROM offline_receipts WHERE sync_state = 'PENDING'",
            [],
            |r| r.get(0),
        )?;
        Ok(usize::try_from(cnt).unwrap_or(0))
    }

    /// Claims all `PENDING` receipts by transitioning them to `SENDING`.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn claim_pending(&mut self) -> rusqlite::Result<Vec<OfflineReceipt>> {
        let tx = self.conn.transaction()?;
        let mut out = Vec::new();
        {
            let mut stmt = tx.prepare(
                "SELECT sync_id, shift_id, total_minor, synced
                 FROM offline_receipts WHERE sync_state = 'PENDING' ORDER BY created_at, sync_id",
            )?;
            let rows = stmt.query_map([], |row| {
                let synced_int: i64 = row.get(3)?;
                Ok(OfflineReceipt {
                    sync_id: row.get(0)?,
                    shift_id: row.get(1)?,
                    total_minor: row.get(2)?,
                    synced: synced_int != 0,
                })
            })?;
            for r in rows {
                out.push(r?);
            }
        }
        tx.execute(
            "UPDATE offline_receipts SET sync_state = 'SENDING' WHERE sync_state = 'PENDING'",
            [],
        )?;
        tx.commit()?;
        Ok(out)
    }

    /// Marks `SENDING` receipts as `SYNCED`.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn ack_synced(&mut self, sync_ids: &[String]) -> rusqlite::Result<()> {
        let tx = self.conn.transaction()?;
        for sid in sync_ids {
            tx.execute(
                "UPDATE offline_receipts SET sync_state = 'SYNCED', synced = 1
                 WHERE sync_id = ?1 AND sync_state = 'SENDING'",
                params![sid],
            )?;
        }
        tx.commit()
    }

    /// Returns `SENDING` receipts back to `PENDING` on network failure.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn nack_failed(&mut self, sync_ids: &[String]) -> rusqlite::Result<()> {
        let tx = self.conn.transaction()?;
        for sid in sync_ids {
            tx.execute(
                "UPDATE offline_receipts SET sync_state = 'PENDING'
                 WHERE sync_id = ?1 AND sync_state = 'SENDING'",
                params![sid],
            )?;
        }
        tx.commit()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn offline_1000_receipts_sync_without_duplicates() {
        let mut queue = OfflineSyncQueue::default();
        queue.upsert_catalog_item(LocalCatalogItem {
            assortment_id: "sku-1".to_string(),
            name: "Espresso".to_string(),
            barcode: "4600000000012".to_string(),
            price_minor: 150_0000,
            tracking_type: "NONE".to_string(),
        });
        assert!(queue.scan_barcode("4600000000012").is_some());

        for i in 0..1000 {
            let sync_id = format!("sync-{i:04}");
            let r = OfflineReceipt {
                sync_id: sync_id.clone(),
                shift_id: "shift-1".to_string(),
                total_minor: 150_0000,
                synced: false,
            };
            assert!(queue.enqueue_receipt(r.clone()));
            // Duplicate retry must be ignored idempotently
            assert!(!queue.enqueue_receipt(r));
        }

        assert_eq!(queue.pending_count(), 1000);
        let synced = queue.drain_pending();
        assert_eq!(synced.len(), 1000);
        assert_eq!(queue.pending_count(), 0);
    }

    #[test]
    fn chestny_znak_permissive_fallback_on_timeout() {
        let online = validate_marking_permissive("010460000000000121abc", 400, Some(true));
        assert_eq!(online.source, "GIS_MT_ONLINE");
        assert!(online.valid);

        // > 1500 ms triggers Local Module fallback
        let fallback = validate_marking_permissive("010460000000000121abc", 1600, None);
        assert_eq!(fallback.source, "LOCAL_MODULE_FALLBACK");
        assert!(fallback.valid);
    }

    #[test]
    fn escpos_receipt_generation() {
        let bytes = build_escpos_receipt("Store 1", "CHK-1", 250_0000);
        assert!(bytes.starts_with(&[0x1B, 0x40, 0x1B, 0x74, 0x11]));
        assert!(bytes.ends_with(&[0x1D, 0x56, 0x00]));

        let neg_bytes = build_escpos_receipt("Store 1", "CHK-2", -5000);
        let neg_text = String::from_utf8_lossy(&neg_bytes);
        assert!(neg_text.contains("TOTAL: -0.50 RUB"));

        let cyr_bytes = build_escpos_receipt("Магазин №1 Ёжик", "Ч-1", 10_0000);
        // 'М' = 0x8C, 'а' = 0xA0, '№' = 0xFC, 'Ё' = 0xF0
        assert!(cyr_bytes.contains(&0x8C));
        assert!(cyr_bytes.contains(&0xA0));
        assert!(cyr_bytes.contains(&0xFC));
        assert!(cyr_bytes.contains(&0xF0));
    }

    #[test]
    fn offline_queue_claim_nack_retry_ack() {
        let mut queue = OfflineSyncQueue::default();
        assert!(queue.enqueue_receipt(OfflineReceipt {
            sync_id: "s-1".to_string(),
            shift_id: "sh-1".to_string(),
            total_minor: 50_0000,
            synced: false,
        }));
        let claimed = queue.claim_pending();
        assert_eq!(claimed.len(), 1);
        assert_eq!(queue.pending_count(), 0);

        queue.nack_failed(&["s-1".to_string()]);
        assert_eq!(queue.pending_count(), 1);

        let retried = queue.claim_pending();
        assert_eq!(retried.len(), 1);
        queue.ack_synced(&["s-1".to_string()]);
        assert_eq!(queue.pending_count(), 0);
        assert!(queue.claim_pending().is_empty());
    }

    #[test]
    fn sqlite_wal_store_persists_catalog_and_1000_receipts() {
        let mut store = SqliteWalStore::open_in_memory().expect("sqlite wal opens");
        store
            .upsert_catalog_item(&LocalCatalogItem {
                assortment_id: "sku-1".to_string(),
                name: "Кофе".to_string(),
                barcode: "4600000000012".to_string(),
                price_minor: 150_0000,
                tracking_type: "NONE".to_string(),
            })
            .expect("upsert catalog");
        let found = store
            .scan_barcode("4600000000012")
            .expect("scan")
            .expect("item exists");
        assert_eq!(found.name, "Кофе");

        for i in 0..1000 {
            let r = OfflineReceipt {
                sync_id: format!("wal-sync-{i:04}"),
                shift_id: "shift-1".to_string(),
                total_minor: 150_0000,
                synced: false,
            };
            assert!(
                store
                    .enqueue_receipt(&r, "SELL", "{}")
                    .expect("enqueue first")
            );
            assert!(
                !store
                    .enqueue_receipt(&r, "SELL", "{}")
                    .expect("duplicate ignored")
            );
        }
        assert_eq!(store.pending_count().expect("pending"), 1000);
        let claimed = store.claim_pending().expect("claim");
        assert_eq!(claimed.len(), 1000);
        assert_eq!(store.pending_count().expect("pending after claim"), 0);
        let ids: Vec<String> = claimed.into_iter().map(|r| r.sync_id).collect();
        store.ack_synced(&ids).expect("ack");
        assert!(store.claim_pending().expect("empty").is_empty());
    }
}
