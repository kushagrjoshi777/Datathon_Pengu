"""Syslog parsing and retrieval.

router_syslog.log was not supplied with the project, so its exact layout is unknown. The
parser accepts ISO-8601 and RFC 3164 timestamps and Cisco %FACILITY-SEV-MNEMONIC tags, and
always keeps the raw line: a line it cannot fully parse is still searchable and citable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .evidence import Evidence, keyword_scores

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
BSD_RE = re.compile(r"\b([A-Z][a-z]{2})\s+(\d{1,2})\s+(?:(\d{4})\s+)?(\d{2}:\d{2}:\d{2})")
CISCO_RE = re.compile(r"%([A-Z0-9_]+(?:-[A-Z0-9_]+)*)-([0-7])-([A-Z0-9_]+)")
PRI_RE = re.compile(r"^<(\d{1,3})>")
SEVERITY_NAMES = ["EMERGENCY", "ALERT", "CRITICAL", "ERROR", "WARNING", "NOTICE", "INFO", "DEBUG"]
SEVERITY_WORDS = [
    (0, r"EMERG(?:ENCY)?"), (1, r"ALERT"), (2, r"CRIT(?:ICAL)?"), (3, r"ERR(?:OR)?"),
    (4, r"WARN(?:ING)?"), (5, r"NOTICE"), (6, r"INFO(?:RMATIONAL)?"), (7, r"DEBUG"),
]


@dataclass
class LogEntry:
    line_no: int
    raw: str
    timestamp: datetime | None
    severity: int | None
    device_id: str | None

    @property
    def severity_name(self) -> str:
        return "UNKNOWN" if self.severity is None else SEVERITY_NAMES[self.severity]


def _timestamp(line: str, default_year: int | None) -> datetime | None:
    try:
        if m := ISO_RE.search(line):
            ts = datetime.fromisoformat(m.group().replace("Z", "+00:00"))
            return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        if m := BSD_RE.search(line):
            month, day, year, clock = m.groups()
            year = year or default_year  # RFC 3164 carries no year
            if year:
                ts = datetime.strptime(f"{year} {month} {day} {clock}", "%Y %b %d %H:%M:%S")
                return ts.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    return None


def _severity(line: str) -> int | None:
    if m := CISCO_RE.search(line):
        return int(m.group(2))
    if (m := PRI_RE.match(line)) and int(m.group(1)) <= 191:
        return int(m.group(1)) % 8
    for level, word in SEVERITY_WORDS:
        if re.search(rf"\b{word}\b", line):
            return level
    return None


def parse_syslog(text: str, names_to_ids: dict[str, str], default_year: int | None = None) -> list[LogEntry]:
    entries = []
    for number, raw in enumerate(text.splitlines(), start=1):
        raw = raw.strip()
        if not raw:
            continue
        # The first device named on a line is taken as the one that logged it.
        found = [(m.start(), did) for name, did in names_to_ids.items()
                 if (m := re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", raw, re.I))]
        entries.append(LogEntry(number, raw, _timestamp(raw, default_year), _severity(raw),
                                min(found)[1] if found else None))
    return entries


def retrieve_syslog(entries: list[LogEntry], query, networks_by_device: dict[str, str],
                    limit: int = 12) -> list[Evidence]:
    scored = []
    for entry, keyword in zip(entries, keyword_scores(query.terms, [e.raw for e in entries])):
        network = networks_by_device.get(entry.device_id or "")
        if query.networks and network and network not in query.networks:
            continue
        on_device = entry.device_id in query.device_ids
        if query.device_ids and entry.device_id and not on_device and not keyword:
            continue
        in_window = query.in_window(entry.timestamp)
        if query.time_window and entry.timestamp and not in_window:
            continue
        severe = entry.severity is not None and entry.severity <= 3
        wants_all = query.has("syslog") or query.has("alerts")
        if not (keyword or on_device or (wants_all and severe) or (query.time_window and in_window)):
            continue
        score = keyword + 3 * on_device + (2 if severe else 0) + (2 if query.time_window and in_window else 0)
        if wants_all and entry.severity is not None:
            score += (7 - entry.severity) * 0.5
        scored.append((score, entry, network))
    scored.sort(key=lambda item: (-item[0], item[1].line_no))
    return [
        Evidence(f"LOG-{e.line_no}", "syslog", f"router_syslog.log, line {e.line_no}",
                 f"severity={e.severity_name} | {e.raw[:400]}", score,
                 (e.device_id,) if e.device_id else (), network)
        for score, e, network in scored[:limit]
    ]
