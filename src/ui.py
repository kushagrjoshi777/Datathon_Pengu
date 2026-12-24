"""Streamlit rendering. All text from the data or from Gemini is HTML-escaped here."""
from __future__ import annotations

from html import escape

import pandas as pd
import streamlit as st

from .context_builder import SECTIONS, Context
from .data_loader import Dataset
from .pipeline import Outcome
from .response import STATUS_LABELS, to_markdown

CSS = """
<style>
.stApp { background:
  radial-gradient(900px 500px at 85% -10%, rgba(124,92,255,.16), transparent 65%),
  radial-gradient(900px 520px at 10% -15%, rgba(51,140,237,.16), transparent 65%), #0b1120; }
.stAppHeader { background: #0b1120; }
.stButton button p { white-space: normal; }
.block-container { max-width: 1180px; padding-top: 4.6rem; }
[data-testid="stSidebar"] { background: #0d1526; border-right: 1px solid #24304a; }
.hd h1 { font-size: clamp(1.5rem, 3vw, 2.1rem); font-weight: 700; letter-spacing: -.02em; margin: 0; padding: 0; color: #f3f6fc; }
.hd p { color: #9fb0cc; margin: .4rem 0 0; max-width: 68ch; }
.nets { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: .75rem; }
.net { background: #111a2e; border: 1px solid #24304a; border-radius: .7rem; padding: .85rem 1rem; }
.net b { font-size: .92rem; color: #f3f6fc; }
.net div { color: #9fb0cc; font-size: .84rem; margin-top: .3rem; line-height: 1.45; }
.sec { font-size: .74rem; font-weight: 600; letter-spacing: .07em; color: #9db4ff; margin-bottom: .35rem; }
.q { font-size: 1.2rem; font-weight: 600; color: #f3f6fc; line-height: 1.35; }
.scope { color: #9fb0cc; font-size: .84rem; margin-top: .25rem; }
.lead { font-size: 1.03rem; line-height: 1.6; }
.body { line-height: 1.6; font-size: .95rem; overflow-wrap: anywhere; }
.muted { color: #9fb0cc; font-size: .86rem; line-height: 1.5; }
.tag { display: inline-block; font-size: .76rem; font-weight: 600; border-radius: .35rem; padding: .1rem .5rem;
  border: 1px solid #3a4a6b; color: #d5deee; margin-right: .35rem; white-space: nowrap; }
.tag.crit { border-color: #dc3c3d; background: rgba(220,60,61,.16); }
.tag.warn { border-color: #fbb315; background: rgba(251,179,21,.12); }
.tag.good { border-color: #0aac23; background: rgba(10,172,35,.14); }
.cite { font-family: ui-monospace, Consolas, monospace; font-size: .74rem; color: #b9c8ff; background: rgba(109,141,255,.13);
  border-radius: .3rem; padding: .08rem .38rem; margin-right: .25rem; cursor: help; white-space: nowrap; }
.find { padding: .5rem 0; border-top: 1px solid #1d2840; }
.find:first-of-type { border-top: 0; }
.src { display: flex; justify-content: space-between; gap: .5rem; font-size: .87rem; padding: .22rem 0; }
.src span:last-child { color: #9fb0cc; text-align: right; }
.rec { font-size: .86rem; line-height: 1.5; padding: .45rem 0; border-top: 1px solid #1d2840; overflow-wrap: anywhere; }
</style>
"""

SUGGESTIONS = {
    "Diagnose": ["Why did BGP drop on ROUTER-LAB-01?", "Explain the impact of the 5G-UPF-01 crash",
                 "Why is SW-LAB-02 down?"],
    "Assess": ["What if ROUTER-LAB-01 goes offline?", "Which devices have critical alerts?",
               "Summarise all P1 incidents"],
    "Telemetry and versions": ["Plot CPU utilisation for ROUTER-LAB-01", "Compare CPU across devices",
                               "Are there software version mismatches?"],
}
TONE = {"High": "good", "Medium": "warn", "Low": "crit", "Not assessed": ""}


def header() -> None:
    st.html(CSS)
    st.html('<div class="hd"><h1>AI-Powered Network Troubleshooting Assistant</h1>'
            "<p>Ask about an outage, a device or a metric. Answers cite the syslog, SNMP, inventory, topology "
            "and incident records they rest on.</p></div>")


