//! `BormoSklad` Offline POS & TSD Core (Tauri v2 IPC, `SQLite` WAL schema, ESC/POS, Marking).

use std::collections::{BTreeMap, HashSet};
use std::path::Path;
use std::time::Duration;

use rusqlite::{Connection, OptionalExtension, params};
use serde::{Deserialize, Serialize};

/// Local catalog item cached in `SQLite` WAL.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LocalCatalogItem {
    pub assortment_id: String,
    pub name: String,
    pub barcode: String,
    pub price_minor: i64,
    pub tracking_type: String,
}

/// Offline receipt queued in `SQLite` WAL with deterministic client `sync_id`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct OfflineReceipt {
    pub sync_id: String,
    pub shift_id: String,
    pub total_minor: i64,
    pub synced: bool,
}

/// Full offline receipt payload returned by `SqliteWalStore::claim_pending`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ClaimedOfflineReceipt {
    pub sync_id: String,
    pub shift_id: String,
    pub receipt_type: String,
    pub payload_json: String,
    pub total_minor: i64,
    pub synced: bool,
}

/// Line item for detailed ESC/POS receipt printing.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReceiptPrintLine {
    pub name: String,
    pub qty: String,
    pub price_minor: i64,
    pub vat_rate: i64,
}

/// Parsed GS1 `DataMatrix` marking code.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Gs1ParsedCode {
    pub gtin: String,
    pub serial: String,
    pub has_crypto_tail: bool,
}

/// Parses and structurally validates a GS1 `DataMatrix` code (GTIN 14 digits, AI 21, AI 91/92/93).
///
/// # Errors
/// Returns `Err` if the code does not conform to GS1 `DataMatrix` marking structure.
pub fn parse_gs1_datamatrix(raw: &str) -> Result<Gs1ParsedCode, String> {
    let rest = raw
        .strip_prefix("01")
        .ok_or_else(|| "Missing AI 01 (GTIN)".to_string())?;
    if rest.len() < 14 {
        return Err("GTIN must be 14 digits".to_string());
    }
    let (gtin, after_gtin) = rest.split_at(14);
    if !gtin.bytes().all(|b| b.is_ascii_digit()) {
        return Err("GTIN contains non-digit characters".to_string());
    }
    let after_21 = after_gtin
        .strip_prefix("21")
        .ok_or_else(|| "Missing AI 21 (serial)".to_string())?;
    if after_21.is_empty() {
        return Err("Empty serial after AI 21".to_string());
    }
    let (serial, tail) = match after_21.split_once('\x1d') {
        Some((s, t)) => (s, t),
        None => (after_21, ""),
    };
    if serial.is_empty() {
        return Err("Empty serial segment".to_string());
    }
    let has_crypto_tail = tail.contains("91") || tail.contains("92") || tail.contains("93");
    Ok(Gs1ParsedCode {
        gtin: gtin.to_string(),
        serial: serial.to_string(),
        has_crypto_tail,
    })
}

/// Two-stage Chestny ZNAK (GIS MT) permissive-mode validator result.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MarkingValidationResult {
    pub code: String,
    pub source: String,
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
            source: "GIS_MT_ONLINE".to_string(),
            valid,
            req_id: format!("online-{}", datamatrix.len()),
        };
    }

    let structurally_valid = parse_gs1_datamatrix(datamatrix).is_ok();
    MarkingValidationResult {
        code: datamatrix.to_string(),
        source: "LOCAL_MODULE_FALLBACK".to_string(),
        valid: structurally_valid,
        req_id: format!("local-{}", datamatrix.len()),
    }
}

