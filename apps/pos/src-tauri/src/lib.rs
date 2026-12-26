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

/// Evaluates a single GIS MT True API `codes[]` JSON entry per PP RF 1944,
/// including `expireDate` verification against current UTC time.
#[must_use]
pub fn evaluate_gis_mt_code_entry(entry: &serde_json::Value) -> bool {
    let valid = entry
        .get("valid")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false);
    let verified = entry
        .get("verified")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(true);
    let realizable = entry
        .get("realizable")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(true);
    let sold = entry
        .get("sold")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false);
    let blocked = entry
        .get("isBlocked")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false);
    if !(valid && verified && realizable && !sold && !blocked) {
        return false;
    }
    if let Some(exp_str) = entry.get("expireDate").and_then(serde_json::Value::as_str)
        && !exp_str.trim().is_empty()
    {
        let now_secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| i64::try_from(d.as_secs()).unwrap_or(i64::MAX));
        if let Some(exp_secs) = parse_iso8601_utc_secs(exp_str.trim())
            && exp_secs < now_secs
        {
            return false;
        }
    }
    true
}

/// Minimal ISO-8601 UTC date/datetime parser returning Unix epoch seconds without extra crates.
fn parse_iso8601_utc_secs(s: &str) -> Option<i64> {
    let date_part = s.split(['T', ' ']).next()?;
    let mut parts = date_part.split('-');
    let y: i64 = parts.next()?.parse().ok()?;
    let m: i64 = parts.next()?.parse().ok()?;
    let d: i64 = parts.next()?.parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    // Days from civil date (Howard Hinnant algorithm)
    let yr = if m <= 2 { y - 1 } else { y };
    let era = yr.div_euclid(400);
    let yoe = yr - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    // End of day (23:59:59 UTC) if only date is given so goods remain valid through expiry date
    let time_secs = if let Some(rest) = s.split(['T', ' ']).nth(1) {
        let t_clean = rest.trim_end_matches('Z').split(['+', '-']).next()?;
        let mut tp = t_clean.split(':');
        let hh: i64 = tp.next().and_then(|v| v.parse().ok()).unwrap_or(23);
        let mm: i64 = tp.next().and_then(|v| v.parse().ok()).unwrap_or(59);
        let ss: i64 = tp
            .next()
            .and_then(|v| v.split('.').next()?.parse().ok())
            .unwrap_or(59);
        hh * 3600 + mm * 60 + ss
    } else {
        86_399
    };
    Some(days * 86_400 + time_secs)
}

/// Validates a raw TCP thermal printer target to prevent SSRF (blocks IMDS & public IPs).
/// Only loopback (`127.0.0.1`) or RFC1918 private LAN IPv4 addresses on port `9100` (or `1024..=65535`) are allowed.
///
/// # Errors
/// Returns an error string if the host is empty, non-literal, link-local/public, or port is disallowed.
pub fn validate_tcp_printer_target(host: &str, port: u16) -> Result<(), String> {
    let trimmed = host.trim();
    if trimmed.is_empty() {
        return Err("Printer host cannot be empty".to_string());
    }
    if port != 9100 && port < 1024 {
        return Err(format!("Disallowed printer port: {port}"));
    }
    let ip: std::net::IpAddr = trimmed
        .parse()
        .map_err(|_| format!("Printer host must be a literal LAN IPv4/IPv6 address: {trimmed}"))?;
    match ip {
        std::net::IpAddr::V4(v4) => {
            if v4.is_link_local() {
                return Err("Blocked link-local/IMDS printer target".to_string());
            }
            if v4.is_loopback() || v4.is_private() {
                Ok(())
            } else {
                Err("Blocked public IPv4 printer target".to_string())
            }
        }
        std::net::IpAddr::V6(v6) => {
            if v6.is_loopback() {
                Ok(())
            } else {
                Err("Blocked non-loopback IPv6 printer target".to_string())
            }
        }
    }
}

/// Evaluates a Chestny ZNAK Local Module response JSON (`results[0]` or root object).
/// Rejects the code when `isBlocked == true || isSold == true || valid == false`.
#[must_use]
pub fn evaluate_local_module_response(val: &serde_json::Value) -> bool {
    let entry = val.get("results").and_then(|r| r.get(0)).unwrap_or(val);
    let is_blocked = entry
        .get("isBlocked")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false);
    let is_sold = entry
        .get("isSold")
        .and_then(serde_json::Value::as_bool)
        .or_else(|| entry.get("sold").and_then(serde_json::Value::as_bool))
        .unwrap_or(false);
    let valid = entry
        .get("valid")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(true);
    !is_blocked && !is_sold && valid
}

