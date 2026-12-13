"""Write-side of the human-in-the-loop workflow. Mirrors the functions in notebook 06.

Rules enforced (same as the notebook): versioned edits, non-empty value to submit/approve,
maker != checker, comment required to reject/request changes, an audit row for every action.
None of these functions can promote a record: only the DQX revalidation job writes to silver_claims.
"""
from __future__ import annotations

import uuid

import pandas as pd

import db
from db import T, now

EDITABLE_FIELDS = ["claim_id", "policy_id", "provider_id", "customer_id", "claim_date", "claim_amount_inr",
                   "claim_type", "claim_status", "currency", "customer_email", "customer_phone"]


class WorkflowError(Exception):
    pass


def _audit(event_type, rec, actor, *, version=None, before=None, after=None, decision=None, comment=None, details=None):
    db.execute(
        f"INSERT INTO {T('audit')} (event_id, event_ts, event_type, record_id, proposal_id, correction_version, "
        f"field_name, before_value, after_value, decision, actor, comment, details, run_id) VALUES "
        f"(:id, :ts, :et, :rid, :pid, :ver, :fld, :bf, :af, :dec, :actor, :cmt, :det, NULL)",
        dict(id=uuid.uuid4().hex, ts=now(), et=event_type, rid=rec["record_id"], pid=rec["proposal_id"],
             ver=int(version if version is not None else rec["correction_version"]), fld=rec["field_name"],
             bf=before if before is not None else rec["current_value"],
             af=after if after is not None else rec["proposed_value"], dec=decision, actor=actor, cmt=comment, det=details))


def get_current(proposal_id: str) -> dict:
    df = db.query(f"SELECT * FROM {db.current_proposals_sql()} c WHERE c.proposal_id = :p", dict(p=proposal_id))
    if df.empty:
        raise WorkflowError(f"unknown proposal {proposal_id}")
    return df.iloc[0].to_dict()


def submit_correction(proposal_id: str, value: str, user: str, comment: str | None = None) -> int:
    """Maker step. Creates correction_version + 1 with status SUBMITTED."""
    value = (value or "").strip()
    if not value:
        raise WorkflowError("A proposed value is required.")
    cur = get_current(proposal_id)
    if cur["revalidation_status"] == "PASSED":
        raise WorkflowError("This correction was already promoted.")
    if cur["approval_status"] == "SUBMITTED" and cur["proposed_value"] == value and cur["proposed_by"] == user:
        raise WorkflowError("Nothing changed since the last submitted version.")
    v = int(cur["correction_version"]) + 1
    db.execute(
        f"INSERT INTO {T('versions')} (proposal_id, correction_version, record_id, ingestion_batch_id, issue_code, "
        f"field_name, current_value, proposed_value, proposal_reason, review_requirement, approval_status, proposed_by, proposed_at, "
        f"reviewer, reviewed_at, review_comment, created_at, revalidation_status, revalidated_at, revalidation_run_id, "
        f"revalidation_result, promoted_at) VALUES (:pid, :v, :rid, :bat, :ic, :fld, :cv, :pv, :why, :rr, 'SUBMITTED', :user, :ts, "
        f"NULL, NULL, NULL, :created, 'NOT_RUN', NULL, NULL, NULL, NULL)",
        dict(pid=proposal_id, v=v, rid=cur["record_id"], bat=cur["ingestion_batch_id"], ic=cur["issue_code"],
             fld=cur["field_name"], cv=cur["current_value"], pv=value, why=comment or cur["proposal_reason"],
             rr=cur["review_requirement"], user=user, ts=now(), created=pd.to_datetime(cur["created_at"]).to_pydatetime()))
    _audit("SUBMITTED", cur, user, version=v, before=cur["current_value"], after=value, comment=comment)
    return v


