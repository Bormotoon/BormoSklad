use pyo3::prelude::*;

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
    let safe_title = title.replace(['^', '~'], " ");
    let safe_code = gs1_code.replace(['^', '~'], "");
    format!(
        "^XA\n^CI28\n^FO{x},{y}^A0N,28,28^FD{safe_title}^FS\n^FO{x},{}^BXN,4,200,0,0,1,_^FH_^FD_1{safe_code}^FS\n^XZ\n",
        y.saturating_add(40),
    )
}

fn escape_pdf_text(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '(' => out.push_str("\\("),
            ')' => out.push_str("\\)"),
            '\\' => out.push_str("\\\\"),
            c if c.is_ascii() && !c.is_ascii_control() => out.push(c),
            _ => out.push('?'),
        }
    }
    out
}

fn extract_json_str(json: &str, key: &str) -> Option<String> {
    let needle = format!("\"{key}\"");
    let pos = json.find(&needle)?;
    let rest = &json[pos + needle.len()..];
    let colon = rest.find(':')?;
    let after_colon = rest[colon + 1..].trim_start();
    if let Some(stripped) = after_colon.strip_prefix('"') {
        let end = stripped.find('"')?;
        return Some(stripped[..end].to_string());
    }
    let end = after_colon
        .find([',', '}', ']'])
        .unwrap_or(after_colon.len());
    Some(after_colon[..end].trim().to_string())
}

fn build_pdf_bytes(template_name: &str, data_json: &str) -> Result<Vec<u8>, String> {
    if !SUPPORTED_TEMPLATES.contains(&template_name) {
        return Err(format!(
            "Unsupported template '{template_name}'; expected one of: {}",
            SUPPORTED_TEMPLATES.join(", ")
        ));
    }

    let title = TEMPLATE_TITLES
        .iter()
        .find(|(k, _)| *k == template_name)
        .map_or("Document", |(_, v)| *v);

    let doc_number = extract_json_str(data_json, "doc_number")
        .or_else(|| extract_json_str(data_json, "name"))
        .unwrap_or_else(|| "N/A".to_string());
    let moment = extract_json_str(data_json, "moment").unwrap_or_else(|| "N/A".to_string());
    let sum_str = extract_json_str(data_json, "sum_minor")
        .or_else(|| extract_json_str(data_json, "sum"))
        .unwrap_or_else(|| "0".to_string());

    let lines = [
        format!("BormoSklad Print Form: {}", escape_pdf_text(title)),
        format!("Template: {}", escape_pdf_text(template_name)),
        format!("Document No: {}", escape_pdf_text(&doc_number)),
        format!("Date/Time: {}", escape_pdf_text(&moment)),
        format!("Total (minor): {}", escape_pdf_text(&sum_str)),
    ];

    let mut stream = String::from("BT\n/F1 12 Tf\n50 760 Td\n");
    for (idx, line) in lines.iter().enumerate() {
        if idx > 0 {
            stream.push_str("0 -20 Td\n");
        }
        stream.push('(');
        stream.push_str(line);
        stream.push_str(") Tj\n");
    }
    stream.push_str("ET\n");

    let mut pdf = Vec::<u8>::with_capacity(1024);
    pdf.extend_from_slice(b"%PDF-1.4\n");

    let mut offsets: Vec<usize> = Vec::with_capacity(5);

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
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    );

    offsets.push(pdf.len());
    let obj5_header = format!("5 0 obj\n<< /Length {} >>\nstream\n", stream.len());
    pdf.extend_from_slice(obj5_header.as_bytes());
    pdf.extend_from_slice(stream.as_bytes());
    pdf.extend_from_slice(b"endstream\nendobj\n");

    let xref_offset = pdf.len();
    pdf.extend_from_slice(b"xref\n0 6\n0000000000 65535 f \n");
    for off in offsets {
        pdf.extend_from_slice(format!("{off:010} 00000 n \n").as_bytes());
    }
    pdf.extend_from_slice(
        format!("trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n").as_bytes(),
    );

    Ok(pdf)
}

/// Renders a primary document PDF (`upd`, `torg12`, `invoice`, `act`, `picking_list`)
/// with the GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` if `template_name` is unsupported.
#[pyfunction]
pub fn render_document_pdf(
    py: Python<'_>,
    template_name: &str,
    data_json: &str,
) -> PyResult<Vec<u8>> {
    py.allow_threads(|| build_pdf_bytes(template_name, data_json))
        .map_err(BormoSkladCostingError::new_err)
}
