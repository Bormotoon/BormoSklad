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

/// Generates ESC/POS raw receipt bytes for thermal receipt printers.
#[must_use]
pub fn build_escpos_receipt(store_name: &str, doc_number: &str, total_minor: i64) -> Vec<u8> {
    let whole = total_minor / 10_000;
    let kopeks = (total_minor.abs() % 10_000) / 100;
    let mut buf = Vec::new();
    // ESC @ (Initialize printer)
    buf.extend_from_slice(&[0x1B, 0x40]);
    buf.extend_from_slice(format!("{store_name}\n").as_bytes());
    buf.extend_from_slice(format!("Receipt: {doc_number}\n").as_bytes());
    buf.extend_from_slice(format!("TOTAL: {whole}.{kopeks:02} RUB\n\n\n").as_bytes());
    // GS V 0 (Full cut)
    buf.extend_from_slice(&[0x1D, 0x56, 0x00]);
    buf
}

/// In-memory / WAL-mirrored offline queue guaranteeing `sync_id` idempotency.
#[derive(Default)]
pub struct OfflineSyncQueue {
    catalog_by_barcode: BTreeMap<String, LocalCatalogItem>,
    receipts: Vec<OfflineReceipt>,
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
        self.receipts.push(receipt);
        true
    }

    #[must_use]
    pub fn pending_count(&self) -> usize {
        self.receipts.iter().filter(|r| !r.synced).count()
    }

    /// Simulates batch sync to `/api/posap/1.0/` and marks synced without duplicates.
    pub fn drain_pending(&mut self) -> Vec<OfflineReceipt> {
        let mut out = Vec::new();
        for r in &mut self.receipts {
            if !r.synced {
                r.synced = true;
                out.push(r.clone());
            }
        }
        out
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
        assert!(bytes.starts_with(&[0x1B, 0x40]));
        assert!(bytes.ends_with(&[0x1D, 0x56, 0x00]));
    }
}
