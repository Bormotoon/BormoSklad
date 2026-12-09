# BormoSklad SLA & Performance Benchmarks

> **Environment:** Linux, Python 3.13, Rust (`bormosklad_core` PyO3/Maturin), PostgreSQL 18 (`jit=off`).
> **Reproduced via:** `make bench` (`uv run python scripts/bench_sla.py`)

## Summary Table

| Benchmark | Observed Result | SLA Target | Status |
| :--- | :--- | :--- | :--- |
| Rust `replay_fifo_batch` (20,000 moves) | **19.74 ms** | `< 50 ms` (release) / `< 1000 ms` | PASS |
| PG18 `entity_attribute_index` `EXPLAIN (ANALYZE, BUFFERS)` | **0.806 ms** (no JIT, 1 shared buffer hit) | `< 5 ms` | PASS |
| 20 concurrent document postings (deterministic lock ordering) | **2277.68 ms** (0 deadlocks, `stock_balances == SUM(stock_ledger)`) | 0 deadlocks, 100% convergence | PASS |
| Embedded Typst PDF rendering (`render_document_pdf("upd", ...)`) | **244.24 ms** (36,309 bytes) | `< 500 ms` | PASS |

## Raw `make bench` Output

```text
[SLA] Rust replay_fifo_batch (20k moves): 19.74 ms
[SLA] PG18 entity_attribute_index EXPLAIN execution: 0.806 ms
[SLA] 20 concurrent document postings (no deadlock): 2277.68 ms
Result  (cost=0.01..1.03 rows=1 width=16) (actual time=0.708..0.711 rows=1.00 loops=1)
  One-Time Filter: ((NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid = '01a25c8a-bd8d-77a3-8155-5c91519fed04'::uuid)
  Buffers: shared hit=1
  ->  Seq Scan on entity_attribute_index  (cost=0.01..1.03 rows=1 width=16) (actual time=0.694..0.696 rows=1.00 loops=1)
        Filter: ((tenant_id = '01a25c8a-bd8d-77a3-8155-5c91519fed04'::uuid) AND (entity_type = 'product'::text) AND (attribute_id = '01a25c8a-bdd0-7109-b8e8-f3307d335353'::uuid) AND (val_text = 'emerald'::text))
        Rows Removed by Filter: 1
        Buffers: shared hit=1
Planning:
  Buffers: shared hit=151
Planning Time: 2.017 ms
Execution Time: 0.806 ms
```

> Note: On the 2-row benchmark fixture, the PostgreSQL 18 planner selects a 1-page `Seq Scan` (0.696 ms) rather than an index lookup, with `JIT` disabled (`jit=off`) and RLS `One-Time Filter` evaluated once per query.
