# AdmitIQ Enterprise Readiness Gaps

This checklist documents the current gaps against the enterprise-readiness roadmap so we can work through them one by one.

## 30-Day Gaps: Stability + Governance
- Migrations: still using runtime `ensure_column`/`ensure_table` and backfills at import; no versioned migrations (Alembic).
- Decision audit UI: workflow exists, but full audit history (notes, overrides, timestamps) is not surfaced/exportable.
- Observability: no request IDs or structured logs; Sentry tags missing org/user/report context.
- Admin UX polish: need clearer status badges and verified/override history surfaced in UI.

## 60-Day Gaps: Scale + Compliance
- Background jobs: analysis runs in-process threads; no queue, retries, or idempotency.
- Performance: no pagination on reports or audit logs; no caching for rollups.
- Security: CSP is report-only; CDN assets still used; security headers need tightening.
- Governance: no formal data retention policy, export tooling, or automated backup workflow exposed.

## 90-Day Gaps: Enterprise Integrations
- SSO/SAML and SCIM provisioning are not implemented.
- Org-level settings with facility overrides are partial; inheritance UI is missing.
- SLA dashboards and trend metrics are not implemented.
- Role templates/permission sets beyond admin/reviewer/viewer are not implemented.

## Migrations (New)
We now use Alembic for schema changes instead of runtime `ensure_column`.

### Local (SQLite)
```
alembic upgrade head
```

### Production (Postgres)
```
alembic upgrade head
```

### Backfills (manual)
```
python scripts/backfill_org_data.py
```

## E2E Testing (Playwright)
Install dev dependencies:
```
pip install -r requirements-dev.txt
python -m playwright install chromium
```

Seed demo data:
```
python scripts/seed_demo_data.py
```

Run E2E tests:
```
pytest -m e2e
```
