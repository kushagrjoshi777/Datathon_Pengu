"""Cross-source consistency checks.

These surface contradictions in the supplied data so that neither the model nor the engineer
mistakes them for facts. Nothing is corrected: the original values are left as they are.
"""
from __future__ import annotations

import ipaddress
import re

import pandas as pd

from .data_loader import Dataset
from .evidence import Evidence
from .incidents import event_time
from .metrics import expected_status

IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
LOST_RE = re.compile(r"unreachable|stopped responding|not responding", re.I)
LAST_SEEN_TOLERANCE = pd.Timedelta(minutes=10)


def find_quality_issues(ds: Dataset) -> list[Evidence]:
    found: list[tuple[str, str, tuple[str, ...], str | None]] = []
    for check in (_status_labels, _unknown_peers, _missing_references, _last_seen_conflicts,
                  _address_overlaps, _platform_labels, _topology_coverage):
        found.extend(check(ds))
    return [Evidence(f"DQ-{n}", "quality", source, text, 4.5, devices, network)
            for n, (source, text, devices, network) in enumerate(found, start=1)]


def _status_labels(ds: Dataset):
    networks = ds.networks_by_device
    for r in ds.metrics.itertuples():
        expected = expected_status(r.metric_value, r.threshold_warn, r.threshold_crit)
        if expected and expected != str(r.status).upper():
            yield (f"snmp_metrics.csv, line {r.row_no}",
                   f"{r.device_name} {r.metric_name}={r.metric_value:g} at {r.timestamp:%H:%M}Z is labelled "
                   f"{r.status}, but its thresholds (warn {r.threshold_warn:g}, crit {r.threshold_crit:g}) imply {expected}.",
                   (r.device_id,), networks.get(r.device_id))


def _unknown_peers(ds: Dataset):
    bgp = (ds.topology.raw.get("routing_protocols") or {}).get("bgp") or {}
    peers = {p.get("peer_ip") for p in bgp.get("peers") or []}
    if not peers:
        return
    known = peers | set(ds.inventory["ip_address"])
    for inc in ds.incidents:
        if inc.get("affected_network") != ds.topology.network:
            continue
        for step in inc["timeline"]:
            event = str(step.get("event", ""))
            for ip in IP_RE.findall(event):
                if "bgp" in event.lower() and ip not in known:
                    yield (f"incident_tickets.json, {inc['ticket_id']} vs network_topology.json",
                           f"The ticket names BGP peer {ip}, which is neither a configured peer "
                           f"({', '.join(sorted(peers))}) nor an inventory address. The failed peer cannot be identified.",
                           tuple(inc.get("affected_devices") or []), inc.get("affected_network"))


def _missing_references(ds: Dataset):
    known = {i["ticket_id"] for i in ds.incidents}
    for inc in ds.incidents:
        absent = [r for r in inc.get("previous_similar_incidents") or [] if r not in known]
        if absent:
            yield (f"incident_tickets.json, {inc['ticket_id']}",
                   f"{inc['ticket_id']} lists {', '.join(absent)} as similar, but the dataset has no record of them. "
                   "Recurrence is indicated; past causes and fixes are unknown.",
                   tuple(inc.get("affected_devices") or []), inc.get("affected_network"))


def _last_seen_conflicts(ds: Dataset):
    devices = {r.device_name: r for r in ds.inventory.itertuples()}
    for inc in ds.incidents:
        for step in inc["timeline"]:
            event = str(step.get("event", ""))
            if not LOST_RE.search(event):
                continue
            for name, row in devices.items():
                if not event.startswith(name):
                    continue
                seen, reported = pd.to_datetime(row.last_seen, errors="coerce", utc=True), event_time(step, inc)
                if pd.notna(seen) and pd.notna(reported) and reported - seen > LAST_SEEN_TOLERANCE:
                    yield (f"device_inventory.csv, line {row.row_no} vs {inc['ticket_id']}",
                           f"{name} was last seen at {seen:%H:%M}Z, but the ticket records it as lost at "
                           f"{reported:%H:%M}Z ('{event}'). It may have failed earlier than the ticket suggests.",
                           (row.device_id,), row.lab_network)


def _address_overlaps(ds: Dataset):
    for vlan in ds.topology.raw.get("vlans") or []:
        try:
            gateway = str(ipaddress.ip_address(vlan.get("gateway")))
        except ValueError:
            continue
        for r in ds.inventory.itertuples():
            if r.ip_address == gateway and r.lab_network != ds.topology.network:
                yield (f"device_inventory.csv, line {r.row_no} vs network_topology.json",
                       f"{r.device_name} ({r.lab_network}) has address {r.ip_address}, which is also the VLAN "
                       f"{vlan.get('id')} gateway in {ds.topology.network}. This matters only if the networks share routing.",
                       (r.device_id,), r.lab_network)


def _platform_labels(ds: Dataset):
    # General vendor knowledge rather than dataset content, and worded that way.
    for r in ds.inventory.itertuples():
        if "ASR 9000" in r.model and "IOS-XE" in r.software_version:
            yield (f"device_inventory.csv, line {r.row_no}",
                   f"{r.device_name} is listed as {r.model} running {r.software_version}. ASR 9000 normally runs IOS XR "
                   "(general vendor knowledge), so confirm the platform with 'show version' before using "
                   "version-specific commands.", (r.device_id,), r.lab_network)


def _topology_coverage(ds: Dataset):
    if not ds.topology.network:
        return
    for network in sorted(set(ds.inventory["lab_network"]) - {ds.topology.network}):
        ids = tuple(ds.inventory.loc[ds.inventory["lab_network"] == network, "device_id"])
        yield ("network_topology.json",
               f"The topology file covers {ds.topology.network} only. No links are known for {network}, "
               "so dependencies and downstream impact there cannot be computed.", ids, network)
