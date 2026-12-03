use std::fmt::Write as _;

use pyo3::prelude::*;
use serde_json::Value;

use crate::BormoSkladCostingError;

const SUPPORTED_TEMPLATES: &[&str] = &["upd", "torg12", "invoice", "act", "picking_list"];

const TEMPLATE_TITLES: &[(&str, &str)] = &[
    ("upd", "UPD - Universal Transfer Document"),
    ("torg12", "TORG-12 - Consignment Note"),
    ("invoice", "Invoice for Payment"),
    ("act", "Act of Acceptance"),
    ("picking_list", "Warehouse Picking List"),
];

/// Generates a minimal ZPL II thermal label containing a GS1 `DataMatrix` (`^BXN`)
/// with explicit FNC1 escape prefix (`_1`) per `BormoSklad` Section 4.7.
#[pyfunction]
#[pyo3(signature = (title, gs1_code, x=30, y=30))]
#[must_use]
pub fn build_zpl_datamatrix_label(title: &str, gs1_code: &str, x: u32, y: u32) -> String {
    let safe_title = sanitize_zpl_text(title);
    let safe_code = sanitize_zpl_code(gs1_code);
    format!(
        "^XA\n^CI28\n^FO{x},{y}^A0N,28,28^FD{safe_title}^FS\n^FO{x},{}^BXN,4,200,0,0,1,_^FH_^FD_1{safe_code}^FS\n^XZ\n",
        y.saturating_add(40),
    )
}

fn sanitize_zpl_text(s: &str) -> String {
    s.replace(['^', '~', '\r', '\n'], " ")
}

fn sanitize_zpl_code(s: &str) -> String {
    s.replace(['^', '~', '\r', '\n'], "")
}

fn format_minor_money(minor: i64) -> String {
    let sign = if minor < 0 { "-" } else { "" };
    let abs = minor.unsigned_abs();
    let whole = abs / 10_000;
    let kopeks = (abs % 10_000) / 100;
    format!("{sign}{whole}.{kopeks:02} RUB")
}

fn char_to_cp1251(ch: char) -> u8 {
    match ch {
        '\u{0020}'..='\u{007E}' => ch as u8,
        'А'..='Я' => u8::try_from(ch as u32 - 'А' as u32 + 0xC0).unwrap_or(b'?'),
        'а'..='я' => u8::try_from(ch as u32 - 'а' as u32 + 0xE0).unwrap_or(b'?'),
        'Ё' => 0xA8,
        'ё' => 0xB8,
        '№' => 0xB9,
        _ => b'?',
    }
}

fn escape_pdf_cp1251(s: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len());
    for ch in s.chars() {
        let b = char_to_cp1251(ch);
        match b {
            b'(' => out.extend_from_slice(b"\\("),
            b')' => out.extend_from_slice(b"\\)"),
            b'\\' => out.extend_from_slice(b"\\\\"),
            _ => out.push(b),
        }
    }
    out
}

