use std::sync::LazyLock;

use pyo3::prelude::*;
use pyo3::types::PyBytes;
use serde_json::{Value, json};
use typst::foundations::{Dict, Str, Value as TypstValue};
use typst_as_lib::TypstEngine;
use typst_pdf::PdfOptions;

use crate::BormoSkladPrintingError;

const SUPPORTED_TEMPLATES: &[&str] = &["upd", "torg12", "invoice", "act", "picking_list"];

const FONT_REGULAR: &[u8] = include_bytes!("../fonts/LiberationSans-Regular.ttf");
const FONT_BOLD: &[u8] = include_bytes!("../fonts/LiberationSans-Bold.ttf");

const TPL_UPD: &str = include_str!("../templates/upd.typ");
const TPL_TORG12: &str = include_str!("../templates/torg12.typ");
const TPL_INVOICE: &str = include_str!("../templates/invoice.typ");
const TPL_ACT: &str = include_str!("../templates/act.typ");
const TPL_PICKING: &str = include_str!("../templates/picking_list.typ");

static ENGINE: LazyLock<TypstEngine> = LazyLock::new(|| {
    TypstEngine::builder()
        .fonts([FONT_REGULAR, FONT_BOLD])
        .with_static_source_file_resolver([
            ("upd.typ", TPL_UPD),
            ("torg12.typ", TPL_TORG12),
            ("invoice.typ", TPL_INVOICE),
            ("act.typ", TPL_ACT),
            ("picking_list.typ", TPL_PICKING),
        ])
        .build()
});

/// Generates a minimal ZPL II thermal label containing a GS1 `DataMatrix` (`^BXN`)
/// with UTF-8 (`^CI28`), format ID 6 (`~1` for FNC1), and `^FH\` (`\1D` for `<GS>`).
#[pyfunction]
#[pyo3(signature = (title, gs1_code, x=30, y=30))]
#[must_use]
pub fn build_zpl_datamatrix_label(title: &str, gs1_code: &str, x: u32, y: u32) -> String {
    let safe_title = sanitize_zpl_text(title);
    let safe_code = sanitize_zpl_code(gs1_code);
    format!(
        "^XA\n^CI28\n^FO{x},{y}^A0N,28,28^FD{safe_title}^FS\n^FO{x},{}^BXN,4,200,0,0,6,~^FH\\^FD~1{safe_code}^FS\n^XZ\n",
        y.saturating_add(40),
    )
}

fn sanitize_zpl_text(s: &str) -> String {
    s.chars()
        .map(|c| {
            if c == '^' || c == '~' || c.is_control() {
                ' '
            } else {
                c
            }
        })
        .collect()
}

fn sanitize_zpl_code(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\5C"),
            '~' => out.push_str("\\7E"),
            '\x1d' => out.push_str("\\1D"),
            '^' => {}
            c if c.is_control() => {}
            _ => out.push(c),
        }
    }
    out
}

fn sanitize_tspl_text(s: &str) -> String {
    s.chars()
        .map(|c| {
            if c == '"' {
                '\''
            } else if c.is_control() {
                ' '
            } else {
                c
            }
        })
        .collect()
}

fn sanitize_tspl_code(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c == '\x1d' {
            out.push_str("~d029");
        } else if c != '"' && !c.is_control() {
            out.push(c);
        }
    }
    out
}

