---
name: bormosklad-rust-ffi
description: Runbook for adding or modifying batch functions in crates/bormosklad-core (PyO3 + Maturin), syncing .pyi stubs, and writing proptest invariants.
---
# Extending the Rust Core (`crates/bormosklad-core`)

## Checklist
1. **Confirm Rust Fit:** Only add logic to `bormosklad-core` when it is CPU-bound or security-critical (FIFO/AVCO/FEFO replay, overhead allocation, Remap filter parsing, Typst PDF, ZPL/TSPL labels). Keep CRUD/orchestration in Python.
2. **Batch-First & Zero-Float:**
   - Accept slices/Vecs of scaled integers (`i64`/`i128`) or strings.
   - Never use `f32`/`f64` (denied by workspace clippy lint).
   - Never use `unsafe` (forbidden by workspace rust lint).
3. **Release the GIL:** Wrap compute bodies in `py.allow_threads(|| ...)` inside every `#[pyfunction]`.
4. **Structured Errors:** Map Rust `thiserror` enums to `BormoSkladCostingError` or `RemapFilterSyntaxError` (never `unwrap()` on external input).
5. **Export & Stub Sync:**
   - Register new types/functions in `crates/bormosklad-core/src/lib.rs`.
   - Re-export them in `crates/bormosklad-core/python/bormosklad_core/__init__.py`.
   - Add exact type signatures in `crates/bormosklad-core/python/bormosklad_core/__init__.pyi`.
6. **Tests & Rebuild:**
   - Add `proptest` invariants in `crates/bormosklad-core/tests/`.
   - Add Python FFI tests in `backend/tests/unit/`.
   - Run:
     ```bash
     cargo clippy --workspace --all-targets -- -D warnings
     cargo test --workspace
     uv run maturin develop -m crates/bormosklad-core/Cargo.toml
     make typecheck
     make test-python
     ```
