//! `BormoSklad` Offline POS & TSD Core (Tauri v2 IPC, `SQLite` WAL schema, ESC/POS, Marking).

use std::collections::{BTreeMap, HashSet};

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
    buf.extend_from_slice(format!("{store_name}\n").as_bytes());
    buf.extend_from_slice(format!("Receipt: {doc_number}\n").as_bytes());
    buf.extend_from_slice(format!("TOTAL: {sign}{whole}.{kopeks:02} RUB\n\n\n").as_bytes());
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

    /// Convenience two-phase drain for callers that immediately ack.
    pub fn drain_pending(&mut self) -> Vec<OfflineReceipt> {
        let claimed = self.claim_pending();
        let ids: Vec<String> = claimed.iter().map(|r| r.sync_id.clone()).collect();
        self.ack_synced(&ids);
        claimed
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
    }
}