fn ru_plural(n: u64, one: &'static str, few: &'static str, many: &'static str) -> &'static str {
    let m100 = n % 100;
    let m10 = n % 10;
    if (11..=14).contains(&m100) {
        many
    } else if m10 == 1 {
        one
    } else if (2..=4).contains(&m10) {
        few
    } else {
        many
    }
}

fn triad_to_words(num: u64, feminine: bool) -> String {
    const HUNDREDS: [&str; 10] = [
        "",
        "сто",
        "двести",
        "триста",
        "четыреста",
        "пятьсот",
        "шестьсот",
        "семьсот",
        "восемьсот",
        "девятьсот",
    ];
    const TENS: [&str; 10] = [
        "",
        "",
        "двадцать",
        "тридцать",
        "сорок",
        "пятьдесят",
        "шестьдесят",
        "семьдесят",
        "восемьдесят",
        "девяносто",
    ];
    const TEENS: [&str; 10] = [
        "десять",
        "одиннадцать",
        "двенадцать",
        "тринадцать",
        "четырнадцать",
        "пятнадцать",
        "шестнадцать",
        "семнадцать",
        "восемнадцать",
        "девятнадцать",
    ];
    const ONES_M: [&str; 10] = [
        "",
        "один",
        "два",
        "три",
        "четыре",
        "пять",
        "шесть",
        "семь",
        "восемь",
        "девять",
    ];
    const ONES_F: [&str; 10] = [
        "",
        "одна",
        "две",
        "три",
        "четыре",
        "пять",
        "шесть",
        "семь",
        "восемь",
        "девять",
    ];
    let mut parts: Vec<&str> = Vec::new();
    let h = usize::try_from((num / 100) % 10).unwrap_or(0);
    let t = usize::try_from((num / 10) % 10).unwrap_or(0);
    let o = usize::try_from(num % 10).unwrap_or(0);
    if h > 0 {
        parts.push(HUNDREDS[h]);
    }
    if t == 1 {
        parts.push(TEENS[o]);
    } else {
        if t > 1 {
            parts.push(TENS[t]);
        }
        if o > 0 {
            parts.push(if feminine { ONES_F[o] } else { ONES_M[o] });
        }
    }
    parts.join(" ")
}

fn amount_in_words(minor: i64, currency: &str) -> String {
    let abs = minor.unsigned_abs();
    let total_cents = (abs + 50) / 100;
    let whole = total_cents / 100;
    let frac = total_cents % 100;

    let mut words: Vec<String> = Vec::new();
    if minor < 0 {
        words.push("минус".to_string());
    }
    if whole == 0 {
        words.push("ноль".to_string());
    } else {
        let billions = (whole / 1_000_000_000) % 1_000;
        let millions = (whole / 1_000_000) % 1_000;
        let thousands = (whole / 1_000) % 1_000;
        let units = whole % 1_000;
        if billions > 0 {
            words.push(triad_to_words(billions, false));
            words.push(ru_plural(billions, "миллиард", "миллиарда", "миллиардов").to_string());
        }
        if millions > 0 {
            words.push(triad_to_words(millions, false));
            words.push(ru_plural(millions, "миллион", "миллиона", "миллионов").to_string());
        }
        if thousands > 0 {
            words.push(triad_to_words(thousands, true));
            words.push(ru_plural(thousands, "тысяча", "тысячи", "тысяч").to_string());
        }
        if units > 0 {
            words.push(triad_to_words(units, false));
        }
    }
    let code = currency.trim().to_ascii_uppercase();
    let sentence = match code.as_str() {
        "RUB" | "RUR" | "" => {
            let major = ru_plural(whole, "рубль", "рубля", "рублей");
            let minor_w = ru_plural(frac, "копейка", "копейки", "копеек");
            format!("{} {major} {frac:02} {minor_w}", words.join(" "))
        }
        "USD" => {
            let major = ru_plural(whole, "доллар США", "доллара США", "долларов США");
            let minor_w = ru_plural(frac, "цент", "цента", "центов");
            format!("{} {major} {frac:02} {minor_w}", words.join(" "))
        }
        "EUR" => {
            let minor_w = ru_plural(frac, "цент", "цента", "центов");
            format!("{} евро {frac:02} {minor_w}", words.join(" "))
        }
        other => format!("{} ({whole}.{frac:02} {other})", words.join(" ")),
    };
    let mut chars = sentence.chars();
    match chars.next() {
        Some(first) => format!("{}{}", first.to_uppercase(), chars.as_str()),
        None => sentence,
    }
}

#[cfg(test)]
fn amount_in_words_rub(minor: i64) -> String {
    amount_in_words(minor, "RUB")
}

fn format_minor_money(minor: i64, currency: &str) -> String {
    let sign = if minor < 0 { "-" } else { "" };
    let abs = minor.unsigned_abs();
    let rounded_kopeks = (abs + 50) / 100;
    let whole = rounded_kopeks / 100;
    let kopeks = rounded_kopeks % 100;
    format!("{sign}{whole}.{kopeks:02} {currency}")
}

fn val_str<'a>(obj: &'a Value, keys: &[&str]) -> Option<&'a str> {
    for k in keys {
        if let Some(s) = obj.get(*k).and_then(Value::as_str) {
            return Some(s);
        }
    }
    None
}

