"""Check a generated answer against the evidence it was given.

This catches invented identifiers and values. It cannot judge whether the reasoning is right,
so a clean result means "nothing unsupported was detected", not "correct".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .context_builder import Context
from .data_loader import Dataset
from .response import Analysis

TICKET_RE = re.compile(r"\bINC-[\d-]*\d")
DEVICE_RE = re.compile(r"\b(?!INC-|NET-)(?=[A-Z0-9-]*[A-Z])[A-Z0-9]+(?:-[A-Z0-9]+)*-\d{2,3}\b")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
CLOCK_RE = re.compile(r"(?<!\d)([01]\d|2[0-3]):([0-5]\d)\b")
PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|percent\b)")
INTERFACE_RE = re.compile(r"\b(?:GE|Gi|Te|GigabitEthernet|TenGigE)\s?\d+(?:/\d+)+", re.I)
SNMP_INTERFACE_RE = re.compile(r"\binterface_([A-Za-z]+)(\d)(\d)_")  # interface_GE02_status is GE0/2
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
RESOLVED_RE = re.compile(r"\b(?:is|was|been|are|now|fully)\s+(?:now\s+|fully\s+)?(?:resolved|fixed)\b", re.I)
STATE_CHANGE_RE = re.compile(
    r"\b(?:reload|reboot|restart|reset|clear|shutdown|shut|no shut|erase|delete|format|rollback|roll back|"
    r"upgrade|downgrade|configure|conf t|write|commit|failover|power.?cycle|replace|uninstall|apply|"
    r"scale|patch|debug|kill|disable|enable)\b", re.I)


@dataclass
class Validation:
    unknown_citations: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)  # values not found in the evidence
    cross_network: list[str] = field(default_factory=list)
    uncited: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checked_citations: int = 0

    @property
    def passed(self) -> bool:
        return not (self.unknown_citations or self.unsupported or self.cross_network or self.uncited or self.warnings)

    def problems(self) -> list[str]:
        return (
            [f"Cited record does not exist: {c}" for c in self.unknown_citations]
            + [f"Not found in the retrieved evidence: {u}" for u in self.unsupported]
            + [f"Belongs to a different network: {c}" for c in self.cross_network]
            + [f"No valid citation: {u}" for u in self.uncited] + self.warnings)


def _clean(ids: list[str], known: dict, bad: list[str], missing_sources: list[str]) -> list[str]:
    kept = []
    for raw in ids:
        cid = raw.strip().strip("[]")
        if cid in known:
            kept.append(cid)
        elif any(name in cid for name in missing_sources):
            continue  # refers to a source we reported as unavailable, which is true but is not a record
        elif cid not in bad:
            bad.append(cid)
    return list(dict.fromkeys(kept))


def validate_analysis(analysis: Analysis, context: Context, ds: Dataset) -> tuple[Analysis, Validation]:
    """Return a copy with invalid citations removed and approval flags enforced, plus the findings."""
    a = analysis.model_copy(deep=True)
    v = Validation()
    known = context.citable
    missing = ["UNAVAILABLE SOURCES", *(s.filename for s in ds.unavailable)]

    a.root_cause_citations = _clean(a.root_cause_citations, known, v.unknown_citations, missing)
    a.impact.citations = _clean(a.impact.citations, known, v.unknown_citations, missing)
    for finding in [*a.evidence, *a.historical_correlation]:
        finding.citations = _clean(finding.citations, known, v.unknown_citations, missing)
    for finding in a.evidence:
        if not finding.citations and not any(name in finding.statement for name in missing[1:]):
            v.uncited.append(finding.statement[:120])
    if a.root_cause_status in ("supported", "hypothesis") and not a.root_cause_citations:
        v.uncited.append("Root cause")
    v.checked_citations = len(a.root_cause_citations) + len(a.impact.citations) + sum(
        len(f.citations) for f in [*a.evidence, *a.historical_correlation])

    claims = " \n ".join([a.summary, a.root_cause, a.confidence_rationale, a.impact.severity, a.impact.description,
                          *a.impact.affected_devices, *(f.statement for f in a.evidence),
                          *(f.statement for f in a.historical_correlation)])
    actions = " \n ".join(f"{x.step} {x.command}" for x in a.actions)
    corpus = f"{context.text}\n{context.query.text}"
    corpus_upper = corpus.upper()
    everything = f"{claims}\n{actions}"

    networks = {name: ds.networks_by_device.get(did) for name, did in ds.names_to_ids.items()}
    for token in sorted(set(DEVICE_RE.findall(everything))):
        if token in networks and context.query.networks and networks[token] not in context.query.networks:
            v.cross_network.append(f"{token} ({networks[token]})")
        elif token not in corpus_upper and token not in known:
            v.unsupported.append(f"device {token}")
    for label, pattern in (("ticket", TICKET_RE), ("address", IP_RE)):
        for token in sorted(set(pattern.findall(everything))):
            if token.upper() not in corpus_upper:
                v.unsupported.append(f"{label} {token}")
    ports = {_port(p) for p in INTERFACE_RE.findall(corpus)}
    ports |= {_port(f"{kind}{a}/{b}") for kind, a, b in SNMP_INTERFACE_RE.findall(corpus)}
    v.unsupported += [f"interface {p}" for p in sorted(set(INTERFACE_RE.findall(everything))) if _port(p) not in ports]
    clocks = {m.group() for m in CLOCK_RE.finditer(corpus)}
    v.unsupported += [f"time {t}" for t in sorted({m.group() for m in CLOCK_RE.finditer(claims)} - clocks)]
    numbers = {float(n) for n in NUMBER_RE.findall(corpus)}
    v.unsupported += [f"value {p}%" for p in sorted(set(PERCENT_RE.findall(claims))) if float(p) not in numbers]

    if RESOLVED_RE.search(claims) and not any(
            str(i.get("status", "")).upper() in ("RESOLVED", "CLOSED") for i in ds.incidents if i["ticket_id"] in known):
        v.warnings.append("The answer says something is resolved or fixed, but no retrieved ticket has that status.")
    for action in a.actions:
        if not action.requires_approval and (action.kind == "remediation" or _changes_state(action)):
            action.requires_approval = True
    return a, v


def _port(name: str) -> str:
    """GE0/2, Gi0/2 and GigabitEthernet0/2 are the same port."""
    return re.sub(r"^(?:GigabitEthernet|GE|Gi)\s?", "GE", name.strip(), flags=re.I).upper()


def _changes_state(action) -> bool:
    command = action.command.strip().lower()
    if command:
        # "show reload cause" and similar are read-only despite the keyword.
        read_only = re.match(r"(?:show|ping|traceroute|display|dig|nslookup|kubectl (?:-n \S+ )?(?:get|describe|logs|top)|"
                             r"helm (?:history|status|get|list|diff))\b", command)
        chained = re.search(r"[;&\n]", command)
        return bool(chained) or not read_only
    return bool(STATE_CHANGE_RE.search(action.step))
