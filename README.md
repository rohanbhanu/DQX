# DQX Insurance Claims Data Quality POC: Synthetic Raw Data

All data is entirely synthetic and contains no real customer information. Designed for Databricks Free Edition.

## Files
- raw_claims.csv: 3,600 incoming claims in 6 ingestion batches, all business fields loaded as strings for raw Bronze ingestion.
- reference_policies.csv: 1,000 policy reference records, including expired policies.
- reference_providers.csv: 100 provider reference records, including suspended providers.
- expected_quality_issues.csv: **demo-only ground truth** used to compare actual DQX results; never join this to production validation logic.
- correction_proposals.csv: pending review suggestions, not approved or automatically trusted.

## Intended pipeline
Raw claims -> Bronze Delta -> DQX rules + reference checks -> Valid Delta / Quarantine Delta -> review proposals -> approved corrections -> revalidate with DQX -> merge into valid Delta -> audit history.

## Important design requirements
- Do not move a row from quarantine to valid just because someone clicked Approve. Approval must trigger DQX revalidation and only passing rows are promoted.
- Keep the raw source immutable. Track correction version, reviewer, timestamp, before/after values, and approval decision.
- Use record_id for ingestion identity, claim_id as business identifier. Duplicates are deliberate.
- Treat amount, dates, email, phone and foreign keys as raw strings until parsed and checked.
- Quarantine records may have multiple simultaneous issues; fixing one is not enough.
- Treat policy/provider status as business rules; reference CSVs intentionally include inactive entities.
- The correction proposals are examples, not verified fixes.
- The dataset spans July-December 2026; avoid using a rolling current-date rule without accounting for the demo's date.

## DQX
DQX supports apply_checks_and_split and metadata-based variants. DQX Studio is a separate no-code UI; a custom approval dashboard requires additional app/workflow/Delta state.
- https://databrickslabs.github.io/dqx/docs/guide/quality_checks_apply/
- https://databrickslabs.github.io/dqx/docs/installation/
- Git Library:https://github.com/rohanbhanu/DQX