fn val_i64(obj: &Value, keys: &[&str]) -> Option<i64> {
    for k in keys {
        if let Some(v) = obj.get(*k) {
            if let Some(n) = v.as_i64() {
                return Some(n);
            }
            if let Some(s) = v.as_str()
                && let Ok(n) = s.parse::<i64>()
            {
                return Some(n);
            }
        }
    }
    None
}

fn compute_selling_line_sum_minor_opt(pos: &Value, root: &Value, price_minor: i64) -> Option<i64> {
    if let Some(explicit_sum) = val_i64(pos, &["sum_minor"]) {
        return Some(explicit_sum);
    }
    let qty_scaled: i128 = pos
        .get("quantity")
        .and_then(|q| {
            q.as_str()
                .map(ToString::to_string)
                .or_else(|| Some(q.to_string()))
        })
        .and_then(|s| parse_decimal_scaled(&s))
        .unwrap_or(1_000_000);
    let discount_bps = i128::from(val_i64(pos, &["discount_bps"]).unwrap_or(0));
    let vat_rate = i128::from(val_i64(pos, &["vat_rate", "vat"]).unwrap_or(0));
    let vat_enabled = root
        .get("vat_enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let vat_included = root
        .get("vat_included")
        .and_then(Value::as_bool)
        .unwrap_or(true);

    let gross = round_div_half_up(qty_scaled.checked_mul(i128::from(price_minor))?, 1_000_000);
    let mut net = if discount_bps > 0 {
        round_div_half_up(gross.checked_mul(10_000 - discount_bps)?, 10_000)
    } else {
        gross
    };
    if vat_enabled && !vat_included && vat_rate > 0 {
        net = round_div_half_up(net.checked_mul(100 + vat_rate)?, 100);
    }
    i64::try_from(net).ok()
}

const fn round_div_half_up(num: i128, den: i128) -> i128 {
    if num < 0 {
        -((-num + den / 2) / den)
    } else {
        (num + den / 2) / den
    }
}

fn compute_selling_line_sum_minor_safe(pos: &Value, root: &Value, price_minor: i64) -> i64 {
    compute_selling_line_sum_minor_opt(pos, root, price_minor).unwrap_or(price_minor)
}

fn parse_decimal_scaled(raw: &str) -> Option<i128> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    let (is_neg, unsigned_str) = if let Some(rest) = trimmed.strip_prefix('-') {
        (true, rest)
    } else if let Some(rest) = trimmed.strip_prefix('+') {
        (false, rest)
    } else {
        (false, trimmed)
    };
    let (int_part, frac_part) = unsigned_str.split_once('.').unwrap_or((unsigned_str, ""));
    let whole: i128 = if int_part.is_empty() {
        0
    } else {
        int_part.parse().ok()?
    };
    if whole < 0 {
        return None;
    }
    let mut frac_digits = String::with_capacity(6);
    for ch in frac_part.chars().take(6) {
        if !ch.is_ascii_digit() {
            return None;
        }
        frac_digits.push(ch);
    }
    while frac_digits.len() < 6 {
        frac_digits.push('0');
    }
    let frac: i128 = frac_digits.parse().ok()?;
    let mag = whole.checked_mul(1_000_000)?.checked_add(frac)?;
    Some(if is_neg { -mag } else { mag })
}

fn format_qty_scaled(qty_scaled: i128) -> String {
    let sign = if qty_scaled < 0 { "-" } else { "" };
    let abs = qty_scaled.unsigned_abs();
    let whole = abs / 1_000_000;
    let frac = abs % 1_000_000;
    if frac == 0 {
        format!("{sign}{whole}")
    } else {
        let frac_str = format!("{frac:06}");
        let trimmed = frac_str.trim_end_matches('0');
        format!("{sign}{whole}.{trimmed}")
    }
}

