# Security Policy

## Supported Branch

Security fixes are maintained on the `main` branch.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security-sensitive findings.

Preferred reporting process:

1. Use **GitHub Private Vulnerability Reporting** on the repository (Security → Advisories → Report a vulnerability), if enabled.
2. If private vulnerability reporting is unavailable, contact the maintainer directly out of band.
3. Include a clear impact summary, affected module or endpoint, reproduction steps, and any suggested mitigation.

## What to Include

- Affected component (`backend/bormosklad/...`, `crates/bormosklad-core/...`, `migrations/...`, `frontend/...`, `apps/pos/...`)
- Preconditions and attack surface (e.g., tenant isolation / RLS bypass, `can_view_cost` leak, auth/JWT flaw, SQL/XML/ZPL injection)
- Minimal reproduction steps or failing test case
- Observed impact and suggested remediation (if available)

## Sensitive Data Handling

- Never include real PostgreSQL passwords, `BORMOSKLAD_SECRET_KEY`, `BORMOSKLAD_ADMIN_API_KEY`, `VENDOR_JWT_SECRET`, Chestny ZNAK / GIS MT tokens, Fiscal RSA private keys, or marketplace credentials in a report.
- Redact tenant UUIDs and counterparty details unless strictly necessary.

## Response Guidelines

- Reports are acknowledged promptly.
- Public disclosure will be coordinated only after a fix or mitigation is available.
