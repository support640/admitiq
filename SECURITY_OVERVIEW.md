# Security Overview (Draft)

## Scope
This document summarizes the current security posture of the AdmitIQ web app and the most likely areas of concern for hospitals or enterprise buyers. It also outlines a practical implementation roadmap.

## Data Flow Summary
- Users upload referral PDFs for analysis.
- PDFs and derived analysis results are stored in the database.
- The app calls OpenAI for extraction/analysis and returns a structured report.
- Reports and PDFs can be viewed by authorized users in the org.
- Sentry collects application errors (no PII by default).

## Current Controls (Observed)
- TLS on the app, and Postgres SSL enabled.
- EBS encryption at rest for the EC2 volume.
- Nginx rate limits, security headers, and request size limits.
- Fail2ban for abusive request patterns.
- Session cookies: Secure + HttpOnly; SameSite is Lax for OAuth.
- Audit logging for report actions.

## Primary Enterprise Concerns
1) PHI handling and retention (storage of PDFs and analysis output).
2) Vendor risk (OpenAI + Sentry; BAAs and data handling terms).
3) Multi-tenant isolation (org scoping, access controls).
4) Reliability and scale for long-running analysis jobs.
5) Monitoring, alerting, and incident response maturity.
6) Backups, disaster recovery, and evidence of testing.

## Gaps to Address
- Formal data retention and deletion policy.
- Shared job store and queue system for resilience at scale.
- Centralized logging/alerting (beyond Sentry).
- Formal access reviews and least-privilege accounts.
- Documented security controls (policies, SOPs, RTO/RPO).

## Implementation Roadmap (Practical)

### Phase 1: Short-Term (1–2 weeks)
- Add automated daily DB backups (encrypted).
- Document data retention and deletion policy.
- Enforce least-privilege DB roles.
- Add WAF or Cloudflare in front of nginx.
- Define incident response and escalation contacts.

### Phase 2: Reliability & Scale (2–4 weeks)
- Introduce Redis/Celery (or RQ) for async job management.
- Move job state to shared store (already partially implemented).
- Add polling + retry backoff for OpenAI rate limits.
- Add per-org rate limits and quotas.

### Phase 3: Compliance Readiness (4–8 weeks)
- Vendor BAAs and DPA agreements (OpenAI, Sentry).
- Security policies: access control, logging, vulnerability management.
- Regular vulnerability scanning and patch cadence.
- Audit logging exports and admin reporting.

## Suggested Next Actions
1) Confirm your data retention policy and whether to store PDFs long-term.
2) Decide on queue stack (Redis + Celery or RQ).
3) Add backup/restore automation and test a restore.
4) Review vendor BAAs (OpenAI, Sentry) before PHI workflows at scale.
