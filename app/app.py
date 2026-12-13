"""Databricks DQX Control Center: Streamlit app (Databricks Apps or local demo).

Pages: Executive Overview · Quarantine Management · Correction Workbench · Approval Center ·
       Revalidation Monitor · Quality Analytics
"""
from __future__ import annotations

import json

import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import streamlit as st

import compat
import db
import workflow as wf
from db import T

st.set_page_config(page_title="DQX Control Center", page_icon="🛡️", layout="wide", initial_sidebar_state="expanded")

# ───────────────────────────── theme ─────────────────────────────────────────────────────────────
INK, MUTED, LINE = "#0F172A", "#64748B", "#E2E8F0"
GOOD, BAD, WARN, ACCENT = "#0F766E", "#B91C1C", "#D97706", "#4338CA"
SEV_COLORS = {"CRITICAL": "#B91C1C", "HIGH": "#EA580C", "MEDIUM": "#CA8A04", "LOW": "#6B8EAD"}
SEV_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
STAGE_ORDER = ["Needs correction", "Suggestion available", "Changes requested", "Pending approval",
               "Awaiting revalidation", "Revalidation failed", "Recovered"]
STAGE_COLORS = {"Needs correction": "#94A3B8", "Suggestion available": "#6B8EAD", "Changes requested": "#CA8A04",
                "Pending approval": "#4338CA", "Awaiting revalidation": "#0891B2", "Revalidation failed": "#B91C1C",
                "Recovered": "#0F766E"}

st.markdown(f"""
<style>
  .block-container {{ padding-top: 1.6rem; max-width: 1400px; }}
  h1, h2, h3 {{ letter-spacing: -0.01em; }}
  .kpi {{ background: var(--secondary-background-color); border: 1px solid {LINE}; border-radius: 12px; padding: 14px 16px; height: 100%; }}
  .kpi .label {{ font-size: 12px; text-transform: uppercase; letter-spacing: .06em; color: {MUTED}; }}
  .kpi .value {{ font-size: 30px; font-weight: 700; line-height: 1.15; margin-top: 2px; }}
  .kpi .sub {{ font-size: 12px; color: {MUTED}; margin-top: 2px; }}
  .pill {{ display:inline-block; padding: 1px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; color: #fff; }}
  .note {{ border-left: 4px solid {ACCENT}; background: var(--secondary-background-color); padding: 10px 14px; border-radius: 6px; font-size: 14px; }}
  .note.warn {{ border-left-color: {WARN}; }}
  .note.bad  {{ border-left-color: {BAD}; }}
  .note.good {{ border-left-color: {GOOD}; }}
</style>""", unsafe_allow_html=True)


def kpi(col, label, value, sub="", color=None):
    style = f"color:{color};" if color else ""
    col.markdown(f'<div class="kpi"><div class="label">{label}</div><div class="value" style="{style}">{value}</div>'
                 f'<div class="sub">{sub}</div></div>', unsafe_allow_html=True)


def note(text, kind=""):
    st.markdown(f'<div class="note {kind}">{text}</div>', unsafe_allow_html=True)


def sev_pill(s):
    return f'<span class="pill" style="background:{SEV_COLORS.get(s, MUTED)}">{s}</span>'


