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
    for segment in trimmed.split(';') {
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

        let field = part[..pos].trim();
        let value = part[pos + op.len()..].trim();

        if field.is_empty()
            || !field
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-')
        {
            return Err(format!("invalid filter field name: '{field}'"));
        }

        clauses.push(FilterClause {
            field: field.to_owned(),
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
