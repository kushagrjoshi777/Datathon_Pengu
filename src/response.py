"""The structured answer: its schema, parsing, markdown export and the no-LLM brief."""
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ValidationError

from .context_builder import Context


class Finding(BaseModel):
    statement: str
    citations: list[str]


class Action(BaseModel):
    step: str
    kind: Literal["diagnostic", "remediation", "escalation"]
    command: str
    requires_approval: bool


class Impact(BaseModel):
    severity: str
    affected_devices: list[str]
    affected_services: list[str]
    description: str
    citations: list[str]


class Analysis(BaseModel):
    """Fields have no defaults because Gemini's schema support does not accept them."""

    summary: str
    root_cause: str
    root_cause_status: Literal["supported", "hypothesis", "insufficient_evidence", "not_applicable"]
    root_cause_citations: list[str]
    evidence: list[Finding]
    confidence: Literal["High", "Medium", "Low", "Not assessed"]
    confidence_rationale: str
    missing_evidence: list[str]
    actions: list[Action]
    impact: Impact
    historical_correlation: list[Finding]


STATUS_LABELS = {
    "supported": "Supported by the data",
    "hypothesis": "Hypothesis, not proven",
    "insufficient_evidence": "Insufficient evidence",
    "not_applicable": "Not a root-cause question",
}


class ResponseFormatError(ValueError):
    """Gemini's reply was not the JSON object we asked for."""


def parse_analysis(text: str) -> Analysis:
    cleaned = re.sub(r"^\s*```(?:json)?|```\s*$", "", text or "").strip()
    try:
        return Analysis.model_validate(json.loads(cleaned))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ResponseFormatError(f"Gemini returned an unexpected format ({exc.__class__.__name__}).") from exc


def _cite(ids: list[str]) -> str:
    return " " + " ".join(f"`{i}`" for i in ids) if ids else ""


def to_markdown(a: Analysis) -> str:
    lines = [a.summary, "", "### 1. ROOT CAUSE", f"*{STATUS_LABELS[a.root_cause_status]}.* {a.root_cause}"
             + _cite(a.root_cause_citations), "", "### 2. EVIDENCE"]
    lines += [f"- {f.statement}{_cite(f.citations)}" for f in a.evidence] or ["- No supporting evidence."]
    lines += ["", "### 3. CONFIDENCE", f"**{a.confidence}.** {a.confidence_rationale}"]
    lines += [f"- Missing: {m}" for m in a.missing_evidence]
    lines += ["", "### 4. RECOMMENDED ACTIONS"]
    for n, act in enumerate(a.actions, 1):
        lines.append(f"{n}. ({act.kind}{', NEEDS HUMAN APPROVAL' if act.requires_approval else ''}) {act.step}")
        if act.command:
            lines.append(f"   `{act.command}`")
    if not a.actions:
        lines.append("None.")
    lines += ["", "### 5. IMPACT ANALYSIS", f"**Severity:** {a.impact.severity}  ",
              f"**Devices:** {', '.join(a.impact.affected_devices) or 'none identified'}  ",
              f"**Services:** {', '.join(a.impact.affected_services) or 'none identified'}  ",
              a.impact.description + _cite(a.impact.citations), "", "### 6. HISTORICAL CORRELATION"]
    lines += [f"- {f.statement}{_cite(f.citations)}" for f in a.historical_correlation] or ["- None found."]
    return "\n".join(lines)


def evidence_brief(context: Context, names: dict[str, str]) -> Analysis:
    """Same six sections, filled only by code from retrieved records. No cause is inferred."""
    order = {"trend": 0, "derived": 1, "syslog": 2, "topology": 3, "device": 4, "metric": 5, "quality": 6}
    records = sorted((e for e in context.evidence if e.kind in order and not e.id.startswith("IMPACT-")),
                     key=lambda e: (order[e.kind], -e.score))
    tickets = [e for e in context.evidence if e.kind == "incident" and e.parts]
    references = [e for e in context.evidence if e.kind == "incident" and not e.parts]
    reach = [e for e in context.evidence if e.id.startswith("IMPACT-")]

    findings = []
    for ticket in tickets:
        findings.append(Finding(statement=ticket.text.split(" | user report:")[0], citations=[ticket.id]))
    findings += [Finding(statement=e.text, citations=[e.id]) for e in records[:10]]
    devices = dict.fromkeys(names.get(d, d) for t in tickets for d in t.device_ids)
    business = [m.group(1) for t in tickets if (m := re.search(r"business impact: (.*?) \|", t.text))]
    severities = sorted({t.text.split()[0] for t in tickets})
    return Analysis(
        summary=(f"Retrieved {len(context.evidence)} records. " if context.evidence else "No matching records were found. ")
        + "Evidence-only mode: these are dataset facts, with no AI interpretation.",
        root_cause="Not determined. Add a Gemini API key to get a root-cause analysis of the evidence below.",
        root_cause_status="insufficient_evidence", root_cause_citations=[],
        evidence=findings, confidence="Not assessed",
        confidence_rationale="No diagnosis was made, so there is nothing to rate.",
        missing_evidence=[*context.unavailable, *context.notes], actions=[],
        impact=Impact(
            severity=", ".join(severities) + " (from tickets)" if severities else "Not recorded",
            affected_devices=list(devices), affected_services=[],
            description=" ".join([*business, *(e.text for e in reach)]) or "No impact information was retrieved.",
            citations=[e.id for e in [*tickets, *reach]]),
        historical_correlation=[Finding(statement=e.text, citations=[e.id]) for e in references],
    )