/// Async Chestny ZNAK (GIS MT True API + Local Module) check with 1.5s timeout and GS1 fallback.
pub async fn validate_marking_async(
    datamatrix: &str,
    gis_mt_url: Option<&str>,
    gis_mt_token: Option<&str>,
    local_module_url: Option<&str>,
) -> MarkingValidationResult {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_millis(1_500))
        .build();

    if let (Ok(http), Some(base), Some(tok)) = (&client, gis_mt_url, gis_mt_token)
        && !base.is_empty()
        && !tok.is_empty()
    {
        let url = format!("{}/api/v4/true-api/codes/check", base.trim_end_matches('/'));
        if let Ok(resp) = http
            .post(url)
            .bearer_auth(tok)
            .json(&serde_json::json!({ "codes": [datamatrix] }))
            .send()
            .await
            && resp.status().is_success()
            && let Ok(val) = resp.json::<serde_json::Value>().await
            && let Some(first) = val.get("codes").and_then(|c| c.get(0))
        {
            let valid = first
                .get("valid")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false);
            let req_id = val
                .get("reqId")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("gis-mt")
                .to_string();
            return MarkingValidationResult {
                code: datamatrix.to_string(),
                source: "GIS_MT_ONLINE".to_string(),
                valid,
                req_id,
            };
        }
    }

    if let (Ok(http), Some(local_base)) = (&client, local_module_url)
        && !local_base.is_empty()
    {
        let url = format!("{}/api/v1/cis/check", local_base.trim_end_matches('/'));
        if let Ok(resp) = http
            .post(url)
            .json(&serde_json::json!({ "cis": datamatrix }))
            .send()
            .await
            && resp.status().is_success()
        {
            return MarkingValidationResult {
                code: datamatrix.to_string(),
                source: "LOCAL_MODULE_ONLINE".to_string(),
                valid: true,
                req_id: "local-module".to_string(),
            };
        }
    }

    MarkingValidationResult {
        code: datamatrix.to_string(),
        source: "LOCAL_MODULE_FALLBACK".to_string(),
        valid: parse_gs1_datamatrix(datamatrix).is_ok(),
        req_id: format!("local-{}", datamatrix.len()),
    }
}