fn extract_party_info(root: &Value, prefix: &str, nested_key: &str) -> Value {
    let nested = root.get(nested_key);
    let k_name = format!("{prefix}_name");
    let k_inn = format!("{prefix}_inn");
    let k_kpp = format!("{prefix}_kpp");
    let k_addr = format!("{prefix}_address");
    let k_bank = format!("{prefix}_bank");
    let name = val_str(root, &[&k_name])
        .or_else(|| nested.and_then(|o| val_str(o, &["name"])))
        .unwrap_or("-");
    let inn = val_str(root, &[&k_inn])
        .or_else(|| nested.and_then(|o| val_str(o, &["inn"])))
        .unwrap_or("-");
    let kpp = val_str(root, &[&k_kpp])
        .or_else(|| nested.and_then(|o| val_str(o, &["kpp"])))
        .unwrap_or("-");
    let address = val_str(root, &[&k_addr])
        .or_else(|| nested.and_then(|o| val_str(o, &["legal_address", "address"])))
        .unwrap_or("-");
    let bank_info = val_str(root, &[&k_bank])
        .or_else(|| nested.and_then(|o| val_str(o, &["bank_info"])))
        .unwrap_or("-");
    json!({
        "name": name,
        "inn": inn,
        "kpp": kpp,
        "address": address,
        "bank_info": bank_info,
    })
}

fn build_typst_position(
    idx: usize,
    pos: &Value,
    root: &Value,
    currency: &str,
    vat_enabled: bool,
) -> (Value, i128, i64, i64) {
    let item = val_str(pos, &["assortment_name", "name", "assortment_id"]).unwrap_or("Товар");
    let sku = val_str(pos, &["sku", "code", "article"]).unwrap_or("-");
    let uom = val_str(pos, &["uom_name", "uom"]).unwrap_or("шт.");
    let qty_str = pos.get("quantity").map_or_else(
        || String::from("0"),
        |q| {
            q.as_str()
                .map_or_else(|| q.to_string(), ToString::to_string)
        },
    );
    let qty_scaled = parse_decimal_scaled(&qty_str).unwrap_or(0);
    let price_minor = val_i64(pos, &["price_minor", "price"]).unwrap_or(0);
    let line_sum = compute_selling_line_sum_minor_safe(pos, root, price_minor);
    let vat_rate = val_i64(pos, &["vat_rate", "vat"]).unwrap_or(0);
    let vat_label = if !vat_enabled {
        String::from("Без НДС")
    } else if vat_rate == 0 {
        String::from("0%")
    } else {
        format!("{vat_rate}%")
    };
    let vat_minor = if vat_enabled && vat_rate > 0 {
        let rate_i = i128::from(vat_rate);
        let sum_i = i128::from(line_sum);
        let v = round_div_half_up(sum_i.saturating_mul(rate_i), 100 + rate_i);
        i64::try_from(v).unwrap_or(0)
    } else {
        0
    };
    let uom_code = val_str(pos, &["uom_code"]).unwrap_or("796");
    let discount_bps = val_i64(pos, &["discount_bps"]).unwrap_or(0);
    let discount_fmt = if discount_bps > 0 {
        format!("{}.{:02}%", discount_bps / 100, discount_bps % 100)
    } else {
        String::from("-")
    };
    let tracking_codes = pos
        .get("tracking_codes")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(", ")
        })
        .unwrap_or_default();
    let val = json!({
        "idx": idx + 1,
        "sku": sku,
        "name": item,
        "uom": uom,
        "uom_code": uom_code,
        "qty": format_qty_scaled(qty_scaled),
        "price_fmt": format_minor_money(price_minor, currency),
        "discount_fmt": discount_fmt,
        "vat_rate": if vat_enabled { vat_rate } else { 0 },
        "vat_label": vat_label,
        "vat_fmt": if vat_enabled {
            format_minor_money(vat_minor, currency)
        } else {
            String::from("Без НДС")
        },
        "sum_fmt": format_minor_money(line_sum, currency),
        "tracking_codes": tracking_codes,
    });
    (val, qty_scaled, line_sum, vat_minor)
}