fn build_cp1251_differences() -> String {
    // Map CP1251 Cyrillic slots (0xA8, 0xB8, 0xB9, 0xC0..=0xFF) to Adobe Glyph List names.
    let mut diff = String::from("168 /afii10023 184 /afii10071 185 /afii61352 192");
    // 0xC0..=0xDF -> А..Я (afii10017..afii10049, skipping afii10023 which is Ё)
    for idx in 0_u32..32 {
        let afii = if idx < 6 { 10017 + idx } else { 10018 + idx };
        let _ = write!(diff, " /afii{afii}");
    }
    // 0xE0..=0xFF -> а..я (afii10065..afii10097, skipping afii10071 which is ё)
    for idx in 0_u32..32 {
        let afii = if idx < 6 { 10065 + idx } else { 10066 + idx };
        let _ = write!(diff, " /afii{afii}");
    }
    diff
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

fn build_pdf_lines(template_name: &str, root: &Value) -> Vec<String> {
    let title = TEMPLATE_TITLES
        .iter()
        .find(|(k, _)| *k == template_name)
        .map_or("Document", |(_, v)| *v);

    let doc_number = val_str(root, &["doc_number", "name"]).unwrap_or("N/A");
    let moment = val_str(root, &["moment"]).unwrap_or("N/A");
    let org_name = val_str(root, &["organization_name"])
        .or_else(|| root.get("organization").and_then(|o| val_str(o, &["name"])))
        .unwrap_or("-");
    let cp_name = val_str(root, &["counterparty_name"])
        .or_else(|| root.get("counterparty").and_then(|c| val_str(c, &["name"])))
        .unwrap_or("-");
    let sum_minor = val_i64(root, &["sum_minor", "sum"]).unwrap_or(0);

    let mut lines = vec![
        format!("BormoSklad Print Form: {title}"),
        format!("Template: {template_name} | Doc No: {doc_number}"),
        format!("Date/Time: {moment}"),
        format!("Organization: {org_name}"),
        format!("Counterparty: {cp_name}"),
        format!("Total: {}", format_minor_money(sum_minor)),
        String::from("------------------------------------------------------------"),
        String::from("No | Item | Qty | Price | Sum"),
    ];

    if let Some(positions) = root.get("positions").and_then(Value::as_array) {
        for (idx, pos) in positions.iter().take(28).enumerate() {
            let item =
                val_str(pos, &["assortment_name", "name", "assortment_id"]).unwrap_or("Item");
            let qty = pos.get("quantity").map_or_else(
                || String::from("0"),
                |q| {
                    q.as_str()
                        .map_or_else(|| q.to_string(), ToString::to_string)
                },
            );
            let price_minor = val_i64(pos, &["price_minor", "price"]).unwrap_or(0);
            let line_sum =
                val_i64(pos, &["computed_cost_minor", "sum_minor"]).unwrap_or(price_minor);
            lines.push(format!(
                "{} | {} | {} | {} | {}",
                idx + 1,
                item,
                qty,
                format_minor_money(price_minor),
                format_minor_money(line_sum),
            ));
        }
    }
    lines
}

fn build_pdf_bytes(template_name: &str, data_json: &str) -> Result<Vec<u8>, String> {
    if !SUPPORTED_TEMPLATES.contains(&template_name) {
        return Err(format!(
            "Unsupported template '{template_name}'; expected one of: {}",
            SUPPORTED_TEMPLATES.join(", ")
        ));
    }

    let root: Value =
        serde_json::from_str(data_json).map_err(|err| format!("Invalid document JSON: {err}"))?;
    let lines = build_pdf_lines(template_name, &root);

    let mut stream = Vec::<u8>::with_capacity(512);
    stream.extend_from_slice(b"BT\n/F1 10 Tf\n40 780 Td\n");
    for (idx, line) in lines.iter().enumerate() {
        if idx > 0 {
            stream.extend_from_slice(b"0 -16 Td\n");
        }
        stream.push(b'(');
        stream.extend_from_slice(&escape_pdf_cp1251(line));
        stream.extend_from_slice(b") Tj\n");
    }
    stream.extend_from_slice(b"ET\n");

    let mut pdf = Vec::<u8>::with_capacity(2048);
    pdf.extend_from_slice(b"%PDF-1.4\n");

    let mut offsets: Vec<usize> = Vec::with_capacity(6);

    offsets.push(pdf.len());
    pdf.extend_from_slice(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n");

    offsets.push(pdf.len());
    pdf.extend_from_slice(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n");

    offsets.push(pdf.len());
    pdf.extend_from_slice(
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
    );

    offsets.push(pdf.len());
    pdf.extend_from_slice(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding 6 0 R >>\nendobj\n",
    );

    offsets.push(pdf.len());
    let obj5_header = format!("5 0 obj\n<< /Length {} >>\nstream\n", stream.len());
    pdf.extend_from_slice(obj5_header.as_bytes());
    pdf.extend_from_slice(&stream);
    pdf.extend_from_slice(b"endstream\nendobj\n");

    offsets.push(pdf.len());
    let diff = build_cp1251_differences();
    let obj6 = format!(
        "6 0 obj\n<< /Type /Encoding /BaseEncoding /WinAnsiEncoding /Differences [ {diff} ] >>\nendobj\n"
    );
    pdf.extend_from_slice(obj6.as_bytes());

    let xref_offset = pdf.len();
    pdf.extend_from_slice(b"xref\n0 7\n0000000000 65535 f \n");
    for off in offsets {
        pdf.extend_from_slice(format!("{off:010} 00000 n \n").as_bytes());
    }
    pdf.extend_from_slice(
        format!("trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n").as_bytes(),
    );

    Ok(pdf)
}

/// Renders a primary document PDF (`upd`, `torg12`, `invoice`, `act`, `picking_list`)
/// with the GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` if `template_name` is unsupported or JSON is invalid.
#[pyfunction]
pub fn render_document_pdf(
    py: Python<'_>,
    template_name: &str,
    data_json: &str,
) -> PyResult<Vec<u8>> {
    py.allow_threads(|| build_pdf_bytes(template_name, data_json))
        .map_err(BormoSkladCostingError::new_err)
}

/// Generates a ZPL II thermal label (`datamatrix`, `gs1_128`, `ean13`, `price_tag`)
/// supporting 203 and 300 DPI.
#[pyfunction]
#[pyo3(signature = (title, barcode_data, price_text="", barcode_type="datamatrix", dpi=203, width_mm=58, height_mm=40))]
#[must_use]
pub fn build_zpl_label(
    title: &str,
    barcode_data: &str,
    price_text: &str,
    barcode_type: &str,
    dpi: u32,
    width_mm: u32,
    height_mm: u32,
) -> String {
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
        return format!(
            "^XA\n^CI28\n^PW{pw}\n^LL{ll}\n^FO{margin},{margin}^A0N,32,32^FD{safe_title}^FS{price_block}\n^XZ\n"
        );
    }

    let bc_cmd = match barcode_type {
        "gs1_128" => format!("^FO{margin},{y_bc}^BCN,60,Y,N,N^FD>;{safe_code}^FS"),
        "ean13" => format!("^FO{margin},{y_bc}^BEN,60,Y,N^FD{safe_code}^FS"),
        _ => format!("^FO{margin},{y_bc}^BXN,4,200,0,0,1,_^FH_^FD_1{safe_code}^FS"),
    };
    let price_cmd = if safe_price.is_empty() {
        String::new()
    } else {
        let y_price = 28_u32.saturating_mul(dots_per_mm);
        format!("\n^FO{margin},{y_price}^A0N,36,36^FD{safe_price}^FS")
    };

    format!(
        "^XA\n^CI28\n^PW{pw}\n^LL{ll}\n^FO{margin},{margin}^A0N,28,28^FD{safe_title}^FS\n{bc_cmd}{price_cmd}\n^XZ\n"
    )
}

/// Generates a TSPL thermal label (`datamatrix`, `gs1_128`, `ean13`, `price_tag`).
#[pyfunction]
#[pyo3(signature = (title, barcode_data, price_text="", barcode_type="datamatrix", dpi=203, width_mm=58, height_mm=40))]
#[must_use]
pub fn build_tspl_label(
    title: &str,
    barcode_data: &str,
    price_text: &str,
    barcode_type: &str,
    dpi: u32,
    width_mm: u32,
    height_mm: u32,
) -> String {
    let safe_title = title.replace('"', "'").replace(['\r', '\n'], " ");
    let safe_code = barcode_data.replace(['"', '\r', '\n'], "");
    let safe_price = price_text.replace(['"', '\r', '\n'], " ");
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
        return format!(
            "SIZE {width_mm} mm,{height_mm} mm\nGAP 2 mm,0 mm\nDIRECTION 1\nCODEPAGE UTF-8\nCLS\nTEXT {x},{x},\"3\",0,1,1,\"{safe_title}\"{price_line}\nPRINT 1,1\n"
        );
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

    format!(
        "SIZE {width_mm} mm,{height_mm} mm\nGAP 2 mm,0 mm\nDIRECTION 1\nCODEPAGE UTF-8\nCLS\nTEXT {x},{x},\"3\",0,1,1,\"{safe_title}\"\n{bc_cmd}{price_line}\nPRINT 1,1\n"
    )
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
        assert!(pdf.starts_with(b"%PDF-1.4"));
        // Must not replace Cyrillic with '?'
        assert!(!pdf.windows(4).any(|w| w == b"????"));
        // Formatted sum 123.45 RUB must appear
        assert!(pdf.windows(10).any(|w| w == b"123.45 RUB"));
        // CP1251 'К' (0xCA) 'о' (0xEE) 'ф' (0xF4) 'е' (0xE5)
        assert!(pdf.windows(4).any(|w| w == [0xCA, 0xEE, 0xF4, 0xE5]));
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
        );
        assert!(!zpl.contains("^BXN"));
        assert!(zpl.contains("199.00 RUB"));
        assert!(!zpl.contains("Кофе\nЭспрессо"));

        let tspl = build_tspl_label("Кофе", "01046", "199.00 RUB", "price_tag", 203, 58, 40);
        assert!(tspl.contains("CODEPAGE UTF-8"));
        assert!(!tspl.contains("DMATRIX"));
    }
}
