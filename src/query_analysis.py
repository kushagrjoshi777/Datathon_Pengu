"""Turn a question into a scope: devices, networks, tickets, time window and intents."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace

from .data_loader import Dataset
from .evidence import query_terms

INTENTS = {
    "history": r"\bbefore\b|previous|histor|similar|recur|\bpast\b|\bagain\b",
    "impact": r"impact|affect|offline|blast|downstream|depend|outage|go(?:es|ing)? down|blocked|fails?\b",
    "alerts": r"alert|alarm|critical|unhealthy",
    "versions": r"version|mismatch|configuration|firmware",
    "topology": r"topolog|connect|neighbou?r|\blinks?\b|\bvlans?\b|\bpath",
    "syslog": r"syslog|\blogs?\b",
    "commands": r"\bcommands?\b|\bcli\b",
    "chart": r"\bplot|\bchart\b(?!\s+(?:version|upgrade))|\bgraph|visuali[sz]|over time"
             r"|\bcompare\b.*\b(?:cpu|memory|traffic|throughput|utili[sz]ation)\b",
    "explain": r"\bwhy\b|explain|cause|correlat|diagnos|recommend|impact|analy[sz]e",
}
FOLLOW_UP_RE = re.compile(r"\b(this|it|its|again|before|previously|same)\b", re.I)
AMBIGUOUS_ALIASES = {"packet", "server", "mgmt", "sim", "lab", "router", "5g"}
TIME = r"([01]?\d|2[0-3]):([0-5]\d)"
RANGE_RE = re.compile(rf"\b{TIME}\s*(?:-|to|and|until|–)\s*{TIME}\b", re.I)
POINT_RE = re.compile(rf"\b{TIME}\b")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
POINT_MARGIN_MIN = 10


@dataclass
class Query:
    text: str
    terms: list[str] = field(default_factory=list)
    intents: set[str] = field(default_factory=set)
    device_ids: tuple[str, ...] = ()
    networks: tuple[str, ...] = ()
    ticket_ids: tuple[str, ...] = ()
    severities: tuple[str, ...] = ()
    time_window: tuple[int, int] | None = None  # minutes since midnight UTC, inclusive
    date: str | None = None
    unknown_devices: tuple[str, ...] = ()
    unknown_tickets: tuple[str, ...] = ()
    carried_over: bool = False  # scope came from the previous question

    def has(self, intent: str) -> bool:
        return intent in self.intents

    def in_window(self, ts) -> bool:
        if ts is None or not self.time_window:
            return False
        if self.date and f"{ts:%Y-%m-%d}" != self.date:
            return False
        low, high = self.time_window
        return low <= ts.hour * 60 + ts.minute <= high

    @property
    def chart_only(self) -> bool:
        return self.has("chart") and not self.has("explain")

    @property
    def unresolvable(self) -> bool:
        """The question is only about things the dataset does not contain."""
        return bool(self.unknown_devices or self.unknown_tickets) and not (self.device_ids or self.ticket_ids)


def _normalise(text: str) -> str:
    """'ROUTER-LAB-01', 'router lab 1' and 'Router_Lab_01' all become 'router lab 1'."""
    return " ".join(t.lstrip("0") or "0" for t in re.findall(r"[a-z]+\d*[a-z]*|\d+[a-z]*", text.lower()))


def _find_devices(text: str, ds: Dataset) -> list[str]:
    padded = f" {_normalise(text)} "
    names = {name: f" {_normalise(name)} " for name in ds.names_to_ids}
    token_use = Counter(t for norm in names.values() for t in set(norm.split()))
    hits = []
    for row in ds.inventory.itertuples():
        aliases = [t for t in names[row.device_name].split()
                   if token_use[t] == 1 and t.isalpha() and len(t) > 2 and t not in AMBIGUOUS_ALIASES]
        if (names[row.device_name] in padded
                or re.search(rf"\b{re.escape(row.device_id)}\b", text, re.I)
                or re.search(rf"(?<![\d.]){re.escape(row.ip_address)}(?![\d.]*\d)", text)
                or any(f" {alias} " in padded for alias in aliases)):
            hits.append(row.device_id)
    return hits


def _find_vendor_devices(text: str, ds: Dataset) -> list[str]:
    """'Recommend Cisco commands' names a vendor, which is enough to pick devices."""
    return [r.device_id for r in ds.inventory.itertuples()
            if r.vendor.lower() != "generic" and re.search(rf"\b{re.escape(r.vendor)}\b", text, re.I)]


def _find_unknown_devices(text: str, ds: Dataset) -> list[str]:
    known = {_normalise(n) for n in ds.names_to_ids}
    prefixes = {re.sub(r"-\d+$", "", n).lower() for n in ds.names_to_ids}
    unknown = []
    for m in re.finditer(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-\d{1,3}\b", text):
        token = m.group()
        prefix = re.sub(r"-\d+$", "", token).lower()
        if token.upper().startswith("INC-") or _normalise(token) in known:
            continue
        if prefix in prefixes or prefix.count("-") >= 1 and token.upper() == token and not token[0].isdigit():
            unknown.append(token)
    return unknown


def _find_networks(text: str, ds: Dataset) -> list[str]:
    hits = []
    for network in sorted(set(ds.inventory["lab_network"])):
        short = network.split("-")[-1]
        pattern = rf"\b{re.escape(network)}\b"
        if short.isalpha() and short.lower() not in AMBIGUOUS_ALIASES:
            pattern += rf"|\b{short}\b"
        else:
            pattern += rf"|\b{re.escape(short)}\s+(?:network|lab|core)\b"
        if re.search(pattern, text, re.I):
            hits.append(network)
    return hits


def _time_window(text: str) -> tuple[int, int] | None:
    if m := RANGE_RE.search(text):
        h1, m1, h2, m2 = map(int, m.groups())
        low, high = sorted((h1 * 60 + m1, h2 * 60 + m2))
        return low, high
    if m := POINT_RE.search(text):
        point = int(m.group(1)) * 60 + int(m.group(2))
        return max(0, point - POINT_MARGIN_MIN), min(1439, point + POINT_MARGIN_MIN)
    return None


def analyse_query(text: str, ds: Dataset, previous: Query | None = None) -> Query:
    incidents = {i["ticket_id"]: i for i in ds.incidents}
    referenced = {r for i in ds.incidents for r in i.get("previous_similar_incidents") or []}
    mentioned = list(dict.fromkeys(t.upper() for t in re.findall(r"\bINC-[\d-]*\d", text, re.I)))
    tickets = [t for t in mentioned if t in incidents]
    # A ticket that is only referenced leads to the ticket that references it.
    tickets += [i for i, inc in incidents.items() if i not in tickets
                and set(mentioned) & set(inc.get("previous_similar_incidents") or [])]

    networks_by_device = ds.networks_by_device
    devices = _find_devices(text, ds)
    networks = _find_networks(text, ds)
    if not devices and not tickets and not networks:
        devices = _find_vendor_devices(text, ds)
    if not devices:
        for ticket in tickets:
            devices += [d for d in incidents[ticket].get("affected_devices") or [] if d not in devices]
    networks = list(dict.fromkeys(networks + [networks_by_device[d] for d in devices if d in networks_by_device]))

    date = DATE_RE.search(text)
    query = Query(
        text=text,
        terms=query_terms(text),
        intents={name for name, pattern in INTENTS.items() if re.search(pattern, text, re.I)},
        device_ids=tuple(devices), networks=tuple(networks), ticket_ids=tuple(tickets),
        severities=tuple(sorted({s.upper() for s in re.findall(r"\bP[1-5]\b", text, re.I)})),
        time_window=_time_window(text), date=date.group() if date else None,
        unknown_devices=tuple(_find_unknown_devices(text, ds)),
        unknown_tickets=tuple(t for t in mentioned if t not in incidents and t not in referenced),
    )
    explicit = (query.device_ids or query.networks or query.ticket_ids or query.severities
                or query.unknown_devices or query.unknown_tickets)
    if previous and not explicit and FOLLOW_UP_RE.search(text) and (previous.device_ids or previous.networks):
        query = replace(query, device_ids=previous.device_ids, networks=previous.networks,
                        ticket_ids=previous.ticket_ids, carried_over=True,
                        terms=list(dict.fromkeys(query.terms + previous.terms)))
    return query