fn build_typst_payload(root: &Value) -> String {
    let doc_number = val_str(root, &["doc_number", "name"]).unwrap_or("б/н");
    let moment = val_str(root, &["moment"]).unwrap_or("-");
    let currency = val_str(root, &["currency_code", "currency"]).unwrap_or("RUB");
    let warehouse_name = val_str(root, &["warehouse_name"])
        .or_else(|| root.get("warehouse").and_then(|w| val_str(w, &["name"])))
        .unwrap_or("Основной склад");

    let org = extract_party_info(root, "organization", "organization");
    let cp = extract_party_info(root, "counterparty", "counterparty");

    let vat_enabled = root
        .get("vat_enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false);

    let mut positions_out: Vec<Value> = Vec::new();
    let mut total_qty_scaled: i128 = 0;
    let mut total_vat_minor: i64 = 0;
    let mut computed_total_minor: i64 = 0;

    if let Some(positions) = root.get("positions").and_then(Value::as_array) {
        for (idx, pos) in positions.iter().enumerate() {
            let (val, qty_scaled, line_sum, vat_minor) =
                build_typst_position(idx, pos, root, currency, vat_enabled);
            total_qty_scaled = total_qty_scaled.saturating_add(qty_scaled);
            computed_total_minor = computed_total_minor.saturating_add(line_sum);
            total_vat_minor = total_vat_minor.saturating_add(vat_minor);
            positions_out.push(val);
        }
    }

    let sum_minor = val_i64(root, &["sum_minor", "sum"]).unwrap_or(computed_total_minor);
    let upd_status = if vat_enabled {
        "[1] Счёт-фактура и передаточный документ"
    } else {
        "[2] Передаточный документ"
    };
    let total_words = amount_in_words(sum_minor, currency);
    json!({
        "doc_number": doc_number,
        "moment": moment,
        "currency": currency,
        "warehouse_name": warehouse_name,
        "org": org,
        "cp": cp,
        "vat_enabled": vat_enabled,
        "upd_status": upd_status,
        "total_fmt": format_minor_money(sum_minor, currency),
        "total_words": total_words,
        "total_vat_fmt": if vat_enabled {
            format_minor_money(total_vat_minor, currency)
        } else {
            String::from("Без НДС")
        },
        "total_qty_fmt": format_qty_scaled(total_qty_scaled),
        "items_count": positions_out.len(),
        "positions": positions_out,
    })
    .to_string()
}

fn build_pdf_bytes(template_name: &str, data_json: &str) -> Result<Vec<u8>, String> {
    let main_file = match template_name {
        "upd" => "upd.typ",
        "torg12" => "torg12.typ",
        "invoice" => "invoice.typ",
        "act" => "act.typ",
        "picking_list" => "picking_list.typ",
        _ => {
            return Err(format!(
                "Unsupported template '{template_name}'; expected one of: {}",
                SUPPORTED_TEMPLATES.join(", ")
            ));
        }
    };

    let root: Value =
        serde_json::from_str(data_json).map_err(|err| format!("Invalid document JSON: {err}"))?;
    let payload = build_typst_payload(&root);

    let mut inputs = Dict::new();
    inputs.insert(Str::from("data"), TypstValue::Str(payload.into()));

    let result = ENGINE
        .compile_with_input(main_file, inputs)
        .output
        .map_err(|err| format!("Typst compile error: {err}"))?;

    typst_pdf::pdf(&result, &PdfOptions::default())
        .map_err(|err| format!("Typst PDF export error: {err:?}"))
}

/// Renders a primary document PDF (`upd`, `torg12`, `invoice`, `act`, `picking_list`)
/// with the GIL released.
///
/// # Errors
/// Raises `BormoSkladPrintingError` if `template_name` is unsupported or JSON is invalid.
#[pyfunction]
pub fn render_document_pdf<'py>(
    py: Python<'py>,
    template_name: &str,
    data_json: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let bytes = py
        .detach(|| build_pdf_bytes(template_name, data_json))
        .map_err(BormoSkladPrintingError::new_err)?;
    Ok(PyBytes::new(py, &bytes))
}

