"""Telemetry charts, drawn only from snmp_metrics.csv samples."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import plotly.graph_objects as go

from .data_loader import Dataset
from .metrics import filter_metrics, metrics_for_terms
from .query_analysis import Query

SURFACE, INK, MUTED, GRID = "#111a2e", "#e6ebf5", "#9fb0cc", "#24304a"
# Fixed order, checked for colour-vision deficiency and contrast against SURFACE.
SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
UNIT_LABELS = {"percent": "%", "bps": "bits per second", "pps": "packets per second", "boolean": "0 = down, 1 = up"}


@dataclass
class Chart:
    figure: go.Figure
    table: pd.DataFrame
    title: str
    note: str


def _label(metric: str) -> str:
    return metric.replace("_", " ").replace("cpu", "CPU").replace("bgp", "BGP").replace("crc", "CRC")


def build_charts(ds: Dataset, query: Query) -> list[Chart]:
    """One chart per unit, so two different scales never share an axis."""
    df = filter_metrics(ds.metrics, query, ds.networks_by_device)
    if df.empty or query.unresolvable:
        return []
    available = list(df["metric_name"].unique())
    wanted = metrics_for_terms(query.terms, available)
    if not wanted:
        if metrics_for_terms(query.terms, list(ds.metrics["metric_name"].unique())):
            return []  # the metric exists, but not for this scope: do not substitute another
        wanted = [m for m in ("cpu_utilization", "memory_utilization") if m in available]
    df = df[df["metric_name"].isin(wanted)]
    return [_chart(ds, unit, group.sort_values("timestamp")) for unit, group in df.groupby("unit", sort=False)]


def _chart(ds: Dataset, unit: str, df: pd.DataFrame) -> Chart:
    devices, metrics = list(df["device_name"].unique()), list(df["metric_name"].unique())
    # A colour belongs to a device (or a metric) and stays the same whatever else is shown.
    device_slots = {d: n for n, d in enumerate(ds.metrics["device_name"].unique())}
    unit_metrics = {m: n for n, m in enumerate(ds.metrics.loc[ds.metrics["unit"] == unit, "metric_name"].unique())}
    fig = go.Figure()
    groups = list(df.groupby(["device_name", "metric_name"], sort=False))[:len(SERIES)]
    for position, ((device, metric), rows) in enumerate(groups):
        if len(metrics) == 1:
            name, slot = device, device_slots[device]
        elif len(devices) == 1:
            name, slot = _label(metric), unit_metrics[metric]
        else:
            name, slot = f"{device} {_label(metric)}", position
        fig.add_trace(go.Scatter(
            x=rows["timestamp"], y=rows["metric_value"], name=name, mode="lines+markers",
            line=dict(color=SERIES[slot % len(SERIES)], width=2),
            marker=dict(size=9, line=dict(color=SURFACE, width=2)),
            customdata=rows[["status", "row_no"]],
            hovertemplate="%{y:,} · %{customdata[0]} · line %{customdata[1]}<extra>" + name + "</extra>"))
    if len(metrics) == 1:
        thresholds = df[["threshold_warn", "threshold_crit"]].drop_duplicates()
        if len(thresholds) == 1 and thresholds.iloc[0].any():
            for word, value in zip(("Warning", "Critical"), thresholds.iloc[0]):
                fig.add_hline(y=value, line=dict(color=MUTED, width=1.5, dash="6px,4px"), layer="below",
                              annotation=dict(text=f"{word} {value:,.0f}", font=dict(color=MUTED, size=11)),
                              annotation_position="top left")
    title = (_label(metrics[0]) if len(metrics) == 1 else "Telemetry").capitalize() if metrics[0][:3] != "cpu" \
        or len(metrics) > 1 else "CPU utilization"
    if len(devices) == 1:
        title += f", {devices[0]}"
    fig.update_layout(
        paper_bgcolor=SURFACE, plot_bgcolor=SURFACE, font=dict(color=INK, size=13), height=360,
        margin=dict(l=16, r=24, t=24, b=16), hovermode="x unified", showlegend=len(groups) > 1,
        hoverlabel=dict(bgcolor="#1a2640", font=dict(color=INK)),
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, font=dict(color=INK)))
    start, end = df["timestamp"].min(), df["timestamp"].max()
    pad = max((end - start) * 0.04, pd.Timedelta(minutes=2))
    fig.update_xaxes(title=dict(text="Time (UTC)", font=dict(size=12), standoff=10), automargin=True, tickformat="%H:%M", range=[start - pad, end + pad],
                     gridcolor=GRID, linecolor=GRID, color=MUTED)
    fig.update_yaxes(title=dict(text=UNIT_LABELS.get(unit, unit), font=dict(size=12), standoff=10), automargin=True, gridcolor=GRID, zeroline=False, color=MUTED,
                     tickformat="~s" if unit == "bps" else None,
                     range=[0, 100] if unit == "percent" else None,
                     rangemode="tozero")
    counts = df.groupby(["device_name", "metric_name"]).size()
    note = f"{len(df)} SNMP samples from snmp_metrics.csv, {start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC."
    if sparse := [f"{d} {_label(m)} ({n})" for (d, m), n in counts.items() if n < 3]:
        note += " Too few samples to show a trend: " + ", ".join(sparse) + "."
    table = df[["timestamp", "device_name", "metric_name", "metric_value", "unit",
                "threshold_warn", "threshold_crit", "status", "row_no"]].rename(columns={"row_no": "file line"})
    return Chart(fig, table, title, note)