def network_overview(ds: Dataset) -> None:
    if ds.inventory.empty:
        return
    cards = []
    for network, devices in ds.inventory.groupby("lab_network"):
        down = devices[devices["status"].str.upper() != "UP"]
        tickets = [i for i in ds.incidents if i.get("affected_network") == network
                   and str(i.get("status", "")).upper() not in ("RESOLVED", "CLOSED")]
        health = "; ".join(f"{r.device_name} {r.status}" for r in down.itertuples()) or "All devices up"
        tags = "".join(f'<span class="tag {"crit" if t.get("severity") == "P1" else "warn"}" '
                       f'title="{escape(str(t.get("title")))}">{escape(str(t.get("severity")))} '
                       f'{escape(str(t.get("status")).replace("_", " ").lower())}</span>' for t in tickets)
        cards.append(f'<div class="net"><b>{escape(network)}</b><div>{len(devices) - len(down)} of {len(devices)} '
                     f'devices up</div><div>{escape(health)}</div><div>{tags or "No active incidents"}</div></div>')
    st.html(f'<div class="nets">{"".join(cards)}</div>')
    if len(ds.metrics):
        st.caption(f"Recorded lab snapshot, latest SNMP sample {ds.metrics['timestamp'].max():%Y-%m-%d %H:%M} UTC. "
                   "This is not a live feed.")


def suggestions() -> str | None:
    chosen = None
    for column, (group, questions) in zip(st.columns(len(SUGGESTIONS)), SUGGESTIONS.items()):
        with column:
            st.html(f'<div class="muted">{group}</div>')
            for question in questions:
                if st.button(question, key=f"suggest-{question}", width="stretch"):
                    chosen = question
    return chosen


def source_status(ds: Dataset) -> None:
    icons = {"ok": "✓", "partial": "⚠", "missing": "✕", "invalid": "✕"}
    rows = [f'<div class="src" title="{escape(s.filename)}"><span>{icons[s.state]} {escape(s.label)}</span>'
            f'<span>{f"{s.records} records" if s.usable else s.state}</span></div>' for s in ds.sources]
    st.html("".join(rows))
    for s in ds.sources:
        if s.state == "missing":
            st.caption(f"Add `{s.filename}` to the data folder to include it in answers.")
        elif s.issues:
            st.caption(f"`{s.filename}`: {'; '.join(s.issues)}")


def _cites(ids: list[str], context: Context) -> str:
    known = context.citable
    return "".join(f'<span class="cite" title="{escape(known[i][0].source + ": " + known[i][1], quote=True)}">'
                   f"{escape(i)}</span>" for i in ids if i in known)


def _section(title: str) -> None:
    st.html(f'<div class="sec">{title}</div>')


def _findings(items, context: Context, empty: str) -> None:
    st.html("".join(f'<div class="find body">{escape(f.statement)}<div>{_cites(f.citations, context)}</div></div>'
                    for f in items) or f'<div class="muted">{empty}</div>')


def _scope_line(outcome: Outcome, ds: Dataset) -> str:
    q = outcome.query
    names = {v: k for k, v in ds.names_to_ids.items()}
    parts = [", ".join(names.get(d, d) for d in q.device_ids), ", ".join(q.networks), ", ".join(q.severities)]
    if q.time_window:
        low, high = q.time_window
        parts.append(f"{low // 60:02d}:{low % 60:02d} to {high // 60:02d}:{high % 60:02d} UTC")
    return "Scope: " + (" · ".join(p for p in parts if p) or "all networks")


def report(outcome: Outcome, ds: Dataset, index: int, latest: bool, requested_model: str) -> None:
    with st.container(border=True, key=f"case-{index}"):
        st.html(f'<div class="q">{escape(outcome.question)}</div>'
                f'<div class="scope">{escape(_scope_line(outcome, ds))}</div>')
        for note in outcome.context.notes:
            st.caption(note)
        if not latest:
            if outcome.analysis:
                st.html(f'<div class="body">{escape(outcome.analysis.summary)}</div>')
            if not st.toggle("Show full report", key=f"open-{index}"):
                return
        if outcome.error:
            st.error(f"{outcome.error} Showing the retrieved evidence instead.")
        if outcome.query.has("chart"):
            _charts(outcome, index)
        if outcome.analysis:
            _analysis(outcome, index)
        _records(outcome.context)
        timing = f"Retrieval {outcome.retrieval_s:.2f} s, total {outcome.total_s:.1f} s."
        if outcome.model and outcome.model != requested_model:
            st.caption(f"{requested_model} was unavailable, so {outcome.model} answered instead.")
        st.caption(f"{timing} Model: {outcome.model}." if outcome.model else f"{timing} No AI model was used.")