fn validate_label_params(
    barcode_type: &str,
    dpi: u32,
    width_mm: u32,
    height_mm: u32,
) -> PyResult<()> {
    if !matches!(
        barcode_type,
        "datamatrix" | "gs1_128" | "ean13" | "price_tag"
    ) {
        return Err(BormoSkladPrintingError::new_err(format!(
            "unsupported barcode_type: {barcode_type}"
        )));
    }
    if dpi == 0 || width_mm == 0 || height_mm == 0 {
        return Err(BormoSkladPrintingError::new_err(
            "dpi, width_mm, and height_mm must be > 0",
        ));
    }
    Ok(())
}

/// Generates a ZPL II thermal label (`datamatrix`, `gs1_128`, `ean13`, `price_tag`)
/// supporting 203 and 300 DPI.
///
/// # Errors
/// Raises `BormoSkladPrintingError` on unsupported `barcode_type` or non-positive dimensions.
#[pyfunction]
#[pyo3(signature = (title, barcode_data, price_text="", barcode_type="datamatrix", dpi=203, width_mm=58, height_mm=40))]
pub fn build_zpl_label(
    title: &str,
    barcode_data: &str,
    price_text: &str,
    barcode_type: &str,
    dpi: u32,
    width_mm: u32,
    height_mm: u32,
) -> PyResult<String> {
    validate_label_params(barcode_type, dpi, width_mm, height_mm)?;
    let safe_title = sanitize_zpl_text(title);
    let safe_code = sanitize_zpl_code(barcode_data);
    let safe_price = sanitize_zpl_text(price_text);
    let dots_per_mm: u32 = if dpi >= 300 { 12 } else { 8 };
    let pw = width_mm.saturating_mul(dots_per_mm);
    let ll = height_mm.saturating_mul(dots_per_mm);
    let margin = 4_u32.saturating_mul(dots_per_mm);
    let y_bc = 10_u32.saturating_mul(dots_per_mm);

    if barcode_type == "price_tag" {
        let y_price = 14_u32.saturating_mul(dots_per_mm);
        let price_block = if safe_price.is_empty() {
            String::new()
        } else {
            format!("\n^FO{margin},{y_price}^A0N,48,48^FD{safe_price}^FS")
        };
        return Ok(format!(
            "^XA\n^CI28\n^PW{pw}\n^LL{ll}\n^FO{margin},{margin}^A0N,32,32^FD{safe_title}^FS{price_block}\n^XZ\n"
        ));
    }

    let bc_cmd = match barcode_type {
        "gs1_128" => format!("^FO{margin},{y_bc}^BCN,60,Y,N,N^FD>;{safe_code}^FS"),
        "ean13" => format!("^FO{margin},{y_bc}^BEN,60,Y,N^FD{safe_code}^FS"),
        _ => format!("^FO{margin},{y_bc}^BXN,4,200,0,0,6,~^FH\\^FD~1{safe_code}^FS"),
    };
    let price_cmd = if safe_price.is_empty() {
        String::new()
    } else {
        let y_price = 28_u32.saturating_mul(dots_per_mm);
        format!("\n^FO{margin},{y_price}^A0N,36,36^FD{safe_price}^FS")
    };

    Ok(format!(
        "^XA\n^CI28\n^PW{pw}\n^LL{ll}\n^FO{margin},{margin}^A0N,28,28^FD{safe_title}^FS\n{bc_cmd}{price_cmd}\n^XZ\n"
    ))
}

