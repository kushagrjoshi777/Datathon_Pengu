"""Incident ticket retrieval."""
from __future__ import annotations

import re

import pandas as pd

from .evidence import Evidence, keyword_scores

SOURCE = "incident_tickets.json"
# reported_by / assigned_to are deliberately left out: they hold personal e-mail addresses
# that are not needed for diagnosis and should not be sent to an external API.
SEARCH_FIELDS = ("ticket_id", "title", "symptom_summary", "user_reported_description", "business_impact")


def event_time(step: dict, incident: dict) -> pd.Timestamp | None:
    """Timeline entries hold either a full timestamp or just 'HH:MM' on the ticket's creation date."""
    raw = str(step.get("time", ""))
    if "T" not in raw:
        raw = f"{str(incident.get('created_at', ''))[:10]}T{raw}"
    ts = pd.to_datetime(raw, errors="coerce", utc=True)
    return None if pd.isna(ts) else ts


def _search_text(incident: dict) -> str:
    parts = [str(incident.get(f, "")) for f in SEARCH_FIELDS]
    parts += [str(a) for a in incident.get("alerts_triggered") or []]
    parts += [str(t.get("event", "")) for t in incident.get("timeline") or []]
    return " ".join(parts).replace("_", " ")


def retrieve_incidents(incidents: list[dict], query, limit: int = 4) -> list[Evidence]:
    known = {i.get("ticket_id") for i in incidents}
    scored = []
    keyword_matched = False
    for incident, keyword in zip(incidents, keyword_scores(query.terms, [_search_text(i) for i in incidents])):
        ticket = incident.get("ticket_id")
        network = incident.get("affected_network")
        named = ticket in query.ticket_ids
        if query.ticket_ids and not named:
            continue
        if query.networks and network not in query.networks and not named:
            continue
        if query.severities and str(incident.get("severity", "")).upper() not in query.severities:
            continue
        on_device = bool(set(incident.get("affected_devices") or []) & set(query.device_ids))
        # History, summary and alert questions carry few content words ("Has this happened
        # before?"), so every ticket still in scope counts as a match for them.
        broad = query.has("history") or query.has("alerts") or bool(query.severities)
        in_window = any(query.in_window(event_time(step, incident)) for step in incident.get("timeline") or [])
        if not (named or on_device or keyword or broad or in_window):
            continue
        keyword_matched = keyword_matched or bool(keyword)
        scored.append((keyword + 5 * on_device + 6 * named + 4 * in_window + 2 * broad, incident))
    scored.sort(key=lambda item: -item[0])
    if keyword_matched and not (query.has("alerts") or query.severities):
        best = scored[0][0]  # drop tickets that only share an incidental word
        scored = [item for item in scored if item[0] >= 0.4 * best]

    out: list[Evidence] = []
    for score, incident in scored[:limit]:
        out.append(_to_evidence(incident, 5 + score))
        for ref in incident.get("previous_similar_incidents") or []:
            if ref in known or any(e.id == ref for e in out):
                continue
            out.append(Evidence(
                ref, "incident", f"{SOURCE}, {incident['ticket_id']}.previous_similar_incidents",
                f"Listed as similar to {incident['ticket_id']}. No record for {ref} is in the dataset, so its "
                "cause, symptoms and resolution are unknown.",
                6.0 if query.has("history") else 4.5, (), incident.get("affected_network")))
    return out


def _to_evidence(incident: dict, score: float) -> Evidence:
    ticket = incident["ticket_id"]
    fields = [
        f"{incident.get('severity')} {incident.get('status')} | {incident.get('title')}",
        f"network={incident.get('affected_network')}, devices={','.join(incident.get('affected_devices') or [])}, "
        f"created={incident.get('created_at')}",
        f"symptoms: {incident.get('symptom_summary')}",
        f"user report: {incident.get('user_reported_description')}",
        f"alerts: {', '.join(incident.get('alerts_triggered') or [])}",
        f"business impact: {incident.get('business_impact')}",
        f"MTTR target: {incident.get('mttr_target_minutes')} min",
        f"similar incidents: {', '.join(incident.get('previous_similar_incidents') or []) or 'none listed'}",
    ]
    timeline = incident.get("timeline") or []
    return Evidence(
        ticket, "incident", SOURCE, " | ".join(fields), score,
        tuple(incident.get("affected_devices") or []), incident.get("affected_network"),
        {f"{ticket}/T{n}": f"{step.get('time')} {step.get('event')}" for n, step in enumerate(timeline, 1)})


# Events that are tempting to name as a cause, so their place in the sequence is spelled out.
TRIGGER_RE = re.compile(r"crash|upgrade|maintenance|restart|chang", re.I)


def event_order(incident: dict) -> list[Evidence]:
    """State what was recorded before and after each candidate trigger, and how far apart."""
    ticket = incident["ticket_id"]
    steps = [(n, ts, str(s.get("event"))) for n, s in enumerate(incident.get("timeline") or [], 1)
             if (ts := event_time(s, incident)) is not None]
    lines = []
    for n, when, event in steps:
        if not TRIGGER_RE.search(event) or "auto-" in event:
            continue
        earlier = [f"'{e}' (T{m})" for m, ts, e in steps if ts < when and "created" not in e]
        later = [(m, ts, e) for m, ts, e in steps if ts > when and "created" not in e]
        text = f"'{event}' (T{n}) was recorded"
        if earlier:
            text += f" AFTER {', '.join(earlier)}, so on the recorded times it did not cause them"
        if later:
            m, ts, e = later[0]
            minutes = int((ts - when).total_seconds() // 60)
            gap = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
            text += f"{'; and' if earlier else ''} {gap} before '{e}' (T{m})"
        lines.append(text + ".")
    if not lines:
        return []
    return [Evidence(f"ORDER-{ticket}", "derived", f"computed from {ticket} timeline",
                     " ".join(lines) + " Recorded times may lag the real events.", 8.0,
                     tuple(incident.get("affected_devices") or []), incident.get("affected_network"))]