def _analysis(outcome: Outcome, index: int) -> None:
    a, context = outcome.analysis, outcome.context
    ai = outcome.mode == "gemini"
    if ai:
        st.html(f'<div class="lead">{escape(a.summary)}</div>')
        _validation(outcome)
    else:
        st.info(a.summary)

    left, right = st.columns([2, 1], gap="medium")
    with left, st.container(border=True):
        _section("1. ROOT CAUSE")
        st.html(f'<span class="tag">{STATUS_LABELS[a.root_cause_status]}</span>'
                f'<div class="body" style="margin-top:.5rem">{escape(a.root_cause)}</div>'
                f"<div>{_cites(a.root_cause_citations, context)}</div>")
    with left, st.expander(f"2. EVIDENCE ({len(a.evidence)})", expanded=True):
        _findings(a.evidence, context, "No supporting evidence was found.")
    with right, st.container(border=True):
        _section("3. CONFIDENCE")
        st.html(f'<span class="tag {TONE[a.confidence]}">{a.confidence}</span>'
                f'<div class="muted" style="margin-top:.5rem">{escape(a.confidence_rationale)}</div>')
        if ai:
            st.html('<div class="muted">A judgement by the model, not a calibrated probability.</div>')
        if a.missing_evidence:
            st.html('<div class="muted"><b>Missing or uncertain</b><br>' + "<br>".join(map(escape, a.missing_evidence)) + "</div>")
    with st.container(border=True):
        _section("4. RECOMMENDED ACTIONS")
        if not a.actions:
            st.html('<div class="muted">No actions suggested.</div>' if ai else
                    '<div class="muted">Recommendations need the Gemini analysis.</div>')
        for n, action in enumerate(a.actions, 1):
            tag = '<span class="tag warn">Needs human approval</span>' if action.requires_approval else ""
            st.html(f'<div class="body">{n}. {escape(action.step)}</div>'
                    f'<div style="margin-top:.25rem"><span class="tag">{action.kind.capitalize()}</span>{tag}</div>')
            if action.command:
                st.code(action.command, language=None)
        if a.actions:
            st.caption("Suggestions only. This app never connects to devices or runs commands. "
                       "Check syntax against the platform and version first.")
    left, right = st.columns(2, gap="medium")
    with left.container(border=True, height="stretch"):
        _section("5. IMPACT ANALYSIS")
        st.html(f'<div class="body"><b>Severity:</b> {escape(a.impact.severity)}<br>'
                f'<b>Devices:</b> {escape(", ".join(a.impact.affected_devices) or "none identified")}<br>'
                f'<b>Services:</b> {escape(", ".join(a.impact.affected_services) or "none identified")}</div>'
                f'<div class="body" style="margin-top:.4rem">{escape(a.impact.description)}</div>'
                f"<div>{_cites(a.impact.citations, context)}</div>")
    with right.container(border=True, height="stretch"):
        _section("6. HISTORICAL CORRELATION")
        _findings(a.historical_correlation, context, "No related past incidents were found.")
    st.download_button("Download report", f"# {outcome.question}\n\n{to_markdown(a)}\n", f"rca-{index + 1}.md",
                       "text/markdown", key=f"download-{index}")


def _validation(outcome: Outcome) -> None:
    v = outcome.validation
    if v.passed:
        st.caption(f"✓ Evidence check: all {v.checked_citations} citations exist, and no unsupported names, "
                   "times or percentages were detected. The reasoning still needs an engineer's review.")
    else:
        problems = v.problems()
        st.warning(f"Evidence check found {len(problems)} item(s) to verify before relying on this answer:\n\n"
                   + "\n".join(f"- `{p.replace('`', '')}`" for p in problems))


def _charts(outcome: Outcome, index: int) -> None:
    if not outcome.charts:
        st.info("The SNMP data has no samples for that metric and scope, so there is nothing to chart.")
    for n, chart in enumerate(outcome.charts):
        st.markdown(f"**{chart.title}**")
        st.plotly_chart(chart.figure, width="stretch", theme=None, key=f"chart-{index}-{n}",
                        config={"displayModeBar": False})
        st.caption(chart.note)
        with st.expander("Show as table"):
            st.dataframe(chart.table, hide_index=True, width="stretch")


def _records(context: Context) -> None:
    if not context.evidence:
        return
    with st.expander(f"Retrieved source records ({len(context.evidence)})"):
        for kind, title in SECTIONS.items():
            if items := context.of_kind(kind):
                st.html(f'<div class="sec" style="margin-top:.6rem">{title}</div>' + "".join(
                    f'<div class="rec"><span class="cite">{escape(e.id)}</span><span class="muted">{escape(e.source)}</span>'
                    f"<br>{escape(e.text)}" + "".join(f'<br><span class="muted">{escape(t)}</span>' for t in e.parts.values())
                    + "</div>" for e in items))
