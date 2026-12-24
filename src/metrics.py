"""SNMP metric filtering, ranking and trend summaries."""
from __future__ import annotations

import pandas as pd

from .evidence import Evidence

# Words in a question -> substrings of metric_name.
CONCEPTS = {
    "cpu": ["cpu"], "processor": ["cpu"],
    "memory": ["memory"], "ram": ["memory"],
    "bgp": ["bgp"], "peer": ["bgp"], "peering": ["bgp"],
    "route": ["route_table"], "routes": ["route_table"], "routing": ["route_table", "bgp"],
    "traffic": ["_bps", "throughput"], "bandwidth": ["_bps", "throughput"], "throughput": ["_bps", "throughput"],
    "interface": ["interface_"], "interfaces": ["interface_"], "crc": ["crc"],
    "packet": ["packet_drops"], "loss": ["packet_drops"], "drops": ["packet_drops"],
    "gtp": ["gtp"], "tunnel": ["gtp"], "tunnels": ["gtp"],
    "pod": ["pod"], "restart": ["pod_restart"], "restarts": ["pod_restart"],
    "reachable": ["reachable"], "unreachable": ["reachable"], "reachability": ["reachable"],
}


def metrics_for_terms(terms: list[str], available: list[str]) -> list[str]:
    """Names of available metrics the question is about."""
    needles = [n for term in terms for n in CONCEPTS.get(term, [])]
    # "interface traffic" means the bps counters, not every interface metric.
    if "_bps" in needles and "interface_" in needles:
        return [name for name in available if name.startswith("interface_") and name.endswith("_bps")]
    return [name for name in available if any(n in name for n in needles)]


def expected_status(value: float, warn: float, crit: float) -> str | None:
    """Status implied by the thresholds, or None when the row defines none (0/0)."""
    if pd.isna(value) or pd.isna(warn) or pd.isna(crit) or (warn == 0 and crit == 0):
        return None
    if warn > crit:  # lower is worse, e.g. bgp_session_count
        return "CRITICAL" if value <= crit else "WARNING" if value <= warn else "OK"
    return "CRITICAL" if value >= crit else "WARNING" if value >= warn else "OK"


def _fmt(value: float) -> str:
    return f"{value:.0f}" if float(value).is_integer() else f"{value:g}"


def filter_metrics(df: pd.DataFrame, query, networks_by_device: dict[str, str]) -> pd.DataFrame:
    """Rows inside the question's device, network and time scope."""
    if df.empty:
        return df
    if query.device_ids:
        df = df[df["device_id"].isin(query.device_ids)]
    elif query.networks:
        df = df[df["device_id"].map(networks_by_device).isin(query.networks)]
    if query.time_window:
        df = df[df["timestamp"].map(query.in_window).astype(bool)]
    return df


def retrieve_metrics(df: pd.DataFrame, query, networks_by_device: dict[str, str],
                     limit: int = 14) -> list[Evidence]:
    df = filter_metrics(df, query, networks_by_device)
    if df.empty:
        return []
    wanted = metrics_for_terms(query.terms, sorted(df["metric_name"].unique()))
    scoped = bool(query.device_ids or query.networks or query.time_window)
    rows = []
    for row in df.itertuples():
        status = str(row.status).upper()
        relevant = row.metric_name in wanted
        abnormal = status in ("WARNING", "CRITICAL")
        if not relevant and not (abnormal and (scoped or query.has("alerts"))):
            continue
        score = 3 * relevant + {"CRITICAL": 3, "WARNING": 1.5}.get(status, 0) + bool(query.device_ids)
        rows.append((score, row))
    rows.sort(key=lambda item: (-item[0], item[1].timestamp))
    evidence = [
        Evidence(
            f"SNMP-{r.row_no}", "metric", f"snmp_metrics.csv, line {r.row_no}",
            f"{r.timestamp:%Y-%m-%d %H:%M}Z {r.device_name} {r.metric_name}={_fmt(r.metric_value)} {r.unit}, "
            f"status={r.status}"
            + ("" if r.threshold_warn == r.threshold_crit == 0
               else f" (warn {_fmt(r.threshold_warn)}, crit {_fmt(r.threshold_crit)})"),
            score, (r.device_id,), networks_by_device.get(r.device_id))
        for score, r in rows[:limit]
    ]
    return evidence + _trends(df, wanted, scoped, networks_by_device)


def _trends(df, wanted, scoped, networks_by_device) -> list[Evidence]:
    """First / worst / last sample per series: a compact view of what the raw rows show."""
    out = []
    for (device_id, metric), group in df.groupby(["device_id", "metric_name"], sort=False):
        relevant = metric in wanted
        abnormal = group["status"].str.upper().isin(["WARNING", "CRITICAL"]).any()
        if len(group) < 2 or not (relevant or (scoped and abnormal)):
            continue
        group = group.sort_values("timestamp")
        first, last = group.iloc[0], group.iloc[-1]
        lower_is_worse = first["threshold_warn"] > first["threshold_crit"]
        worst = group.loc[group["metric_value"].idxmin() if lower_is_worse else group["metric_value"].idxmax()]
        point = lambda r: f"{_fmt(r['metric_value'])} at {r['timestamp']:%H:%M}Z"  # noqa: E731
        out.append(Evidence(
            f"TREND-{device_id}-{metric}", "trend",
            "computed from snmp_metrics.csv lines " + ", ".join(map(str, group["row_no"])),
            f"{first['device_name']} {metric} ({first['unit']}): first {point(first)}, "
            f"{'lowest' if lower_is_worse else 'peak'} {point(worst)}, last {point(last)}; {len(group)} samples",
            float(4 + 3 * relevant + 2 * abnormal), (device_id,), networks_by_device.get(device_id)))
    return out
