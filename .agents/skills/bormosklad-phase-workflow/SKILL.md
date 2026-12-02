---
name: bormosklad-phase-workflow
description: End-to-end workflow for picking a task from BormoSklad's roadmap (docs/roadmap/TASKS.md), implementing it with TDD/PBT, verifying all invariants via make check, and updating progress.
---
# BormoSklad Phase & Task Workflow

Use this skill when starting any feature, phase milestone, or task in BormoSklad.

## Procedure

1. **Select the Task:** Read `docs/roadmap/TASKS.md` and locate the target task ID (e.g., `P0-03`), its dependencies, and its Definition of Done (DoD).
2. **Consult the Spec & ADRs:** Read the corresponding section of `bormosklad_python_rust.md` and any relevant ADR in `docs/adr/`.
3. **Check Applicable Rules:** Review `.agents/rules/` for the touched layers (`10-python-backend.md`, `20-rust-pyo3.md`, `30-database-and-rls.md`, `40-remap12-compatibility.md`).
4. **Design Before Coding:**
   - Identify which bounded context (`backend/bormosklad/modules/<domain>`) owns the change.
   - Verify no cross-module internal imports are introduced.
   - If the change involves hot-path computation (FIFO/AVCO/FEFO, filter parsing, printing), route it to `crates/bormosklad-core` in batch form.
5. **Implement with Tests First (TDD + PBT):**
   - Write unit tests in `backend/tests/unit/`.
   - For math/accounting logic, add `proptest` in `crates/bormosklad-core/tests/` and/or `Hypothesis` tests in `backend/tests/`.
   - For DB/tenant logic, add PostgreSQL 18 integration tests in `backend/tests/integration/` verifying cross-tenant RLS isolation.
6. **Run the Full Gate:** Execute `make check` (runs `ruff`, `basedpyright --strict`, `import-linter`, `cargo clippy -D warnings`, `cargo test`, `pytest`). Do not mark a task done until all checks pass with 0 errors.
7. **Update Tracking:** Mark the task status in `docs/roadmap/TASKS.md` and add an ADR in `docs/adr/` if a new architectural decision was made.