/// Generates a TSPL thermal label (`datamatrix`, `gs1_128`, `ean13`, `price_tag`).
///
/// # Errors
/// Raises `BormoSkladPrintingError` on unsupported `barcode_type` or non-positive dimensions.
#[pyfunction]
#[pyo3(signature = (title, barcode_data, price_text="", barcode_type="datamatrix", dpi=203, width_mm=58, height_mm=40))]
pub fn build_tspl_label(
    title: &str,
    barcode_data: &str,
    price_text: &str,
    barcode_type: &str,
    dpi: u32,
    width_mm: u32,
    height_mm: u32,
) -> PyResult<String> {
    validate_label_params(barcode_type, dpi, width_mm, height_mm)?;
    let safe_title = sanitize_tspl_text(title);
    let safe_code = sanitize_tspl_code(barcode_data);
    let safe_price = sanitize_tspl_text(price_text);
    let dots_per_mm: u32 = if dpi >= 300 { 12 } else { 8 };
    let x = 4_u32.saturating_mul(dots_per_mm);
    let y_bc = 10_u32.saturating_mul(dots_per_mm);

    if barcode_type == "price_tag" {
        let y_price = 14_u32.saturating_mul(dots_per_mm);
        let price_line = if safe_price.is_empty() {
            String::new()
        } else {
            format!("\nTEXT {x},{y_price},\"4\",0,2,2,\"{safe_price}\"")
        };
        return Ok(format!(
            "SIZE {width_mm} mm,{height_mm} mm\nGAP 2 mm,0 mm\nDIRECTION 1\nCODEPAGE UTF-8\nCLS\nTEXT {x},{x},\"3\",0,1,1,\"{safe_title}\"{price_line}\nPRINT 1,1\n"
        ));
    }

    let bc_cmd = match barcode_type {
        "ean13" => format!("BARCODE {x},{y_bc},\"EAN13\",60,1,0,2,2,\"{safe_code}\""),
        "gs1_128" => format!("BARCODE {x},{y_bc},\"128\",60,1,0,2,2,\"{safe_code}\""),
        _ => format!("DMATRIX {x},{y_bc},120,120,\"~1{safe_code}\""),
    };
    let price_line = if safe_price.is_empty() {
        String::new()
    } else {
        let y_price = 28_u32.saturating_mul(dots_per_mm);
        format!("\nTEXT {x},{y_price},\"3\",0,1,1,\"{safe_price}\"")
    };

    Ok(format!(
        "SIZE {width_mm} mm,{height_mm} mm\nGAP 2 mm,0 mm\nDIRECTION 1\nCODEPAGE UTF-8\nCLS\nTEXT {x},{x},\"3\",0,1,1,\"{safe_title}\"\n{bc_cmd}{price_line}\nPRINT 1,1\n"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pdf_renders_cyrillic_positions_and_formatted_sum() {
        let json = r#"{
            "doc_number": "УПД-001",
            "moment": "2026-12-03T10:00:00Z",
            "organization_name": "ООО Ромашка",
            "counterparty_name": "ИП Иванов",
            "sum_minor": 1234500,
            "positions": [
                {"assortment_name": "Кофе", "quantity": "2", "price_minor": 500000, "computed_cost_minor": 1000000}
            ]
        }"#;
        let pdf = build_pdf_bytes("upd", json).expect("pdf builds");
        assert!(pdf.starts_with(b"%PDF-"));
        assert!(pdf.len() > 1500);
        for tpl in ["torg12", "invoice", "act", "picking_list"] {
            let p = build_pdf_bytes(tpl, json).expect("template pdf builds");
            assert!(p.starts_with(b"%PDF-"));
        }
    }

    #[test]
    fn price_tag_labels_omit_datamatrix_and_sanitize_newlines() {
        let zpl = build_zpl_label(
            "Кофе\nЭспрессо",
            "01046",
            "199.00 RUB",
            "price_tag",
            203,
            58,
            40,
        )
        .expect("zpl builds");
        assert!(!zpl.contains("^BXN"));
        assert!(zpl.contains("199.00 RUB"));
        assert!(!zpl.contains("Кофе\nЭспрессо"));

        let tspl = build_tspl_label("Кофе", "01046", "199.00 RUB", "price_tag", 203, 58, 40)
            .expect("tspl builds");
        assert!(tspl.contains("CODEPAGE UTF-8"));
        assert!(!tspl.contains("DMATRIX"));
    }

    #[test]
    fn t5_1_zpl_tspl_gs1_cyrillic_and_typst_vat_words() {
        let zpl = build_zpl_datamatrix_label("Кофе", "010460000000000121abc\x1d91key", 20, 20);
        assert!(zpl.contains("^CI28"));
        assert!(zpl.contains("^BXN,4,200,0,0,6,~^FH\\^FD~1"));
        assert!(zpl.contains("\\1D"));

        let tspl = build_tspl_label(
            "Кофе",
            "010460000000000121abc\x1d91key",
            "100 RUB",
            "datamatrix",
            203,
            58,
            40,
        )
        .expect("tspl gs1");
        assert!(tspl.contains("~d029"));

        let no_vat_json = r#"{
            "doc_number": "УПД-002",
            "moment": "2026-12-03T10:00:00Z",
            "vat_enabled": false,
            "sum_minor": 1234500,
            "positions": [
                {"assortment_name": "Товар", "quantity": "1", "price_minor": 1234500, "vat_rate": 20, "tracking_codes": ["010460001"]}
            ]
        }"#;
        let parsed: Value = serde_json::from_str(no_vat_json).expect("json");
        let built: Value = serde_json::from_str(&build_typst_payload(&parsed)).expect("payload");
        assert_eq!(built["upd_status"], "[2] Передаточный документ");
        assert_eq!(built["total_vat_fmt"], "Без НДС");
        assert_eq!(built["positions"][0]["vat_label"], "Без НДС");
        assert_eq!(built["positions"][0]["uom_code"], "796");
        assert_eq!(built["positions"][0]["tracking_codes"], "010460001");
        assert_eq!(
            amount_in_words_rub(1_234_500),
            "Сто двадцать три рубля 45 копеек"
        );
        let pdf = build_pdf_bytes("upd", no_vat_json).expect("pdf no vat");
        assert!(pdf.starts_with(b"%PDF-"));
    }

    #[test]
    fn f6_all_templates_currencies_and_zpl_ci28() {
        assert_eq!(
            amount_in_words(1_234_500, "RUB"),
            "Сто двадцать три рубля 45 копеек"
        );
        assert_eq!(
            amount_in_words(1_234_500, "USD"),
            "Сто двадцать три доллара США 45 центов"
        );
        assert_eq!(
            amount_in_words(1_234_500, "EUR"),
            "Сто двадцать три евро 45 центов"
        );
        assert_eq!(amount_in_words(1_000_000, "KZT"), "Сто (100.00 KZT)");

        for bc in ["datamatrix", "gs1_128", "ean13", "price_tag"] {
            let zpl = build_zpl_label("Тест", "0104600000000001", "100 RUB", bc, 203, 58, 40)
                .expect("zpl");
            assert!(
                zpl.starts_with("^XA\n^CI28\n"),
                "missing ^CI28 for {bc}: {zpl}"
            );
        }

        let payload_no_vat = r#"{
            "doc_number": "F6-0",
            "currency": "RUB",
            "vat_enabled": false,
            "sum_minor": 100000,
            "positions": [{"name": "Товар", "quantity": "1", "price_minor": 100000, "vat_rate": 22, "uom": "шт", "uom_code": "796", "discount_bps": 500, "tracking_codes": ["010460099"]}]
        }"#;
        let payload_vat22 = r#"{
            "doc_number": "F6-22",
            "currency": "USD",
            "vat_enabled": true,
            "sum_minor": 244000,
            "positions": [{"name": "Widget", "quantity": "2", "price_minor": 122000, "vat_rate": 22, "uom": "шт", "uom_code": "796", "discount_bps": 0, "tracking_codes": ["010460088"]}]
        }"#;
        for tpl in ["upd", "torg12", "invoice", "act", "picking_list"] {
            let p1 = build_pdf_bytes(tpl, payload_no_vat).expect("pdf no vat");
            let p2 = build_pdf_bytes(tpl, payload_vat22).expect("pdf vat22");
            assert!(p1.starts_with(b"%PDF-"), "{tpl} no-vat invalid");
            assert!(p2.starts_with(b"%PDF-"), "{tpl} vat22 invalid");
        }
    }
}
