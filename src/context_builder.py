"""Run every retriever, rank the results and build the bounded context sent to Gemini."""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .data_loader import Dataset
from .data_quality import find_quality_issues
from .evidence import Evidence
from .incidents import event_order, retrieve_incidents
from .inventory import retrieve_devices, unhealthy_summary, version_mismatches
from .metrics import retrieve_metrics
from .query_analysis import Query
from .syslog import retrieve_syslog
from .topology import retrieve_topology

SECTIONS = {
    "syslog": "SYSLOG", "trend": "SNMP TRENDS (computed)", "metric": "SNMP SAMPLES",
    "incident": "INCIDENT TICKETS", "device": "DEVICE INVENTORY", "topology": "TOPOLOGY",
    "derived": "COMPUTED FROM THE DATA", "quality": "DATA QUALITY WARNINGS",
}


@dataclass
class Context:
    query: Query
    evidence: list[Evidence] = field(default_factory=list)  # highest score first
    unavailable: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    text: str = ""

    @property
    def citable(self) -> dict[str, tuple[Evidence, str]]:
        """Every id that may be cited -> (parent evidence, text)."""
        out = {e.id: (e, e.text) for e in self.evidence}
        for e in self.evidence:
            out.update({pid: (e, text) for pid, text in e.parts.items()})
        return out

    def of_kind(self, *kinds: str) -> list[Evidence]:
        return [e for e in self.evidence if e.kind in kinds]


def _gather(ds: Dataset, query: Query) -> list[Evidence]:
    networks = ds.networks_by_device
    found = [
        *retrieve_syslog(ds.syslog, query, networks),
        *retrieve_metrics(ds.metrics, query, networks),
        *retrieve_devices(ds.inventory, query),
        *retrieve_topology(ds.topology, query),
        *retrieve_incidents(ds.incidents, query),
    ]
    if query.has("versions") or (query.device_ids and query.has("commands")):
        found += version_mismatches(ds.inventory, query)
    if query.has("alerts"):
        found += unhealthy_summary(ds.inventory, query)
    retrieved = {e.id for e in found}
    found += [order for i in ds.incidents if i["ticket_id"] in retrieved for order in event_order(i)]
    # Warnings are attached only when they concern something that was retrieved.
    direct = {d for e in found
              if e.kind in ("device", "incident", "metric") or e.id.startswith("VER-") for d in e.device_ids}
    shown = {e.source for e in found}
    for issue in find_quality_issues(ds):
        if query.networks and issue.network not in query.networks:
            continue
        if not set(issue.device_ids) & direct:
            continue
        if issue.source.startswith("snmp_metrics.csv") and issue.source not in shown:
            continue
        found.append(issue)
    return found


def _fit(evidence: list[Evidence], budget: int) -> list[Evidence]:
    """Keep the best item of each kind, then fill the budget in score order."""
    ranked = sorted(evidence, key=lambda e: -e.score)
    first_of_kind = {e.kind: e for e in reversed(ranked)}.values()
    chosen, used = {}, 0
    for item in [*sorted(first_of_kind, key=lambda e: -e.score), *ranked]:
        size = len(item.render()) + 1
        if item.id in chosen or used + size > budget:
            continue
        chosen[item.id] = item
        used += size
    return [e for e in ranked if e.id in chosen]


def _notes(ds: Dataset, query: Query) -> list[str]:
    notes = [f"{d} is not in the device inventory." for d in query.unknown_devices]
    notes += [f"{t} is not in the incident dataset." for t in query.unknown_tickets]
    if query.carried_over:
        names = {v: k for k, v in ds.names_to_ids.items()}
        scope = ", ".join(names.get(d, d) for d in query.device_ids) or ", ".join(query.networks)
        notes.append(f"Interpreted as a follow-up about {scope}.")
    return notes


def build_context(ds: Dataset, query: Query, max_chars: int = 14_000) -> Context:
    notes = _notes(ds, query)
    found = [] if query.unresolvable else _gather(ds, query)
    if not found and not query.unresolvable:
        # A vague question gets the current lab overview rather than an empty context.
        found = _gather(ds, replace(query, intents=query.intents | {"alerts"}))
        if found:
            notes.append("Nothing matched the question directly, so this is an overview of current problems.")
    evidence = _fit(found, max_chars)
    unavailable = [f"{s.filename} ({s.label}): {'; '.join(s.issues)}" for s in ds.unavailable]
    context = Context(query, evidence, unavailable, notes)

    lines = ["UNAVAILABLE SOURCES: " + ("; ".join(unavailable) or "none")]
    lines += [f"NOTE: {n}" for n in context.notes]
    if query.networks:
        lines.append("SCOPE: " + ", ".join(query.networks))
    for kind, title in SECTIONS.items():
        if items := context.of_kind(kind):
            lines += ["", f"## {title}", *(e.render() for e in items)]
    if not evidence:
        lines += ["", "No matching evidence was found."]
    context.text = "\n".join(lines)
    return context
