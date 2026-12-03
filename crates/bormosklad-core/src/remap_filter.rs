use pyo3::prelude::*;

use crate::RemapFilterSyntaxError;

/// Parsed clause of a `MoySklad` Remap 1.2 `filter=...` query string.
#[pyclass(get_all)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FilterClause {
    pub field: String,
    pub operator: String,
    pub value: String,
}

const OPERATORS: [&str; 10] = ["!=", "<=", ">=", "~=", "=~", "!~", "=", "<", ">", "~"];

fn split_unescaped_semicolons(raw: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut current = String::new();
    let mut chars = raw.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '\\'
            && let Some(&next) = chars.peek()
            && next == ';'
        {
            current.push(';');
            chars.next();
            continue;
        }
        if ch == ';' {
            parts.push(std::mem::take(&mut current));
        } else {
            current.push(ch);
        }
    }
    parts.push(current);
    parts
}

fn normalize_field_name(raw_field: &str) -> Option<String> {
    if (raw_field.starts_with("https://") || raw_field.starts_with("http://"))
        && let Some((_, tail)) = raw_field.rsplit_once("/metadata/attributes/")
    {
        let uuid_part = tail.trim();
        if !uuid_part.is_empty() && uuid_part.chars().all(|c| c.is_ascii_hexdigit() || c == '-') {
            return Some(format!("attr.{uuid_part}"));
        }
        return None;
    }
    if raw_field.is_empty()
        || !raw_field
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-')
    {
        return None;
    }
    Some(raw_field.to_owned())
}

/// Safe, ReDoS-free linear parser for Remap 1.2 filter expressions (`field op value;...`).
///
/// # Errors
/// Returns an error string if a clause is malformed or contains an invalid field name.
pub fn parse_filter_clauses(raw: &str) -> Result<Vec<FilterClause>, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Ok(Vec::new());
    }

    let mut clauses = Vec::new();
    for segment in split_unescaped_semicolons(trimmed) {
        let part = segment.trim();
        if part.is_empty() {
            continue;
        }

        let mut matched: Option<(usize, &str)> = None;
        for op in OPERATORS {
            if let Some(pos) = part.find(op) {
                match matched {
                    None => matched = Some((pos, op)),
                    Some((best_pos, best_op)) => {
                        if pos < best_pos || (pos == best_pos && op.len() > best_op.len()) {
                            matched = Some((pos, op));
                        }
                    }
                }
            }
        }

        let Some((pos, op)) = matched else {
            return Err(format!("missing valid operator in filter clause: '{part}'"));
        };

        let raw_field = part[..pos].trim();
        let value = part[pos + op.len()..].trim();

        let Some(field) = normalize_field_name(raw_field) else {
            return Err(format!("invalid filter field name: '{raw_field}'"));
        };

        clauses.push(FilterClause {
            field,
            operator: op.to_owned(),
            value: value.to_owned(),
        });
    }

    Ok(clauses)
}

/// Parses a Remap 1.2 `filter=...` query string into structured clauses with GIL released.
///
/// # Errors
/// Raises `RemapFilterSyntaxError` if any clause is malformed or has an invalid field name.
#[pyfunction]
pub fn parse_remap_filter(py: Python<'_>, raw_filter: &str) -> PyResult<Vec<FilterClause>> {
    py.allow_threads(|| parse_filter_clauses(raw_filter))
        .map_err(RemapFilterSyntaxError::new_err)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_escaped_semicolon_and_attribute_url() {
        let clauses = parse_filter_clauses(
            r"name=foo\;bar;https://api.moysklad.ru/api/remap/1.2/entity/product/metadata/attributes/01900000-0000-7000-8000-000000000001=vip",
        )
        .expect("parses");
        assert_eq!(clauses.len(), 2);
        assert_eq!(clauses[0].field, "name");
        assert_eq!(clauses[0].value, "foo;bar");
        assert_eq!(
            clauses[1].field,
            "attr.01900000-0000-7000-8000-000000000001"
        );
        assert_eq!(clauses[1].value, "vip");
    }
}
