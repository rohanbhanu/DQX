"""Data access for the Control Center.

Two backends behind one tiny interface, so the same app code runs
  * LIVE      : on Databricks (Apps) against Delta tables through a SQL warehouse, and
  * LOCAL DEMO: on a laptop against a SQLite file produced by local_demo/build_local_demo.py.

SQL used by the app is deliberately portable (no QUALIFY, no FILTER, no arrays).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

CATALOG = os.getenv("DQX_CATALOG", "royalinsurance")
SCHEMA = os.getenv("DQX_SCHEMA", "edw")

# logical name -> physical table name (matches the notebooks in royalinsurance.edw)
TABLES = {
    "bronze": "bronze_claims", "silver": "silver_valid_claims", "quarantine": "quarantine_claims",
    "versions": "correction_versions", "decisions": "correction_review_decisions",
    "audit": "correction_audit", "runs": "revalidation_runs",
    "policies": "reference_policies", "providers": "reference_providers",
}
WAREHOUSE_ID = os.getenv("DATABRICKS_WAREHOUSE_ID", "")
JOB_ID = os.getenv("DQX_REVALIDATION_JOB_ID", "")
LOCAL_DB = Path(os.getenv("DQX_LOCAL_DB", Path(__file__).resolve().parents[1] / "local_demo" / "dqx_demo.db"))

MODE = "live" if WAREHOUSE_ID else "local"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def T(logical: str) -> str:
    """Qualified physical table name for a logical name (see TABLES)."""
    name = TABLES.get(logical, logical)
    return f"`{CATALOG}`.`{SCHEMA}`.`{name}`" if MODE == "live" else name


# "current version of every proposal, with its effective status".
# Status = the latest reviewer decision for THAT version (correction_review_decisions), else the version's own status.
# A decision on version 1 never applies to version 2: editing a value forces a new approval.
def current_proposals_sql() -> str:
    v, d = T("versions"), T("decisions")
    return f"""(
      SELECT c.proposal_id, c.correction_version, c.record_id, c.ingestion_batch_id, c.issue_code, c.field_name,
             c.current_value, c.proposed_value, c.proposal_reason, c.review_requirement,
             COALESCE(l.decision, c.approval_status) AS approval_status,
             c.proposed_by, c.proposed_at, l.reviewer AS reviewer, l.decision_timestamp AS reviewed_at,
             l.review_comment AS review_comment, c.created_at, c.revalidation_status, c.revalidated_at,
             c.revalidation_run_id, c.revalidation_result, c.promoted_at
      FROM (SELECT p.* FROM {v} p JOIN (SELECT proposal_id, MAX(correction_version) AS mv FROM {v} GROUP BY proposal_id) m
            ON p.proposal_id = m.proposal_id AND p.correction_version = m.mv) c
      LEFT JOIN (SELECT x.* FROM {d} x JOIN (SELECT proposal_id, correction_version, MAX(decision_timestamp) AS mt FROM {d}
                 WHERE correction_version IS NOT NULL GROUP BY proposal_id, correction_version) y
                 ON x.proposal_id = y.proposal_id AND x.correction_version = y.correction_version AND x.decision_timestamp = y.mt) l
        ON l.proposal_id = c.proposal_id AND l.correction_version = c.correction_version)"""


_lock = threading.Lock()
_conn = None


def _connect():
    global _conn
    if _conn is not None:
        return _conn
    if MODE == "live":
        from databricks import sql
        from databricks.sdk.core import Config
        cfg = Config()   # picks up the app's service principal / OAuth from the Databricks Apps runtime
        _conn = sql.connect(server_hostname=cfg.host, http_path=f"/sql/1.0/warehouses/{WAREHOUSE_ID}",
                            credentials_provider=lambda: cfg.authenticate)
    else:
        if not LOCAL_DB.exists():
            raise FileNotFoundError(f"{LOCAL_DB} not found. Run: python local_demo/build_local_demo.py")
        _conn = sqlite3.connect(str(LOCAL_DB), check_same_thread=False)
    return _conn


def _norm(params):
    if MODE == "local" and params:
        return {k: (v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else v) for k, v in params.items()}
    return params or {}


def query(sql: str, params: dict | None = None) -> pd.DataFrame:
    with _lock:
        conn = _connect()
        if MODE == "live":
            with conn.cursor() as cur:
                cur.execute(sql, _norm(params))
                rows = cur.fetchall()
                cols = [d[0] for d in cur.description]
            df = pd.DataFrame([list(r) for r in rows], columns=cols)
        else:
            df = pd.read_sql_query(sql, conn, params=_norm(params))
    return df


def execute(sql: str, params: dict | None = None) -> None:
    with _lock:
        conn = _connect()
        if MODE == "live":
            with conn.cursor() as cur:
                cur.execute(sql, _norm(params))
        else:
            conn.execute(sql, _norm(params))
            conn.commit()


def execute_many(statements: list[tuple[str, dict | None]]) -> None:
    for s, p in statements:
        execute(s, p)


def to_dt(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce")
