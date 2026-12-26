## Summary

-

## Validation

- [ ] `make check` (ruff, rustfmt, clippy `-D warnings`, basedpyright `--strict`, import-linter, Squawk, cargo test, pytest `-m unit`)
- [ ] `make test-integration` (PostgreSQL 18 `FORCE RLS` & concurrency tests)
- [ ] `cd frontend && npm run lint && npm test && npm run build`
- [ ] All 10 architectural invariants in `AGENTS.md` preserved (zero-float, append-only ledger, `FORCE RLS`, `.pyi` sync)
- [ ] Relevant documentation updated (`README.md`, `README.ru.md`, `CHANGELOG.md`, `CHANGELOG.ru.md`)

## Risk & Migration Notes

-
