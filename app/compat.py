"""Maps the tables written by the royalinsurance.edw notebooks onto the shapes the app pages expect.

Your quarantine table stores `issue_codes` (pipe-separated), `failed_columns` and the full DQX `_errors` array.
The app derives severity / category / human text from the static catalogue below, so no extra table is needed.
Unknown codes fall back to MEDIUM / 'Other' and are still shown.
"""
from __future__ import annotations

import json

import pandas as pd

import db

# issue_code, category, severity, field, description, suggested_action
_RULES = [
    ("MISSING_CLAIM_ID", "Completeness", "CRITICAL", "claim_id", "claim_id is mandatory", "Obtain the claim_id from the source system"),
    ("MISSING_POLICY_ID", "Completeness", "CRITICAL", "policy_id", "policy_id is mandatory", "Look up the policy via customer_id / source system"),
    ("MISSING_PROVIDER_ID", "Completeness", "CRITICAL", "provider_id", "provider_id is mandatory", "Obtain the provider from the source system"),
    ("MISSING_CUSTOMER_ID", "Completeness", "CRITICAL", "customer_id", "customer_id is mandatory", "Obtain the customer from the source system"),
    ("MISSING_CLAIM_DATE", "Completeness", "HIGH", "claim_date", "claim_date is mandatory", "Obtain the date of loss"),
    ("MISSING_CLAIM_TYPE", "Completeness", "MEDIUM", "claim_type", "claim_type is mandatory", "Confirm the product line"),
    ("MISSING_CLAIM_STATUS", "Completeness", "MEDIUM", "claim_status", "claim_status is mandatory", "Map to the correct workflow status"),
    ("NULL_AMOUNT", "Completeness", "CRITICAL", "claim_amount_inr", "claim amount is mandatory", "Obtain the amount from the source claim form"),
    ("INVALID_AMOUNT", "Validity", "HIGH", "claim_amount_inr", "amount must be a number greater than zero", "Verify against source; negative values are usually reversals or sign errors"),
    ("INVALID_AMOUNT_FORMAT", "Format", "HIGH", "claim_amount_inr", "amount must be a plain decimal number", "Re-key the numeric amount from source"),
    ("NEGATIVE_AMOUNT", "Validity", "HIGH", "claim_amount_inr", "amount must be greater than zero", "Verify against source; negative values are usually reversals or sign errors"),
    ("INVALID_DATE_FORMAT", "Format", "HIGH", "claim_date", "claim_date must be a valid date", "Re-key the claim date from source"),
    ("FUTURE_CLAIM_DATE", "Validity", "HIGH", "claim_date", "claim_date must not be in the future", "Confirm the date of loss with the claimant"),
    ("CLAIM_OUTSIDE_POLICY_PERIOD", "Business rule", "HIGH", "claim_date", "claim must fall inside the policy period", "Confirm the date of loss; if correct the claim is not covered"),
    ("BEFORE_POLICY_START", "Business rule", "HIGH", "claim_date", "claim_date is before the policy start", "Confirm the date of loss; if correct the claim is not covered"),
    ("INVALID_STATUS", "Validity", "MEDIUM", "claim_status", "claim_status must be a known workflow status", "Map to the correct workflow status"),
    ("INVALID_CLAIM_TYPE", "Validity", "MEDIUM", "claim_type", "claim_type must be AUTO, HOME or HEALTH", "Confirm the product line with the policy admin team"),
    ("COVERAGE_TYPE_MISMATCH", "Business rule", "MEDIUM", "claim_type", "claim_type must match the policy coverage type", "Confirm the product line"),
    ("WRONG_CURRENCY", "Validity", "HIGH", "currency", "currency must be INR", "Convert or confirm the currency with the source"),
    ("INVALID_EMAIL", "Format", "LOW", "customer_email", "customer_email must be a valid address", "Collect a valid email from the customer record"),
    ("INVALID_PHONE", "Format", "LOW", "customer_phone", "customer_phone must be a 10 digit number", "Collect a valid phone number from the customer record"),
    ("UNKNOWN_POLICY", "Referential integrity", "CRITICAL", "policy_id", "policy_id must exist in reference_policies", "Find the correct policy_id in the policy admin system"),
    ("UNKNOWN_PROVIDER", "Referential integrity", "CRITICAL", "provider_id", "provider_id must exist in reference_providers", "Find the correct provider_id in the provider master"),
    ("EXPIRED_POLICY", "Business rule", "HIGH", "policy_id", "the policy must be ACTIVE", "Re-point to the correct active policy or escalate for coverage decision"),
    ("SUSPENDED_PROVIDER", "Business rule", "HIGH", "provider_id", "the provider must be ACTIVE", "Re-point to the correct provider or escalate to provider management"),
    ("EXCESSIVE_AMOUNT", "Business rule", "HIGH", "claim_amount_inr", "amount must not exceed the coverage limit", "Verify amount; cap only with adjuster sign-off"),
    ("CUSTOMER_POLICY_MISMATCH", "Consistency", "CRITICAL", "customer_id", "customer must be the policy holder", "Confirm the claimant identity; fix customer_id or policy_id"),
    ("DUPLICATE_CLAIM_ID", "Uniqueness", "HIGH", "claim_id", "claim_id must be unique", "Confirm it is a true duplicate and discard, or correct the claim_id"),
]
RULES = pd.DataFrame(_RULES, columns=["issue_code", "category", "severity", "field", "description", "suggested_action"])
_BY_CODE = RULES.set_index("issue_code").to_dict("index")
_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


def info(code: str) -> dict:
    return _BY_CODE.get(code, dict(category="Other", severity="MEDIUM", field="", description=code,
                                   suggested_action="Review the record against source"))


def with_rules(codes: pd.Series) -> pd.DataFrame:
    """issue_code Series -> frame with category / severity / description / suggested_action."""
    u = pd.DataFrame({"issue_code": pd.unique(codes)})
    for k in ("category", "severity", "field", "description", "suggested_action"):
        u[k] = u.issue_code.map(lambda c, k=k: info(c)[k])
    return u


def _severity(codes: str) -> str:
    s = [info(c)["severity"] for c in codes.split("|") if c]
    return min(s, key=_RANK.get) if s else "MEDIUM"


def _details(codes: str) -> str:
    return json.dumps([{"issue_code": c, "message": info(c)["description"], "columns": [info(c)["field"]] if info(c)["field"] else [],
                        "severity": info(c)["severity"]} for c in codes.split("|") if c])


def load_quarantine() -> pd.DataFrame:
    excl = " EXCEPT (_errors, _warnings)" if db.MODE == "live" else ""
    q = db.query(f"SELECT *{excl} FROM {db.T('quarantine')}")
    q["issue_codes"] = q["issue_codes"].fillna("")
    q["severity_max"] = q.issue_codes.map(_severity)
    q["issue_details"] = q.issue_codes.map(_details)
    q["quarantine_status"] = q["quarantine_status"].fillna("OPEN")
    q["revalidation_attempts"] = pd.to_numeric(q["revalidation_attempts"], errors="coerce").fillna(0).astype(int)
    q["issue_count"] = q.issue_codes.map(lambda s: len([c for c in s.split("|") if c]))
    return q.drop(columns=[c for c in ("_errors", "_warnings") if c in q.columns])


def load_silver() -> pd.DataFrame:
    s = db.query(f"SELECT * FROM {db.T('silver')}")
    s["promotion_path"] = s["_promotion_path"] if "_promotion_path" in s.columns else "INITIAL_PASS"
    return s