async fn resolve_gis_mt_cdn_base(
    client: &reqwest::Client,
    base: &str,
    gis_mt_token: Option<&str>,
    gis_mt_api_key: Option<&str>,
    cdn_cache: Option<&std::sync::Mutex<Option<(String, std::time::Instant)>>>,
) -> String {
    let mut target_base = base.trim_end_matches('/').to_string();
    let Some(cache) = cdn_cache else {
        return target_base;
    };
    let cached = cache
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .filter(|(_, ts)| ts.elapsed() < Duration::from_mins(15));
    if let Some((host, _)) = cached {
        return host;
    }
    let mut disc = client.get(format!("{target_base}/api/v4/true-api/cdn/info"));
    if let Some(tok) = gis_mt_token.filter(|t| !t.is_empty()) {
        disc = disc.bearer_auth(tok);
    }
    if let Some(k) = gis_mt_api_key.filter(|k| !k.is_empty()) {
        disc = disc.header("X-API-KEY", k);
    }
    if let Ok(resp) = disc.send().await
        && resp.status().is_success()
        && let Ok(val) = resp.json::<serde_json::Value>().await
        && let Some(host) = val
            .get("hosts")
            .and_then(|h| h.get(0))
            .and_then(|h| h.get("host"))
            .and_then(serde_json::Value::as_str)
    {
        let clean = host.trim_end_matches('/').to_string();
        if let Ok(mut g) = cache.lock() {
            *g = Some((clean.clone(), std::time::Instant::now()));
        }
        target_base = clean;
    }
    target_base
}