def style_fig(fig, height=340, legend=True):
    fig.update_layout(height=height, margin=dict(l=8, r=8, t=36, b=8), template="plotly_white",
                      font=dict(size=13), showlegend=legend, legend=dict(orientation="h", y=-0.2, title=None),
                      title=dict(font=dict(size=15)), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(gridcolor=LINE, zeroline=False); fig.update_yaxes(gridcolor=LINE, zeroline=False)
    return fig


# ───────────────────────────── data loaders ──────────────────────────────────────────────────────
@st.cache_data(ttl=10, show_spinner=False)
def load(name: str) -> pd.DataFrame:
    return db.query(f"SELECT * FROM {T(name)}")


@st.cache_data(ttl=10, show_spinner=False)
def load_current_proposals() -> pd.DataFrame:
    return db.query(f"SELECT * FROM {db.current_proposals_sql()} c")


@st.cache_data(ttl=10, show_spinner=False)
def load_all_versions(record_id: str) -> pd.DataFrame:
    return db.query(f"SELECT * FROM {T('versions')} WHERE record_id = :r ORDER BY proposal_id, correction_version", dict(r=record_id))


@st.cache_data(ttl=10, show_spinner=False)
def load_audit(record_id: str | None = None, limit: int = 2000) -> pd.DataFrame:
    where, p = ("WHERE record_id = :r", dict(r=record_id)) if record_id else ("", None)
    df = db.query(f"SELECT * FROM {T('audit')} {where}", p)
    df["event_ts"] = db.to_dt(df["event_ts"])
    return df.sort_values("event_ts", ascending=False).head(limit)


def refresh():
    st.cache_data.clear()


def stages(quar: pd.DataFrame, props: pd.DataFrame) -> pd.Series:
    """Derived workflow stage per quarantine record."""
    out = pd.Series("Needs correction", index=quar.record_id)
    out[quar.set_index("record_id").quarantine_status.eq("RESOLVED")] = "Recovered"
    open_ids = set(quar[quar.quarantine_status == "OPEN"].record_id)
    p = props[props.record_id.isin(open_ids)]
    def mark(mask, label):
        ids = set(p[mask].record_id)
        out[out.index.isin(ids)] = label
    # lowest → highest priority (later assignments win)
    mark(p.approval_status.eq("PENDING") & p.proposed_value.notna(), "Suggestion available")
    mark(p.approval_status.eq("CHANGES_REQUESTED"), "Changes requested")
    mark(p.revalidation_status.eq("FAILED"), "Revalidation failed")
    mark(p.approval_status.eq("SUBMITTED"), "Pending approval")
    mark(p.approval_status.eq("APPROVED") & p.revalidation_status.eq("NOT_RUN"), "Awaiting revalidation")
    return out


def explode_codes(quar: pd.DataFrame) -> pd.DataFrame:
    e = quar[["record_id", "ingestion_batch_id", "issue_codes", "severity_max", "quarantine_status"]].copy()
    e["issue_code"] = e.issue_codes.str.split("|")
    return e.explode("issue_code")


# ───────────────────────────── identity & navigation ─────────────────────────────────────────────
PAGES = ["Executive Overview", "Quarantine Management", "Correction Workbench", "Approval Center",
         "Revalidation Monitor", "Quality Analytics"]
st.session_state.setdefault("page", PAGES[0])
st.session_state.setdefault("selected_record", None)


def goto(page, record_id=None):
    st.session_state["page"] = page
    if record_id:
        st.session_state["selected_record"] = record_id


def current_user() -> str:
    if db.MODE == "live":
        try:
            h = st.context.headers
            u = h.get("X-Forwarded-Email") or h.get("X-Forwarded-Preferred-Username")
            if u:
                return u
        except Exception:
            pass
    return st.session_state.get("act_as", "demo.maker")


with st.sidebar:
    st.markdown("### 🛡️ DQX Control Center")
    st.caption("Detect → Quarantine → Review → Correct → Approve → **Revalidate** → Promote → Audit")
    st.radio("Navigate", PAGES, key="page", label_visibility="collapsed")
    st.divider()
    if db.MODE == "live":
        st.caption(f"Signed in as **{current_user()}**")
        st.markdown(f'<span class="pill" style="background:{GOOD}">LIVE · Databricks</span>', unsafe_allow_html=True)
    else:
        st.selectbox("Act as (demo)", ["demo.maker", "demo.checker", "demo.reviewer2"], key="act_as",
                     help="Maker-checker is enforced: the person who proposes a correction cannot approve it.")
        st.markdown(f'<span class="pill" style="background:{WARN}">LOCAL DEMO · SQLite</span>', unsafe_allow_html=True)
    if st.button("↻ Refresh data", width="stretch"):
        refresh(); st.rerun()
USER = current_user()

# preload shared data
@st.cache_data(ttl=10, show_spinner=False)
def _quar():
    return compat.load_quarantine()


@st.cache_data(ttl=10, show_spinner=False)
def _silver():
    return compat.load_silver()


quar = _quar().copy()
silver = _silver().copy()
props = load_current_proposals()
rules = compat.RULES
quar["stage"] = quar.record_id.map(stages(quar, props))
open_q = quar[quar.quarantine_status == "OPEN"]


# ═══════════════════════════════ PAGE 1 · OVERVIEW ═══════════════════════════════════════════════
def page_overview():
    st.title("Executive Overview")
    n_trusted, n_open = len(silver), len(open_q)
    n_recovered = int((quar.quarantine_status == "RESOLVED").sum())
    total = n_trusted + n_open
    score = 100.0 * n_trusted / total if total else 0
    crit = int((open_q.severity_max == "CRITICAL").sum())
    pend = int((open_q.stage == "Pending approval").sum())
    await_re = int((open_q.stage == "Awaiting revalidation").sum())
    ap = props[props.approval_status.eq("APPROVED") & props.revalidation_status.isin(["PASSED", "FAILED"])]
    succ = 100.0 * (ap.revalidation_status == "PASSED").sum() / len(ap) if len(ap) else None
    passed = props[props.revalidation_status == "PASSED"].copy()
    hrs = None
    if len(passed):
        d = (db.to_dt(passed.promoted_at) - db.to_dt(passed.created_at)).dt.total_seconds() / 3600
        hrs = d.mean()

    c = st.columns(4)
    kpi(c[0], "Data quality score", f"{score:.1f}%", f"{n_trusted:,} of {total:,} records trusted", GOOD if score >= 90 else WARN)
    kpi(c[1], "In quarantine", f"{n_open:,}", f"{100 - score:.1f}% of records", BAD)
    kpi(c[2], "Critical issues open", f"{crit:,}", "records with ≥1 CRITICAL failure", BAD if crit else GOOD)
    kpi(c[3], "Recovered via remediation", f"{n_recovered:,}", "promoted after DQX revalidation", GOOD)
    st.write("")
    c = st.columns(4)
    kpi(c[0], "Pending approvals", f"{pend:,}", "submitted, waiting for a checker", ACCENT)
    kpi(c[1], "Awaiting revalidation", f"{await_re:,}", "approved but NOT yet in trusted data", "#0891B2")
    kpi(c[2], "Correction success rate", "n/a" if succ is None else f"{succ:.0f}%", f"{len(ap)} approved corrections revalidated")
    kpi(c[3], "Avg recovery time", "n/a" if hrs is None else (f"{hrs*60:.0f} min" if hrs < 1 else f"{hrs:.1f} h"), "proposal created → promoted")
    st.write("")

    if await_re:
        note(f"<b>{await_re}</b> record(s) have approved corrections but are <b>still in quarantine</b>. "
             f"Approval does not make data valid. Run DQX revalidation in <i>Revalidation Monitor</i>.", "warn")
        st.write("")

    a, b = st.columns([1.1, 1])
    with a:
        ex = explode_codes(open_q)
        by = ex.groupby("issue_code").size().reset_index(name="records").merge(
            rules[["issue_code", "severity", "category"]], on="issue_code").sort_values("records")
        fig = px.bar(by, x="records", y="issue_code", color="severity", color_discrete_map=SEV_COLORS,
                     category_orders={"severity": SEV_ORDER}, orientation="h", title="Open issues by rule (a record can have several)")
        st.plotly_chart(style_fig(fig, 520), width="stretch")
    with b:
        n_init = int((silver.promotion_path == "INITIAL_PASS").sum())
        init_score = 100.0 * n_init / total if total else 0
        sc = pd.DataFrame({"when": ["After first DQX run", "Now"], "score": [init_score, score]})
        fig = px.bar(sc, x="when", y="score", text=sc.score.map("{:.1f}%".format), title="Quality score: first run vs now",
                     color="when", color_discrete_map={"After first DQX run": "#94A3B8", "Now": GOOD})
        fig.update_yaxes(range=[max(0, min(sc.score) - 10), 100], ticksuffix="%")
        st.plotly_chart(style_fig(fig, 250, legend=False), width="stretch")
        stg = open_q.stage.value_counts().reindex(STAGE_ORDER[:-1]).dropna().reset_index()
        stg.columns = ["stage", "records"]
        fig = px.bar(stg, x="records", y="stage", orientation="h", color="stage", color_discrete_map=STAGE_COLORS,
                     title="Where open quarantine records are in the workflow", category_orders={"stage": STAGE_ORDER[::-1]})
        st.plotly_chart(style_fig(fig, 250, legend=False), width="stretch")

    sv = silver.assign(state=silver.promotion_path.map({"INITIAL_PASS": "Trusted (passed first time)", "REMEDIATED": "Trusted (remediated)"}))
    bat = pd.concat([
        sv.groupby(["ingestion_batch_id", "state"]).size().reset_index(name="records"),
        open_q.assign(state="In quarantine").groupby(["ingestion_batch_id", "state"]).size().reset_index(name="records")])
    fig = px.bar(bat, x="ingestion_batch_id", y="records", color="state", title="Outcome by ingestion batch",
                 color_discrete_map={"Trusted (passed first time)": GOOD, "Trusted (remediated)": "#5EEAD4", "In quarantine": BAD})
    st.plotly_chart(style_fig(fig, 320), width="stretch")

    st.subheader("Critical issues needing attention")
    crit_df = (explode_codes(open_q).merge(rules[["issue_code", "severity", "description", "suggested_action"]], on="issue_code")
               .query("severity == 'CRITICAL'").groupby(["issue_code", "description", "suggested_action"]).size()
               .reset_index(name="open_records").sort_values("open_records", ascending=False))
    st.dataframe(crit_df, hide_index=True, width="stretch")


# ═══════════════════════════════ PAGE 2 · QUARANTINE ═════════════════════════════════════════════
def page_quarantine():
    st.title("Quarantine Management")
    st.caption("Every record that failed DQX, with all of its failed rules. Original values are never modified.")
    f1, f2, f3, f4 = st.columns(4)
    status = f1.selectbox("Status", ["OPEN", "RESOLVED", "All"], index=0)
    sev = f2.multiselect("Severity (highest on record)", SEV_ORDER)
    codes = f3.multiselect("Issue code (any)", sorted(rules.issue_code))
    batches = f4.multiselect("Batch", sorted(quar.ingestion_batch_id.unique()))
    g1, g2, g3 = st.columns([1, 1, 2])
    stg = g1.multiselect("Workflow stage", STAGE_ORDER)
    src = g2.multiselect("Source system", sorted(quar.source_system.dropna().unique()))
    multi = g2.checkbox("Only multi-issue records")
    text = g3.text_input("Search record_id / claim_id / policy_id / customer_id")

    d = quar.copy()
    if status != "All": d = d[d.quarantine_status == status]
    if sev: d = d[d.severity_max.isin(sev)]
    if codes: d = d[d.issue_codes.apply(lambda s: any(c in s.split("|") for c in codes))]
    if batches: d = d[d.ingestion_batch_id.isin(batches)]
    if stg: d = d[d.stage.isin(stg)]
    if src: d = d[d.source_system.isin(src)]
    if multi: d = d[d.issue_count > 1]
    if text:
        t = text.strip().lower()
        d = d[d[["record_id", "claim_id", "policy_id", "customer_id"]].fillna("").apply(lambda c: c.str.lower().str.contains(t, regex=False)).any(axis=1)]

    st.markdown(f"**{len(d):,}** records · {int((d.issue_count > 1).sum()):,} with multiple simultaneous issues")
    show = d[["record_id", "ingestion_batch_id", "claim_id", "severity_max", "issue_count", "issue_codes", "stage", "claim_amount_inr", "claim_date"]]
    ev = st.dataframe(show.reset_index(drop=True), hide_index=True, width="stretch", height=330,
                      on_select="rerun", selection_mode="single-row", key="q_table",
                      column_config={"severity_max": "severity", "issue_count": st.column_config.NumberColumn("# issues", width="small")})
    sel = ev.selection.rows if ev and ev.selection else []
    rid = show.reset_index(drop=True).iloc[sel[0]].record_id if sel else None
    if not rid:
        st.info("Select a row to inspect the record, its failed rules and its history.")
        return
    rec = quar[quar.record_id == rid].iloc[0]
    st.divider()
    h1, h2 = st.columns([3, 1])
    h1.subheader(f"{rid}  ·  {rec.claim_id or '(no claim_id)'}")
    h2.button("✏️ Open in Correction Workbench", on_click=goto, args=("Correction Workbench", rid), width="stretch",
              disabled=rec.quarantine_status != "OPEN")
    st.markdown(f"Stage: **{rec.stage}** &nbsp;·&nbsp; highest severity: {sev_pill(rec.severity_max)} &nbsp;·&nbsp; "
                f"re-validation attempts: {int(rec.revalidation_attempts)}", unsafe_allow_html=True)

    details = pd.DataFrame(json.loads(rec.issue_details))
    bad_cols = {c for cs in details["columns"] for c in cs}
    left, right = st.columns([1, 1.3])
    with left:
        st.markdown("##### Original values (raw, immutable)")
        raw_cols = ["claim_id", "policy_id", "provider_id", "customer_id", "claim_date", "claim_amount_inr", "claim_type",
                    "claim_status", "currency", "customer_email", "customer_phone", "source_system", "ingestion_batch_id", "ingestion_date"]
        raw = pd.DataFrame({"field": raw_cols, "original value": [("∅ (empty)" if pd.isna(rec[c]) else rec[c]) for c in raw_cols],
                            "": ["⚠ failing" if c in bad_cols else "" for c in raw_cols]})
        st.dataframe(raw, hide_index=True, width="stretch", height=420)
    with right:
        st.markdown("##### Failed rules (all of them, not just the first)")
        det = details.merge(rules[["issue_code", "category", "suggested_action"]], on="issue_code", how="left")
        for r in det.itertuples():
            st.markdown(f"{sev_pill(r.severity)} **{r.issue_code}** · {r.category}<br><span style='color:{MUTED}'>{r.message}<br>"
                        f"Suggested action: {r.suggested_action}</span>", unsafe_allow_html=True)
            st.write("")
        if rec.issue_count > 1:
            note(f"This record has <b>{rec.issue_count} simultaneous issues</b>. Fixing one is not enough; it is promoted only when "
                 f"DQX revalidation passes <b>all</b> rules.", "warn")
    t1, t2 = st.tabs(["Correction versions", "Audit trail"])
    with t1:
        v = load_all_versions(rid)
        st.dataframe(v[["proposal_id", "correction_version", "issue_code", "field_name", "current_value", "proposed_value", "approval_status",
                        "proposed_by", "reviewer", "review_comment", "revalidation_status", "revalidation_result"]], hide_index=True, width="stretch")
    with t2:
        a = load_audit(rid)
        st.dataframe(a[["event_ts", "event_type", "field_name", "before_value", "after_value", "actor", "decision", "comment", "details"]],
                     hide_index=True, width="stretch")


# ═══════════════════════════════ PAGE 3 · WORKBENCH ══════════════════════════════════════════════
def page_workbench():
    st.title("Correction Workbench")
    st.caption("Propose a corrected value from source evidence. Submitting creates a new version for a checker to approve. "
               "Nothing here changes the raw data or the trusted tables.")
    cands = open_q.sort_values(["severity_max", "record_id"])
    ids = cands.record_id.tolist()
    if st.session_state["selected_record"] not in ids:
        st.session_state["selected_record"] = ids[0] if ids else None
    if not ids:
        st.success("Quarantine is empty. Nothing to correct."); return
    rid = st.selectbox("Record", ids, key="selected_record",
                       format_func=lambda r: f"{r}  ·  {cands.set_index('record_id').loc[r, 'issue_codes']}")
    rec = quar[quar.record_id == rid].iloc[0]
    codes = rec.issue_codes.split("|")
    stage = rec.stage
    st.markdown(f"Stage: **{stage}** &nbsp;·&nbsp; {rec.issue_count} issue(s) &nbsp;·&nbsp; severity {sev_pill(rec.severity_max)}", unsafe_allow_html=True)

    rp = props[props.record_id == rid]
    # checklist
    rows = []
    for code in codes:
        p = rp[rp.issue_code == code]
        if p.empty: s = "❌ no correction proposed"
        else:
            a = p.iloc[0]
            s = {"APPROVED": "✅ approved" + (" (revalidated: still failing)" if a.revalidation_status == "FAILED" else ", awaiting revalidation"),
                 "SUBMITTED": "⏳ submitted, awaiting approval", "REJECTED": "⛔ rejected",
                 "CHANGES_REQUESTED": "↩ changes requested", "PENDING": "💡 suggestion only (not submitted)" if pd.notna(a.proposed_value) else "❌ needs a value"}[a.approval_status]
        rows.append({"issue": code, "field": RULE_FIELD.get(code, ""), "coverage": s})
    st.markdown("##### Issues on this record")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if len(codes) > 1:
        note("Several issues are active at once. <b>Every</b> issue needs a corrected, approved value, "
             "otherwise revalidation will keep the record in quarantine.", "warn")

    st.markdown("##### Propose / edit corrections")
    for p in rp[rp.issue_code.isin(codes)].sort_values("proposal_id").itertuples():
        locked = p.approval_status in ("SUBMITTED", "APPROVED") and p.revalidation_status != "FAILED"
        with st.expander(f"{p.issue_code} → {p.field_name}   [{p.approval_status}]", expanded=not locked):
            c1, c2 = st.columns(2)
            c1.markdown(f"**Original value**<br><code>{p.current_value if pd.notna(p.current_value) else '∅'}</code>", unsafe_allow_html=True)
            c2.markdown(f"**Review requirement**<br>{p.review_requirement.replace('_', ' ').title()}", unsafe_allow_html=True)
            if p.review_comment:
                st.info(f"Reviewer ({p.reviewer}): {p.review_comment}")
            if p.revalidation_result and p.revalidation_status == "FAILED":
                st.error(f"Last revalidation: {p.revalidation_result}")
            st.caption(f"Version {p.correction_version} · proposed by {p.proposed_by} · "
                       f"{'⚠ example suggestion, not a verified fix' if p.proposed_by == 'system.seed' else 'submitted by a user'}")
            if p.field_name == "policy_id":
                pol = db.query(f"SELECT policy_id, policy_status, coverage_type, coverage_limit_inr FROM {T('policies')} WHERE customer_id = :c",
                               dict(c=rec.customer_id))
                st.caption("Policies held by this customer (reference data):")
                st.dataframe(pol, hide_index=True, width="stretch")
            with st.form(f"f_{p.proposal_id}"):
                val = st.text_input("Corrected value", value=p.proposed_value if pd.notna(p.proposed_value) else "", disabled=locked)
                cmt = st.text_input("Evidence / comment", placeholder="e.g. verified against claim form #123", disabled=locked)
                if st.form_submit_button("Submit for approval", disabled=locked, type="primary"):
                    try:
                        v = wf.submit_correction(p.proposal_id, val, USER, cmt or None)
                        refresh(); st.success(f"Submitted as version {v}."); st.rerun()
                    except wf.WorkflowError as e:
                        st.error(str(e))

    st.markdown("##### Add a correction for another field")
    with st.form("add_corr"):
        a1, a2, a3 = st.columns(3)
        issue = a1.selectbox("Fixes issue", codes)
        field = a2.selectbox("Field to change", wf.EDITABLE_FIELDS, index=wf.EDITABLE_FIELDS.index(RULE_FIELD.get(issue, "claim_id")) if RULE_FIELD.get(issue) in wf.EDITABLE_FIELDS else 0)
        value = a3.text_input("Corrected value")
        cmt = st.text_input("Evidence / comment")
        if st.form_submit_button("Submit for approval"):
            try:
                cur = rec[field] if pd.notna(rec[field]) else None
                pid = wf.add_correction(rid, issue, field, cur, value, USER, rec.ingestion_batch_id, cmt or None)
                refresh(); st.success(f"Submitted {pid}."); st.rerun()
            except wf.WorkflowError as e:
                st.error(str(e))


RULE_FIELD = dict(zip(rules.issue_code, rules.field))


# ═══════════════════════════════ PAGE 4 · APPROVAL ═══════════════════════════════════════════════
def page_approval():
    st.title("Approval Center")
    st.caption("Approve the *value*. The record still has to pass DQX revalidation before it reaches trusted data.")
    sub = props[props.approval_status == "SUBMITTED"].merge(quar[["record_id", "issue_codes", "severity_max", "quarantine_status"]], on="record_id")
    sub = sub[sub.quarantine_status == "OPEN"]
    if sub.empty:
        st.success("No corrections are waiting for approval.")
    else:
        f1, f2, f3 = st.columns(3)
        ic = f1.multiselect("Issue", sorted(sub.issue_code.unique()))
        rq = f2.multiselect("Review requirement", sorted(sub.review_requirement.unique()))
        mk = f3.multiselect("Submitted by", sorted(sub.proposed_by.unique()))
        if ic: sub = sub[sub.issue_code.isin(ic)]
        if rq: sub = sub[sub.review_requirement.isin(rq)]
        if mk: sub = sub[sub.proposed_by.isin(mk)]
        sub = sub.sort_values(["severity_max", "record_id"])
        sub["other issues"] = sub.apply(lambda r: ", ".join(c for c in r.issue_codes.split("|") if c != r.issue_code) or "none", axis=1)
        view = sub[["proposal_id", "record_id", "issue_code", "field_name", "current_value", "proposed_value", "proposed_by", "review_requirement",
                    "other issues", "review_comment"]].copy()
        view.insert(0, "select", False)
        view["current_value"] = view.current_value.fillna("∅")
        st.markdown(f"**{len(view)}** submitted correction(s). You are **{USER}**.")
        edited = st.data_editor(view.reset_index(drop=True), hide_index=True, width="stretch", height=380,
                                disabled=[c for c in view.columns if c != "select"],
                                column_config={"select": st.column_config.CheckboxColumn("✔", width="small"),
                                               "current_value": "before", "proposed_value": "after (proposed)"})
        chosen = edited[edited.select].proposal_id.tolist()
        comment = st.text_area("Reviewer comment (required to reject or request changes)", height=70)
        b1, b2, b3 = st.columns(3)
        def run(decision):
            if not chosen:
                st.warning("Select at least one correction."); return
            ok, errs = 0, []
            for pid in chosen:
                try:
                    wf.decide(pid, decision, USER, comment or None); ok += 1
                except wf.WorkflowError as e:
                    errs.append(str(e))
            refresh()
            if ok:
                st.success(f"{ok} correction(s) {decision.lower().replace('_', ' ')}."
                           + (" They are NOT in trusted data yet. Run revalidation." if decision == "APPROVED" else ""))
            for e in errs: st.error(e)
        if b1.button(f"✅ Approve selected ({len(chosen)})", type="primary", width="stretch"): run("APPROVED")
        if b2.button("↩ Request changes", width="stretch"): run("CHANGES_REQUESTED")
        if b3.button("⛔ Reject", width="stretch"): run("REJECTED")

    st.divider()
    aw = props[props.approval_status.eq("APPROVED") & props.revalidation_status.eq("NOT_RUN")]
    if len(aw):
        note(f"<b>{len(aw)}</b> approved correction(s) on <b>{aw.record_id.nunique()}</b> record(s) are waiting for DQX revalidation.", "warn")
        st.button("Go to Revalidation Monitor →", on_click=goto, args=("Revalidation Monitor",))
    st.subheader("Recent decisions")
    dec = props[props.approval_status.isin(["APPROVED", "REJECTED", "CHANGES_REQUESTED"])].copy()
    dec["reviewed_at"] = db.to_dt(dec.reviewed_at)
    st.dataframe(dec.sort_values("reviewed_at", ascending=False)[["reviewed_at", "proposal_id", "record_id", "issue_code", "field_name", "current_value",
                 "proposed_value", "approval_status", "proposed_by", "reviewer", "review_comment", "revalidation_status"]].head(200),
                 hide_index=True, width="stretch")


# ═══════════════════════════════ PAGE 5 · REVALIDATION ═══════════════════════════════════════════
def page_revalidation():
    st.title("Revalidation Monitor")
    note("Only DQX can move a record into trusted data. Revalidation applies every approved correction to a copy of the raw data, "
         "re-runs the <b>full</b> rule set, promotes records that pass everything and keeps the rest in quarantine.")
    st.write("")
    aw = props[props.approval_status.eq("APPROVED") & props.revalidation_status.eq("NOT_RUN")].merge(
        quar[["record_id", "issue_codes", "quarantine_status"]], on="record_id")
    aw = aw[aw.quarantine_status == "OPEN"]
    c1, c2 = st.columns([2, 1])
    with c1:
        st.subheader(f"Awaiting revalidation ({aw.record_id.nunique()} records)")
        if aw.empty:
            st.success("Nothing is waiting. All approved corrections have been revalidated.")
        else:
            allp = props[props.approval_status == "APPROVED"]
            rows = []
            for rid, g in aw.groupby("record_id"):
                codes = rid and quar.loc[quar.record_id == rid, "issue_codes"].iloc[0].split("|")
                fixed_fields = set(allp[allp.record_id == rid].field_name)
                uncovered = [c for c in codes if RULE_FIELD.get(c) not in fixed_fields]
                rows.append({"record_id": rid, "approved corrections": ", ".join(f"{r.field_name}→{r.proposed_value}" for r in g.itertuples()),
                             "open issues": "|".join(codes), "no approved fix for": ", ".join(uncovered) or "-",
                             "likely outcome": "will pass" if not uncovered else "likely to stay in quarantine"})
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=300)
            st.caption("'Likely outcome' is only a hint. The authoritative result is DQX's verdict.")
    with c2:
        st.subheader("Run")
        if st.button("▶ Run DQX revalidation", type="primary", width="stretch", disabled=aw.empty):
            try:
                with st.spinner("Running DQX…" if db.MODE == "local" else "Starting job…"):
                    res = wf.trigger_revalidation(USER)
                refresh()
                if res["mode"] == "live":
                    st.session_state["job_run_id"] = res["job_run_id"]
                    st.success(f"Job run {res['job_run_id']} started.")
                else:
                    st.success(f"{res['promoted']} promoted · {res['failed']} stayed in quarantine.")
                    st.rerun()
            except wf.WorkflowError as e:
                st.error(str(e))
            except Exception as e:  # pragma: no cover
                st.error(f"Could not start revalidation: {e}")
        if db.MODE == "live" and st.session_state.get("job_run_id"):
            if st.button("Check job status", width="stretch"):
                from databricks.sdk import WorkspaceClient
                r = WorkspaceClient().jobs.get_run(st.session_state["job_run_id"])
                st.info(f"{r.state.life_cycle_state.value if r.state and r.state.life_cycle_state else '?'} · "
                        f"{r.state.result_state.value if r.state and r.state.result_state else ''}")
                refresh()

    runs = load("runs")
    st.subheader("Run history")
    if runs.empty:
        st.info("No revalidation has run yet.")
        return
    runs["started_at"] = db.to_dt(runs.started_at)
    runs = runs.sort_values("started_at", ascending=False)
    st.dataframe(runs[["started_at", "run_id", "triggered_by", "candidates", "promoted", "failed", "status", "message"]], hide_index=True, width="stretch")

    last = runs[runs.candidates > 0]
    if last.empty:
        return
    rid = st.selectbox("Inspect run", last.run_id.tolist())
    out = props[props.revalidation_run_id == rid]
    cA, cB = st.columns(2)
    kpi(cA, "Promoted to trusted", int((out.revalidation_status == "PASSED").sum()), "corrections whose record passed every rule", GOOD)
    kpi(cB, "Stayed in quarantine", int((out.revalidation_status == "FAILED").sum()), "record still failing at least one rule", BAD)
    st.write("")
    st.dataframe(out.sort_values(["revalidation_status", "record_id"])[["record_id", "proposal_id", "issue_code", "field_name", "current_value",
                 "proposed_value", "revalidation_status", "revalidation_result"]], hide_index=True, width="stretch")


