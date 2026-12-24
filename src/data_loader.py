"""Load and validate the five data sources. Source files are only ever read."""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .syslog import LogEntry, parse_syslog
from .topology import Topology

INVENTORY_COLUMNS = ["device_id", "device_name", "device_type", "vendor", "model", "software_version",
                     "ip_address", "location", "lab_network", "status", "last_seen", "uptime_hours"]
METRIC_COLUMNS = ["timestamp", "device_id", "device_name", "metric_name", "metric_value", "unit",
                  "threshold_warn", "threshold_crit", "status"]


@dataclass
class SourceStatus:
    filename: str
    label: str
    state: str = "missing"  # ok | partial | missing | invalid
    records: int = 0
    issues: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.state in ("ok", "partial")


@dataclass
class Dataset:
    inventory: pd.DataFrame
    metrics: pd.DataFrame
    topology: Topology
    incidents: list[dict]
    syslog: list[LogEntry]
    sources: list[SourceStatus]

    @property
    def unavailable(self) -> list[SourceStatus]:
        return [s for s in self.sources if not s.usable]

    @property
    def names_to_ids(self) -> dict[str, str]:
        return dict(zip(self.inventory["device_name"], self.inventory["device_id"]))

    @property
    def networks_by_device(self) -> dict[str, str]:
        return dict(zip(self.inventory["device_id"], self.inventory["lab_network"]))


def _read(path: Path, status: SourceStatus) -> str | None:
    if not path.is_file():
        status.issues.append("File not found")
        return None
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        status.state = "invalid"
        status.issues.append(f"Could not be read ({exc.__class__.__name__})")
        return None
    if not text.strip():
        status.state = "invalid"
        status.issues.append("File is empty")
        return None
    return text


def _finish(status: SourceStatus, records: int) -> None:
    status.records = records
    if not records:
        status.state = "invalid"
        status.issues.append("No valid records")
    else:
        status.state = "partial" if status.issues else "ok"


def _load_csv(path: Path, status: SourceStatus, columns: list[str]) -> pd.DataFrame:
    """Parse row by row so malformed rows are skipped and `row_no` stays the real file line."""
    empty = pd.DataFrame(columns=[*columns, "row_no"])
    text = _read(path, status)
    if text is None:
        return empty
    reader = csv.reader(io.StringIO(text))
    header = [h.strip() for h in next(reader)]
    missing = [c for c in columns if c not in header]
    if missing:
        status.state = "invalid"
        status.issues.append("Missing columns: " + ", ".join(missing))
        return empty
    rows, bad = [], []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            bad.append(reader.line_num)
            continue
        rows.append({**dict(zip(header, (c.strip() for c in cells))), "row_no": reader.line_num})
    if bad:
        status.issues.append(f"Skipped {len(bad)} malformed line(s): {', '.join(map(str, bad[:5]))}")
    return pd.DataFrame(rows, columns=[*header, "row_no"]) if rows else empty


def _load_inventory(path: Path, status: SourceStatus) -> pd.DataFrame:
    df = _load_csv(path, status, INVENTORY_COLUMNS)
    if status.state == "invalid" or not path.is_file():
        return df
    invalid = (df["device_id"] == "") | (df["device_name"] == "") | df["device_id"].duplicated()
    if invalid.any():
        status.issues.append(f"Skipped {int(invalid.sum())} row(s) with a blank or duplicate device ID or name")
    df = df[~invalid].reset_index(drop=True)
    _finish(status, len(df))
    return df


def _load_metrics(path: Path, status: SourceStatus) -> pd.DataFrame:
    df = _load_csv(path, status, METRIC_COLUMNS)
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True, format="ISO8601")
    for column in ("metric_value", "threshold_warn", "threshold_crit"):
        df[column] = pd.to_numeric(df[column], errors="coerce").astype(float)
    if status.state == "invalid" or not path.is_file():
        return df
    invalid = df["timestamp"].isna() | df["metric_value"].isna() | (df["device_id"] == "")
    if invalid.any():
        lines = ", ".join(map(str, df.loc[invalid, "row_no"].head(5)))
        status.issues.append(f"Skipped {int(invalid.sum())} row(s) with a bad timestamp, value or device: line {lines}")
    df = df[~invalid].reset_index(drop=True)
    df[["threshold_warn", "threshold_crit"]] = df[["threshold_warn", "threshold_crit"]].fillna(0)
    _finish(status, len(df))
    return df


def _load_json(path: Path, status: SourceStatus):
    text = _read(path, status)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        status.state = "invalid"
        status.issues.append(f"Invalid JSON at line {exc.lineno}")
        return None


def _load_topology(path: Path, status: SourceStatus) -> Topology:
    raw = _load_json(path, status)
    if raw is None:
        return Topology({})
    body = raw.get("topology") if isinstance(raw, dict) else None
    if not isinstance(body, dict) or not isinstance(body.get("nodes"), list) or not isinstance(body.get("links"), list):
        status.state = "invalid"
        status.issues.append("Expected topology.nodes and topology.links lists")
        return Topology({})
    nodes = [n for n in body["nodes"] if isinstance(n, dict)]
    links = [link for link in body["links"] if isinstance(link, dict)]
    topology = Topology({**raw, "topology": {"nodes": nodes, "links": links}})
    if dropped := len(body["links"]) - len(topology.links):
        status.issues.append(f"Skipped {dropped} link(s) that reference unknown nodes")
    _finish(status, len(topology.nodes))
    return topology


def _load_incidents(path: Path, status: SourceStatus) -> list[dict]:
    raw = _load_json(path, status)
    if raw is None:
        return []
    items = raw.get("incidents") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        status.state = "invalid"
        status.issues.append("Expected an 'incidents' list")
        return []
    valid = []
    for item in items:
        if not isinstance(item, dict) or not item.get("ticket_id"):
            continue
        item = dict(item)
        item["timeline"] = [t for t in item.get("timeline") or [] if isinstance(t, dict)]
        valid.append(item)
    if len(valid) < len(items):
        status.issues.append(f"Skipped {len(items) - len(valid)} incident(s) without a ticket_id")
    _finish(status, len(valid))
    return valid


def load_dataset(data_dir: Path) -> Dataset:
    data_dir = Path(data_dir)
    log = SourceStatus("router_syslog.log", "Syslog")
    inv = SourceStatus("device_inventory.csv", "Device inventory")
    met = SourceStatus("snmp_metrics.csv", "SNMP metrics")
    top = SourceStatus("network_topology.json", "Topology")
    inc = SourceStatus("incident_tickets.json", "Incident tickets")

    inventory = _load_inventory(data_dir / inv.filename, inv)
    metrics = _load_metrics(data_dir / met.filename, met)
    topology = _load_topology(data_dir / top.filename, top)
    incidents = _load_incidents(data_dir / inc.filename, inc)

    entries: list[LogEntry] = []
    text = _read(data_dir / log.filename, log)
    if text is not None:
        year = int(metrics["timestamp"].max().year) if len(metrics) else None
        entries = parse_syslog(text, dict(zip(inventory["device_name"], inventory["device_id"])), year)
        if undated := sum(e.timestamp is None for e in entries):
            log.issues.append(f"{undated} line(s) have no recognised timestamp")
        _finish(log, len(entries))
    return Dataset(inventory, metrics, topology, incidents, entries, [log, inv, met, top, inc])