/// Async Chestny ZNAK (GIS MT True API + CDN discovery + Local Module) check.
/// Fail-closed by default (`allow_offline_structural_fallback = false`).
#[allow(clippy::too_many_arguments)]
pub async fn validate_marking_async(
    datamatrix: &str,
    client: &reqwest::Client,
    gis_mt_url: Option<&str>,
    gis_mt_token: Option<&str>,
    gis_mt_api_key: Option<&str>,
    local_module_url: Option<&str>,
    local_module_basic: Option<(&str, &str)>,
    cdn_cache: Option<&std::sync::Mutex<Option<(String, std::time::Instant)>>>,
    allow_offline_structural_fallback: bool,
) -> MarkingValidationResult {
    if let Some(base) = gis_mt_url
        && !base.is_empty()
        && (gis_mt_token.is_some_and(|t| !t.is_empty())
            || gis_mt_api_key.is_some_and(|k| !k.is_empty()))
    {
        let target_base =
            resolve_gis_mt_cdn_base(client, base, gis_mt_token, gis_mt_api_key, cdn_cache).await;
        let url = format!("{target_base}/api/v4/true-api/codes/check");
        let mut req = client
            .post(url)
            .json(&serde_json::json!({ "codes": [datamatrix] }));
        if let Some(tok) = gis_mt_token.filter(|t| !t.is_empty()) {
            req = req.bearer_auth(tok);
        }
        if let Some(k) = gis_mt_api_key.filter(|k| !k.is_empty()) {
            req = req.header("X-API-KEY", k);
        }
        if let Ok(resp) = req.send().await
            && resp.status().is_success()
            && let Ok(val) = resp.json::<serde_json::Value>().await
            && let Some(first) = val.get("codes").and_then(|c| c.get(0))
        {
            let valid = evaluate_gis_mt_code_entry(first);
            let req_id = val
                .get("reqId")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("gis-mt")
                .to_string();
            let req_ts = val
                .get("reqTimestamp")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(0);
            // Format FFD 1.2 Tag 1260/1265 metadata in req_id string for receipt payload
            let ffd_tag = format!("FOIV=030&DATE=20231121&NUM=1944&UUID={req_id}&TIME={req_ts}");
            return MarkingValidationResult {
                code: datamatrix.to_string(),
                source: "GIS_MT_ONLINE".to_string(),
                valid,
                req_id: ffd_tag,
            };
        }
    }

    if let Some(local_base) = local_module_url
        && !local_base.is_empty()
    {
        let url = format!("{}/api/v1/cis/check", local_base.trim_end_matches('/'));
        let mut req = client
            .post(url)
            .json(&serde_json::json!({ "cis": datamatrix }));
        if let Some((user, pass)) = local_module_basic {
            req = req.basic_auth(user, Some(pass));
        }
        if let Ok(resp) = req.send().await
            && resp.status().is_success()
            && let Ok(val) = resp.json::<serde_json::Value>().await
        {
            return MarkingValidationResult {
                code: datamatrix.to_string(),
                source: "LOCAL_MODULE_ONLINE".to_string(),
                valid: evaluate_local_module_response(&val),
                req_id: "local-module".to_string(),
            };
        }
    }

    if allow_offline_structural_fallback {
        return MarkingValidationResult {
            code: datamatrix.to_string(),
            source: "LOCAL_MODULE_FALLBACK".to_string(),
            valid: parse_gs1_datamatrix(datamatrix).is_ok(),
            req_id: format!("local-{}", datamatrix.len()),
        };
    }

    MarkingValidationResult {
        code: datamatrix.to_string(),
        source: "FAIL_CLOSED_OFFLINE".to_string(),
        valid: false,
        req_id: "offline-blocked".to_string(),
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
        let changed = self.conn.execute(
            "INSERT OR IGNORE INTO offline_receipts
             (sync_id, shift_id, receipt_type, payload_json, total_minor, sync_state, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, datetime('now'))",
            params![
                receipt.sync_id,
                receipt.shift_id,
                receipt_type,
                payload_json,
                receipt.total_minor,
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
                "UPDATE offline_receipts SET sync_state = 'SYNCED'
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
#[allow(
    clippy::needless_pass_by_value,
    clippy::missing_errors_doc,
    clippy::missing_panics_doc,
    clippy::must_use_candidate,
    clippy::wildcard_imports
)]
pub mod tauri_app {
    use super::*;

    pub struct PosState {
        pub store: std::sync::Mutex<SqliteWalStore>,
        pub http: reqwest::Client,
        pub cdn_cache: std::sync::Mutex<Option<(String, std::time::Instant)>>,
    }

    #[tauri::command]
    pub fn pos_upsert_catalog(
        state: tauri::State<'_, PosState>,
        item: LocalCatalogItem,
    ) -> Result<(), String> {
        let store = state.store.lock().map_err(|e| e.to_string())?;
        store.upsert_catalog_item(&item).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_scan_barcode(
        state: tauri::State<'_, PosState>,
        barcode: String,
    ) -> Result<Option<LocalCatalogItem>, String> {
        let store = state.store.lock().map_err(|e| e.to_string())?;
        store.scan_barcode(&barcode).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_enqueue_receipt(
        state: tauri::State<'_, PosState>,
        receipt: OfflineReceipt,
        receipt_type: String,
        payload_json: String,
    ) -> Result<bool, String> {
        let store = state.store.lock().map_err(|e| e.to_string())?;
        store
            .enqueue_receipt(&receipt, &receipt_type, &payload_json)
            .map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_pending_count(state: tauri::State<'_, PosState>) -> Result<usize, String> {
        let store = state.store.lock().map_err(|e| e.to_string())?;
        store.pending_count().map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_claim_pending(
        state: tauri::State<'_, PosState>,
    ) -> Result<Vec<ClaimedOfflineReceipt>, String> {
        let mut store = state.store.lock().map_err(|e| e.to_string())?;
        store.claim_pending().map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_ack_synced(
        state: tauri::State<'_, PosState>,
        sync_ids: Vec<String>,
    ) -> Result<(), String> {
        let mut store = state.store.lock().map_err(|e| e.to_string())?;
        store.ack_synced(&sync_ids).map_err(|e| e.to_string())
    }

    #[tauri::command]
    pub fn pos_nack_failed(
        state: tauri::State<'_, PosState>,
        sync_ids: Vec<String>,
    ) -> Result<(), String> {
        let mut store = state.store.lock().map_err(|e| e.to_string())?;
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
    #[allow(clippy::too_many_arguments)]
    pub async fn pos_validate_marking(
        state: tauri::State<'_, PosState>,
        datamatrix: String,
        gis_mt_url: Option<String>,
        gis_mt_token: Option<String>,
        gis_mt_api_key: Option<String>,
        local_module_url: Option<String>,
        local_module_user: Option<String>,
        local_module_pass: Option<String>,
        allow_offline_structural_fallback: Option<bool>,
    ) -> Result<MarkingValidationResult, String> {
        let basic = match (local_module_user.as_deref(), local_module_pass.as_deref()) {
            (Some(u), Some(p)) if !u.is_empty() => Some((u, p)),
            _ => None,
        };
        Ok(validate_marking_async(
            &datamatrix,
            &state.http,
            gis_mt_url.as_deref(),
            gis_mt_token.as_deref(),
            gis_mt_api_key.as_deref(),
            local_module_url.as_deref(),
            basic,
            Some(&state.cdn_cache),
            allow_offline_structural_fallback.unwrap_or(false),
        )
        .await)
    }

    #[tauri::command]
    pub async fn pos_print_tcp(
        host: String,
        port: u16,
        raw_bytes: Vec<u8>,
    ) -> Result<usize, String> {
        use tokio::io::AsyncWriteExt;

        validate_tcp_printer_target(&host, port)?;
        let addr = format!("{}:{}", host.trim(), port);
        let mut stream = tokio::time::timeout(
            Duration::from_secs(3),
            tokio::net::TcpStream::connect(&addr),
        )
        .await
        .map_err(|_| format!("Printer connection timeout: {addr}"))?
        .map_err(|e| format!("Printer connection failed: {e}"))?;
        tokio::time::timeout(Duration::from_secs(3), stream.write_all(&raw_bytes))
            .await
            .map_err(|_| "Printer write timeout".to_string())?
            .map_err(|e| format!("Printer write failed: {e}"))?;
        Ok(raw_bytes.len())
    }

    pub fn run() {
        use tauri::Manager;

        tauri::Builder::default()
            .setup(|app| {
                let data_dir = app.path().app_data_dir()?;
                std::fs::create_dir_all(&data_dir)?;
                let db_path = data_dir.join("bormosklad_pos.sqlite");
                let store = SqliteWalStore::open(&db_path)?;
                let http = reqwest::Client::builder()
                    .timeout(Duration::from_millis(1_500))
                    .build()?;
                app.manage(PosState {
                    store: std::sync::Mutex::new(store),
                    http,
                    cdn_cache: std::sync::Mutex::new(None),
                });
                Ok(())
            })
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
                pos_validate_marking,
                pos_print_tcp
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

        let special = encode_cp866("Ёё№");
        assert_eq!(special, vec![0xF0, 0xF1, 0xFC]);

        assert!(evaluate_gis_mt_code_entry(&serde_json::json!({
            "valid": true, "verified": true, "realizable": true, "sold": false, "isBlocked": false
        })));
        assert!(!evaluate_gis_mt_code_entry(&serde_json::json!({
            "valid": true, "verified": true, "realizable": true, "sold": true, "isBlocked": false
        })));
        assert!(!evaluate_gis_mt_code_entry(&serde_json::json!({
            "valid": true, "verified": true, "realizable": true, "sold": false, "isBlocked": true
        })));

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

    #[test]
    fn f9_expire_date_rejected_when_past_and_accepted_when_future() {
        assert!(!evaluate_gis_mt_code_entry(&serde_json::json!({
            "valid": true, "verified": true, "realizable": true, "sold": false, "isBlocked": false,
            "expireDate": "2020-01-01"
        })));
        assert!(evaluate_gis_mt_code_entry(&serde_json::json!({
            "valid": true, "verified": true, "realizable": true, "sold": false, "isBlocked": false,
            "expireDate": "2099-12-31T23:59:59Z"
        })));
    }

    #[test]
    fn f9_validate_tcp_printer_target_blocks_ssrf() {
        assert!(validate_tcp_printer_target("192.168.1.50", 9100).is_ok());
        assert!(validate_tcp_printer_target("127.0.0.1", 9100).is_ok());
        assert!(validate_tcp_printer_target("10.0.0.15", 9100).is_ok());
        assert!(validate_tcp_printer_target("169.254.169.254", 9100).is_err());
        assert!(validate_tcp_printer_target("8.8.8.8", 9100).is_err());
        assert!(validate_tcp_printer_target("192.168.1.50", 22).is_err());
        assert!(validate_tcp_printer_target("printer.example.com", 9100).is_err());
    }

    #[tokio::test]
    async fn f9_validate_marking_async_fail_closed_by_default() {
        let client = reqwest::Client::builder()
            .timeout(Duration::from_millis(200))
            .build()
            .expect("client");
        let res = validate_marking_async(
            "010460000000000121abc",
            &client,
            None,
            None,
            None,
            None,
            None,
            None,
            false,
        )
        .await;
        assert_eq!(res.source, "FAIL_CLOSED_OFFLINE");
        assert!(!res.valid);

        let fallback = validate_marking_async(
            "010460000000000121abc",
            &client,
            None,
            None,
            None,
            None,
            None,
            None,
            true,
        )
        .await;
        assert_eq!(fallback.source, "LOCAL_MODULE_FALLBACK");
        assert!(fallback.valid);
    }

    #[test]
    fn f9_local_module_rejects_blocked_and_sold() {
        assert!(evaluate_local_module_response(&serde_json::json!({
            "results": [{"valid": true, "isBlocked": false, "isSold": false}]
        })));
        assert!(!evaluate_local_module_response(&serde_json::json!({
            "results": [{"valid": true, "isBlocked": true, "isSold": false}]
        })));
        assert!(!evaluate_local_module_response(&serde_json::json!({
            "results": [{"valid": true, "isBlocked": false, "isSold": true}]
        })));
        assert!(!evaluate_local_module_response(&serde_json::json!({
            "valid": false, "isBlocked": false, "isSold": false
        })));
        assert!(!evaluate_local_module_response(&serde_json::json!({
            "isBlocked": true
        })));
    }
}
