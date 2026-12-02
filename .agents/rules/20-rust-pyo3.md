---
trigger: model_decision
description: Rust and PyO3/Maturin FFI conventions for crates/bormosklad-core.
---
# Rust & PyO3 Core Rules (`crates/bormosklad-core/`)

1. **Batch-First FFI:** Export batch functions only (e.g., `replay_fifo_batch`, `allocate_overhead_largest_remainder`, `parse_remap_filter`). Never design APIs meant to be called per line inside a Python `for` loop.
2. **Release the GIL:** Every compute-heavy `#[pyfunction]` MUST wrap its Rust computation in `py.allow_threads(|| ...)` so Granian/asyncio event loops never stall.
3. **Zero-Float & Zero-Unsafe:** Workspace lints enforce `unsafe_code = "forbid"` and `clippy::float_arithmetic = "deny"`. Use checked `i64`/`i128` arithmetic and return structured errors mapped to `BormoSkladCostingError` or `RemapFilterSyntaxError`.
4. **Type Stubs in Sync:** Every public class, field, function, or exception added to `src/` MUST be mirrored in `crates/bormosklad-core/python/bormosklad_core/__init__.py` and `__init__.pyi`.
5. **Property-Based Testing:** Every costing or allocation algorithm MUST have `proptest` invariants in `crates/bormosklad-core/tests/` verifying exact conservation of value and checkpoint-replay equivalence.
6. **Build & Verify:** Run `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace`, and `uv run maturin develop -m crates/bormosklad-core/Cargo.toml` after any Rust change.