/// Encodes a UTF-8 string into CP866 bytes for ESC/POS Cyrillic thermal printers,
/// stripping control bytes (`0x00..=0x1F` except `\n`) to prevent ESC/POS command injection.
#[must_use]
pub fn encode_cp866(text: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for ch in text.chars() {
        if ch == '\n' {
            out.push(b'\n');
            continue;
        }
        if ch.is_control() {
            continue;
        }
        let b = match ch {
            '\u{0020}'..='\u{007E}' => ch as u8,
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

fn format_rub_rounded(minor: i64) -> String {
    let sign = if minor < 0 { "-" } else { "" };
    let abs_minor = minor.unsigned_abs();
    let total_kopeks = (abs_minor + 50) / 100;
    let whole = total_kopeks / 100;
    let kopeks = total_kopeks % 100;
    format!("{sign}{whole}.{kopeks:02} RUB")
}

/// Generates ESC/POS raw receipt bytes for thermal receipt printers (with CP866).
#[must_use]
pub fn build_escpos_receipt(store_name: &str, doc_number: &str, total_minor: i64) -> Vec<u8> {
    build_escpos_receipt_detailed(store_name, doc_number, total_minor, &[], None)
}

/// Generates detailed ESC/POS receipt bytes including line items, VAT, and optional fiscal QR payload.
#[must_use]
pub fn build_escpos_receipt_detailed(
    store_name: &str,
    doc_number: &str,
    total_minor: i64,
    lines: &[ReceiptPrintLine],
    fiscal_qr: Option<&str>,
) -> Vec<u8> {
    let mut buf = Vec::new();
    // ESC @ (Initialize printer) + ESC t 17 (CP866 Cyrillic code page)
    buf.extend_from_slice(&[0x1B, 0x40, 0x1B, 0x74, 0x11]);
    buf.extend_from_slice(&encode_cp866(&format!("{store_name}\n")));
    buf.extend_from_slice(&encode_cp866(&format!("Receipt: {doc_number}\n")));
    for ln in lines {
        buf.extend_from_slice(&encode_cp866(&format!(
            "{} x{} {} (VAT {}%)\n",
            ln.name,
            ln.qty,
            format_rub_rounded(ln.price_minor),
            ln.vat_rate
        )));
    }
    buf.extend_from_slice(&encode_cp866(&format!(
        "TOTAL: {}\n",
        format_rub_rounded(total_minor)
    )));
    if let Some(qr) = fiscal_qr
        && !qr.is_empty()
    {
        buf.extend_from_slice(&encode_cp866(&format!("FD QR: {qr}\n")));
    }
    buf.extend_from_slice(b"\n\n");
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
        // Crash recovery: reset interrupted SENDING rows back to PENDING
        conn.execute(
            "UPDATE offline_receipts SET sync_state = 'PENDING' WHERE sync_state = 'SENDING'",
            [],
        )?;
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

    /// Claims all `PENDING` receipts by transitioning them to `SENDING`,
    /// returning full `receipt_type` and `payload_json`.
    ///
    /// # Errors
    /// Returns `rusqlite::Error` on database failure.
    pub fn claim_pending(&mut self) -> rusqlite::Result<Vec<ClaimedOfflineReceipt>> {
        let tx = self.conn.transaction()?;
        let mut out = Vec::new();
        {
            let mut stmt = tx.prepare(
                "SELECT sync_id, shift_id, receipt_type, payload_json, total_minor, synced
                 FROM offline_receipts WHERE sync_state = 'PENDING' ORDER BY created_at, sync_id",
            )?;
            let rows = stmt.query_map([], |row| {
                let synced_int: i64 = row.get(5)?;
                Ok(ClaimedOfflineReceipt {
                    sync_id: row.get(0)?,
                    shift_id: row.get(1)?,
                    receipt_type: row.get(2)?,
                    payload_json: row.get(3)?,
                    total_minor: row.get(4)?,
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

#[cfg(feature = "tauri-app")]
pub mod tauri_app {
    use super::*;

    pub struct PosState(pub std::sync::Mutex<SqliteWalStore>);

    #[tauri::command]
    pub fn pos_upsert_catalog(
        state: tauri::State<'_, PosState>,
        item: LocalCatalogItem,
    ) -> Result<(), String> {
        let store = state.0.lock().map_err(|e| e.to_string())?;
        store.upsert_catalog(&[item]).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_scan_barcode(
        state: tauri::State<'_, PosState>,
        barcode: String,
    ) -> Result<Option<LocalCatalogItem>, String> {
        let store = state.0.lock().map_err(|e| e.to_string())?;
        store.find_by_barcode(&barcode).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_enqueue_receipt(
        state: tauri::State<'_, PosState>,
        receipt: OfflineReceipt,
        receipt_type: String,
        payload_json: String,
    ) -> Result<bool, String> {
        let store = state.0.lock().map_err(|e| e.to_string())?;
        store
            .enqueue_receipt(&receipt, &receipt_type, &payload_json)
            .map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_pending_count(state: tauri::State<'_, PosState>) -> Result<usize, String> {
        let store = state.0.lock().map_err(|e| e.to_string())?;
        store.pending_count().map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_claim_pending(
        state: tauri::State<'_, PosState>,
    ) -> Result<Vec<ClaimedOfflineReceipt>, String> {
        let mut store = state.0.lock().map_err(|e| e.to_string())?;
        store.claim_pending().map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_ack_synced(
        state: tauri::State<'_, PosState>,
        sync_ids: Vec<String>,
    ) -> Result<(), String> {
        let mut store = state.0.lock().map_err(|e| e.to_string())?;
        store.ack_synced(&sync_ids).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_nack_failed(
        state: tauri::State<'_, PosState>,
        sync_ids: Vec<String>,
    ) -> Result<(), String> {
        let mut store = state.0.lock().map_err(|e| e.to_string())?;
        store.nack_failed(&sync_ids).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_encode_receipt(store_name: String, doc_number: String, total_minor: i64) -> Vec<u8> {
        build_escpos_receipt(&store_name, &doc_number, total_minor)
    }

    #[tauri::command]
    pub fn pos_encode_receipt_detailed(
        store_name: String,
        doc_number: String,
        total_minor: i64,
        lines: Vec<ReceiptPrintLine>,
        qr_payload: Option<String>,
    ) -> Vec<u8> {
        build_escpos_receipt_detailed(
            &store_name,
            &doc_number,
            total_minor,
            &lines,
            qr_payload.as_deref(),
        )
    }

    #[tauri::command]
    pub async fn pos_validate_marking(
        datamatrix: String,
        gis_mt_url: Option<String>,
        gis_mt_token: Option<String>,
        local_module_url: Option<String>,
    ) -> MarkingValidationResult {
        validate_marking_async(
            &datamatrix,
            gis_mt_url.as_deref(),
            gis_mt_token.as_deref(),
            local_module_url.as_deref(),
        )
        .await
    }

    pub fn run() {
        let store = SqliteWalStore::open(Path::new("bormosklad_pos.sqlite"))
            .expect("open BormoSklad POS SQLite WAL store");
        tauri::Builder::default()
            .manage(PosState(std::sync::Mutex::new(store)))
            .invoke_handler(tauri::generate_handler![
                pos_upsert_catalog,
                pos_scan_barcode,
                pos_enqueue_receipt,
                pos_pending_count,
                pos_claim_pending,
                pos_ack_synced,
                pos_nack_failed,
                pos_encode_receipt,
                pos_encode_receipt_detailed,
                pos_validate_marking
            ])
            .run(tauri::generate_context!())
            .expect("error while running BormoSklad POS");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn offline_1000_receipts_sync_without_duplicates() {
        let mut queue = OfflineSyncQueue::default();
        for i in 0..1000 {
            let r = OfflineReceipt {
                sync_id: format!("pos-sync-{i:04}"),
                shift_id: "shift-1".to_string(),
                total_minor: 100_0000,
                synced: false,
            };
            assert!(queue.enqueue_receipt(r.clone()));
            assert!(!queue.enqueue_receipt(r));
        }
        assert_eq!(queue.pending_count(), 1000);
        let drained = queue.drain_pending();
        assert_eq!(drained.len(), 1000);
        assert_eq!(queue.pending_count(), 0);
    }

    #[test]
    fn chestny_znak_permissive_fallback_on_timeout() {
        let online = validate_marking_permissive("010460000000000121abc", 400, Some(true));
        assert_eq!(online.source, "GIS_MT_ONLINE");
        assert!(online.valid);

        let fallback = validate_marking_permissive("010460000000000121abc", 1600, None);
        assert_eq!(fallback.source, "LOCAL_MODULE_FALLBACK");
        assert!(fallback.valid);

        let parsed = parse_gs1_datamatrix("010460000000000121serial1\x1d91abcd\x1d92xyz")
            .expect("valid gs1");
        assert_eq!(parsed.gtin, "04600000000001");
        assert_eq!(parsed.serial, "serial1");
        assert!(parsed.has_crypto_tail);
        assert!(parse_gs1_datamatrix("bad-code").is_err());
    }

    #[test]
    fn escpos_receipt_generation_and_injection_blocked() {
        let bytes = build_escpos_receipt("Store 1", "CHK-1", 250_0000);
        assert!(bytes.starts_with(&[0x1B, 0x40, 0x1B, 0x74, 0x11]));
        assert!(bytes.ends_with(&[0x1D, 0x56, 0x00]));

        // Control bytes (ESC/GS injection) must be stripped by encode_cp866
        let injected = encode_cp866("Товар\x1B\x56\x00\x07\nЦена");
        assert!(!injected.contains(&0x1B));
        assert!(!injected.contains(&0x07));
        assert!(injected.contains(&b'\n'));

        let neg_bytes = build_escpos_receipt("Store 1", "CHK-2", -5050);
        let neg_text = String::from_utf8_lossy(&neg_bytes);
        assert!(neg_text.contains("TOTAL: -0.51 RUB"));
    }

    #[test]
    fn sqlite_wal_store_persists_catalog_1000_receipts_and_crash_recovery() {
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
                    .enqueue_receipt(&r, "SELL", "{\"k\":1}")
                    .expect("enqueue first")
            );
            assert!(
                !store
                    .enqueue_receipt(&r, "SELL", "{\"k\":1}")
                    .expect("duplicate ignored")
            );
        }
        assert_eq!(store.pending_count().expect("pending"), 1000);
        let claimed = store.claim_pending().expect("claim");
        assert_eq!(claimed.len(), 1000);
        assert_eq!(claimed[0].receipt_type, "SELL");
        assert_eq!(claimed[0].payload_json, "{\"k\":1}");
        assert_eq!(store.pending_count().expect("pending after claim"), 0);

        // Simulate crash recovery on file-backed DB: SENDING -> PENDING on reopen
        let tmp_path = std::env::temp_dir().join("bormosklad_pos_crash_test.db");
        let _ = std::fs::remove_file(&tmp_path);
        {
            let mut fstore = SqliteWalStore::open(&tmp_path).expect("open file db");
            fstore
                .enqueue_receipt(
                    &OfflineReceipt {
                        sync_id: "crash-1".to_string(),
                        shift_id: "sh-1".to_string(),
                        total_minor: 10_0000,
                        synced: false,
                    },
                    "SELL",
                    "{}",
                )
                .expect("enqueue");
            let c = fstore.claim_pending().expect("claim");
            assert_eq!(c.len(), 1);
        }
        {
            let reopened = SqliteWalStore::open(&tmp_path).expect("reopen file db");
            assert_eq!(reopened.pending_count().expect("recovered pending"), 1);
        }
        let _ = std::fs::remove_file(&tmp_path);
    }
}
