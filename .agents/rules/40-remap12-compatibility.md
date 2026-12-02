---
trigger: model_decision
description: MoySklad JSON API 1.2 (Remap 1.2) compatibility facade rules.
---
# MoySklad Remap 1.2 Facade Rules (`backend/bormosklad/api/remap12/`)

1. **Hypermedia `meta` Graph:** Every entity returns `meta` (`href`, `metadataHref`, `type`, `mediaType: "application/json"`, optional `uuidHref`, `downloadHref`, `permitted`). Collections (`MetaArray`) include `size`, `limit`, `offset`, `nextHref`, `previousHref` built dynamically from `BORMOSKLAD_BASE_URL`.
2. **`PUT` Omitted vs `null`:** Omitted JSON field = keep existing value; explicit `null` = clear field. Always inspect Pydantic v2 `payload.model_fields_set`. For document `positions` arrays in `PUT`, omitted lines are deleted.
3. **Idempotency (`syncId`):** Repeated `POST` with the same `(tenant_id, entity_type, syncId)` MUST return the previously created entity without duplicating it.
4. **`expand` & DataLoader:** Enforce max depth `<= 3`. When `expand` is present, enforce `limit <= 100` (match MoySklad behavior). Batch-load expanded entities via DataLoader (`WHERE id = ANY($1)`) to eliminate N+1 queries; set `"permitted": false` when the actor lacks read rights.
5. **Cost Masking (`can_view_cost`):** When `can_view_cost = False`, strip `buyPrice`, `cost`, and margin fields via Pydantic v2 serialization context at ALL nesting levels (including `expand` and `fields=stock`).
6. **Filter Parsing:** Always parse `filter=...` via `bormosklad_core.parse_remap_filter` and validate field names against a strict per-entity allowlist before compiling SQL.
7. **Rate-Limit & Error Format:** Return MoySklad-compatible error arrays `{"errors": [{"error": ..., "parameter": ..., "code": ..., "error_message": ...}]}` and standard `X-RateLimit-*` / `X-Lognex-*` headers isolated per API token.
