"""Device inventory lookup and software-version comparison."""
from __future__ import annotations

import pandas as pd

from .evidence import Evidence


def _describe(row) -> str:
    return (f"{row.device_name} ({row.device_id}): {row.device_type}, {row.vendor} {row.model}, "
            f"{row.software_version}, ip {row.ip_address}, {row.lab_network}, status={row.status}, "
            f"last_seen={row.last_seen}, uptime={row.uptime_hours}h")


def retrieve_devices(df: pd.DataFrame, query, limit: int = 8) -> list[Evidence]:
    if df.empty:
        return []
    scored = []
    for row in df.itertuples():
        named = row.device_id in query.device_ids
        in_scope = not query.networks or row.lab_network in query.networks
        unhealthy = str(row.status).upper() != "UP"
        if named:
            score = 8.0
        elif not in_scope:
            continue
        elif unhealthy and (query.has("alerts") or (query.networks and not query.device_ids)):
            score = 6.0
        elif query.networks and query.has("impact"):
            score = 2.0  # neighbours in the same network, for impact questions
        else:
            continue
        scored.append((score, row))
    scored.sort(key=lambda item: -item[0])
    return [
        Evidence(f"DEV-{r.device_id}", "device", f"device_inventory.csv, line {r.row_no}", _describe(r),
                 score, (r.device_id,), r.lab_network)
        for score, r in scored[:limit]
    ]


def version_mismatches(df: pd.DataFrame, query) -> list[Evidence]:
    """Same vendor and model running different software versions."""
    if df.empty:
        return []
    out = []
    for (vendor, model), group in df.groupby(["vendor", "model"], sort=False):
        if group["software_version"].nunique() < 2 or vendor == "Generic":
            continue
        if query.device_ids and not set(group["device_id"]) & set(query.device_ids):
            continue
        if query.networks and not set(group["lab_network"]) & set(query.networks):
            continue
        networks = sorted(group["lab_network"].unique())
        where = f"all in {networks[0]}" if len(networks) == 1 else "in different networks: " + ", ".join(networks)
        out.append(Evidence(
            f"VER-{'-'.join(group['device_id'])}", "derived",
            "computed from device_inventory.csv lines " + ", ".join(map(str, group["row_no"])),
            f"{vendor} {model} version difference ({where}): "
            + "; ".join(f"{r.device_name}={r.software_version}" for r in group.itertuples()),
            7.0 if len(networks) == 1 else 5.0, tuple(group["device_id"]),
            networks[0] if len(networks) == 1 else None))
    return out


def unhealthy_summary(df: pd.DataFrame, query) -> list[Evidence]:
    """One complete list of devices that are not UP, so none is dropped from an answer."""
    if df.empty:
        return []
    rows = df[df["status"].str.upper() != "UP"]
    if query.networks:
        rows = rows[rows["lab_network"].isin(query.networks)]
    if rows.empty:
        return []
    return [Evidence("NOT-UP", "derived", "computed from device_inventory.csv lines " + ", ".join(map(str, rows["row_no"])),
                     f"All {len(rows)} devices whose inventory status is not UP: "
                     + "; ".join(f"{r.device_name}={r.status} ({r.lab_network})" for r in rows.itertuples()),
                     9.0, tuple(rows["device_id"]), None)]