# ═══════════════════════════════ PAGE 6 · ANALYTICS ══════════════════════════════════════════════
def page_analytics():
    st.title("Quality Analytics")
    t1, t2, t3, t4 = st.tabs(["Where issues come from", "Recurring & combined issues", "Remediation performance", "Audit log"])
    with t1:
        ex_all = explode_codes(quar)
        base = ex_all.groupby(["ingestion_batch_id", "issue_code"]).size().reset_index(name="failures").merge(
            rules[["issue_code", "category", "severity"]], on="issue_code", how="left")
        if base.empty:
            st.info("No quarantined records.")
        else:
            piv = base.pivot_table(index="issue_code", columns="ingestion_batch_id", values="failures", aggfunc="sum", fill_value=0)
            piv = piv.loc[piv.sum(axis=1).sort_values().index]
            fig = go.Figure(go.Heatmap(z=piv.values, x=piv.columns, y=piv.index, colorscale=[[0, "#F1F5F9"], [1, "#B91C1C"]],
                                       text=piv.values, texttemplate="%{text}", hovertemplate="%{y} · %{x}: %{z}<extra></extra>"))
            fig.update_layout(title="Failures: rule × ingestion batch")
            st.plotly_chart(style_fig(fig, 560, legend=False), width="stretch")
        a, b = st.columns(2)
        cat = base.groupby(["category", "severity"]).failures.sum().reset_index()
        a.plotly_chart(style_fig(px.bar(cat, x="category", y="failures", color="severity", color_discrete_map=SEV_COLORS,
                                        category_orders={"severity": SEV_ORDER}, title="Failures by category & severity"), 340), width="stretch")
        tot = pd.concat([silver[["record_id", "source_system"]], quar[["record_id", "source_system"]]]).groupby("source_system").size().rename("total")
        bad = quar.groupby("source_system").size().rename("quarantined")
        rate = pd.concat([tot, bad], axis=1).fillna(0); rate["rate"] = 100 * rate.quarantined / rate.total
        b.plotly_chart(style_fig(px.bar(rate.reset_index(), x="source_system", y="rate", title="Quarantine rate by source system (%)",
                                        color_discrete_sequence=[ACCENT]), 340, legend=False), width="stretch")
    with t2:
        a, b = st.columns(2)
        dist = quar.issue_count.value_counts().sort_index().reset_index(); dist.columns = ["issues_on_record", "records"]
        a.plotly_chart(style_fig(px.bar(dist, x="issues_on_record", y="records", title="Issues per quarantined record",
                                        color_discrete_sequence=[ACCENT]), 320, legend=False), width="stretch")
        combo = quar[quar.issue_count > 1].groupby("issue_codes").size().reset_index(name="records").sort_values("records", ascending=False).head(12)
        b.markdown("**Most common issue combinations**")
        b.dataframe(combo, hide_index=True, width="stretch", height=300)
        note(f"{int((quar.issue_count > 1).sum()):,} of {len(quar):,} quarantined records ({100 * (quar.issue_count > 1).mean():.0f}%) have more than one issue. "
             "These are the records where fixing a single field is not enough.")
        ex = explode_codes(quar)
        rec = ex.groupby("issue_code").agg(records=("record_id", "nunique"), batches=("ingestion_batch_id", "nunique")).reset_index()
        rec = rec.merge(rules[["issue_code", "category", "severity"]], on="issue_code").sort_values("records", ascending=False)
        st.markdown("**Recurring rules** (appear in every batch = systemic, not a one-off)")
        st.dataframe(rec.assign(systemic=rec.batches >= quar.ingestion_batch_id.nunique()), hide_index=True, width="stretch")
    with t3:
        funnel = pd.DataFrame({"stage": ["Proposals (all versions' latest)", "Submitted or later", "Approved", "Revalidated", "Promoted"],
                               "count": [len(props), int(props.approval_status.isin(["SUBMITTED", "APPROVED", "REJECTED", "CHANGES_REQUESTED"]).sum()),
                                         int((props.approval_status == "APPROVED").sum()), int(props.revalidation_status.isin(["PASSED", "FAILED"]).sum()),
                                         int((props.revalidation_status == "PASSED").sum())]})
        fig = go.Figure(go.Funnel(y=funnel.stage, x=funnel["count"], marker=dict(color=[ "#94A3B8", "#6B8EAD", ACCENT, "#0891B2", GOOD])))
        fig.update_layout(title="Correction funnel")
        st.plotly_chart(style_fig(fig, 320, legend=False), width="stretch")
        done = props[props.revalidation_status.isin(["PASSED", "FAILED"])]
        if done.empty:
            st.info("Revalidate some approved corrections to see success rates and turnaround here.")
        else:
            by = done.groupby(["issue_code", "revalidation_status"]).size().reset_index(name="corrections")
            st.plotly_chart(style_fig(px.bar(by, x="issue_code", y="corrections", color="revalidation_status", title="Revalidation outcome by issue",
                                             color_discrete_map={"PASSED": GOOD, "FAILED": BAD}), 340), width="stretch")
        runs = load("runs")
        if len(runs):
            runs["started_at"] = db.to_dt(runs.started_at)
            st.dataframe(runs.sort_values("started_at")[["started_at", "run_id", "candidates", "promoted", "failed", "status"]],
                         hide_index=True, width="stretch")
    with t4:
        a = load_audit(None, 5000)
        f1, f2, f3 = st.columns(3)
        et = f1.multiselect("Event type", sorted(a.event_type.unique()), default=[x for x in sorted(a.event_type.unique()) if x not in ("QUARANTINED", "PROPOSED")])
        ac = f2.multiselect("Actor", sorted(a.actor.dropna().unique()))
        rq = f3.text_input("Record id contains")
        if et: a = a[a.event_type.isin(et)]
        if ac: a = a[a.actor.isin(ac)]
        if rq: a = a[a.record_id.str.contains(rq, case=False, na=False)]
        st.dataframe(a[["event_ts", "event_type", "record_id", "proposal_id", "correction_version", "field_name", "before_value", "after_value",
                        "decision", "actor", "comment", "details"]].head(1000), hide_index=True, width="stretch", height=480)


{"Executive Overview": page_overview, "Quarantine Management": page_quarantine, "Correction Workbench": page_workbench,
 "Approval Center": page_approval, "Revalidation Monitor": page_revalidation, "Quality Analytics": page_analytics}[st.session_state["page"]]()
