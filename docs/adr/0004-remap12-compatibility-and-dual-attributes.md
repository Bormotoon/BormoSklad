# ADR-0004: MoySklad Remap 1.2 Compatibility Facade and Dual-Representation Attributes

- **Status:** Accepted
- **Date:** 2026-12-03

## Context
Drop-in compatibility with existing MoySklad SDKs and integrations requires exact Remap 1.2 semantics (`meta`, `expand`, `filter`, `PUT` omitted-vs-null, `syncId`), while custom attribute filtering purely on `JSONB @>` GIN indexes hits PostgreSQL's `contsel = 0.001` selectivity trap on `OR` queries.

## Decision
1. Expose both a clean native REST/OpenAPI 3.1 API (`/api/v2/`) and a thin Pydantic v2 Remap 1.2 facade (`/api/remap/1.2/`).
2. Use `payload.model_fields_set` for `PUT` partial updates, a batched DataLoader for `expand` (depth ≤ 3, limit ≤ 100), Rust `parse_remap_filter` with strict field allowlists, and Pydantic serialization context for `can_view_cost` masking.
3. Store custom attributes in Dual-Representation: `attributes_json JSONB` on entity rows for zero-JOIN reads + `entity_attribute_index` with typed partial B-tree indexes for indexed filtering.

## Consequences
- Existing MoySklad SDKs work by swapping `basePath`.
- Multi-condition custom attribute queries stay under 5 ms via Index Scans even at 10M+ attribute rows.