def add_correction(record_id: str, issue_code: str, field_name: str, current_value: str | None, value: str,
                   user: str, batch: str, comment: str | None = None) -> str:
    """Maker proposes a correction for a field that had no seed suggestion."""
    value = (value or "").strip()
    if not value:
        raise WorkflowError("A proposed value is required.")
    if field_name not in EDITABLE_FIELDS:
        raise WorkflowError(f"{field_name} is not an editable field.")
    pid = "PROP-M-" + uuid.uuid4().hex[:8].upper()
    ts = now()
    db.execute(
        f"INSERT INTO {T('versions')} (proposal_id, correction_version, record_id, ingestion_batch_id, issue_code, "
        f"field_name, current_value, proposed_value, proposal_reason, review_requirement, approval_status, proposed_by, proposed_at, "
        f"reviewer, reviewed_at, review_comment, created_at, revalidation_status, revalidated_at, revalidation_run_id, "
        f"revalidation_result, promoted_at) VALUES (:pid, 1, :rid, :bat, :ic, :fld, :cv, :pv, :why, 'MANUAL_REVIEW_REQUIRED', 'SUBMITTED', "
        f":user, :ts, NULL, NULL, NULL, :ts, 'NOT_RUN', NULL, NULL, NULL, NULL)",
        dict(pid=pid, rid=record_id, bat=batch, ic=issue_code, fld=field_name, cv=current_value, pv=value,
             why=comment or "Manually proposed in the Correction Workbench", user=user, ts=ts))
    _audit("SUBMITTED", dict(record_id=record_id, proposal_id=pid, correction_version=1, field_name=field_name,
                             current_value=current_value, proposed_value=value), user, version=1,
           before=current_value, after=value, comment=comment)
    return pid


def decide(proposal_id: str, decision: str, reviewer: str, comment: str | None = None) -> None:
    """Checker step: APPROVED | REJECTED | CHANGES_REQUESTED. Never promotes anything."""
    if decision not in ("APPROVED", "REJECTED", "CHANGES_REQUESTED"):
        raise WorkflowError("bad decision")
    cur = get_current(proposal_id)
    if cur["approval_status"] != "SUBMITTED":
        raise WorkflowError(f"{proposal_id}: only SUBMITTED proposals can be decided (status is {cur['approval_status']}).")
    if decision == "APPROVED":
        if not str(cur["proposed_value"] or "").strip():
            raise WorkflowError(f"{proposal_id}: cannot approve without a proposed value.")
        if cur["proposed_by"] == reviewer:
            raise WorkflowError(f"{proposal_id}: maker-checker. You proposed this correction, so someone else must approve it.")
    elif not (comment or "").strip():
        raise WorkflowError("A comment is required to reject or request changes.")
    db.execute(
        f"INSERT INTO {T('decisions')} (decision_id, proposal_id, correction_version, decision, reviewer, review_comment, decision_timestamp) "
        f"VALUES (:id, :p, :v, :d, :r, :c, :ts)",
        dict(id=uuid.uuid4().hex, p=proposal_id, v=int(cur["correction_version"]), d=decision, r=reviewer, c=comment, ts=now()))
    _audit(decision, cur, reviewer, decision=decision, comment=comment)


def trigger_revalidation(user: str) -> dict:
    """Start DQX revalidation. LIVE: runs the Databricks Job that executes notebook 07. LOCAL: runs the local equivalent."""
    if db.MODE == "live":
        if not db.JOB_ID:
            raise WorkflowError("DQX_REVALIDATION_JOB_ID is not configured. Run notebook 07 manually, or create the job (see README).")
        from databricks.sdk import WorkspaceClient
        run = WorkspaceClient().jobs.run_now(job_id=int(db.JOB_ID), notebook_params={"triggered_by": user})
        return {"mode": "live", "job_run_id": run.run_id}
    import sys
    sys.path.insert(0, str(db.LOCAL_DB.parent))
    import local_revalidate
    return {"mode": "local", **local_revalidate.run(str(db.LOCAL_DB), user)}
