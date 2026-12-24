import json

import pandas as pd

from src.data_loader import load_dataset
from src.data_quality import find_quality_issues
from src.metrics import expected_status
from src.syslog import parse_syslog


def state(ds, name):
    return next(s for s in ds.sources if s.filename == name)


def test_supplied_files_load_without_issues(ds):
    for name in ("device_inventory.csv", "snmp_metrics.csv", "network_topology.json", "incident_tickets.json"):
        assert state(ds, name).state == "ok", state(ds, name)


def test_empty_directory_is_survivable(tmp_path):
    ds = load_dataset(tmp_path)
    assert [s.state for s in ds.sources] == ["missing"] * 5
    assert find_quality_issues(ds) == []


def test_malformed_rows_are_skipped_and_line_numbers_stay_true(data_copy):
    path = data_copy / "snmp_metrics.csv"
    lines = path.read_text().splitlines()
    lines[2] = "broken,row"
    lines[3] = lines[3].replace("250000000", "abc")
    path.write_text("\n".join(lines))
    ds = load_dataset(data_copy)
    source = state(ds, "snmp_metrics.csv")
    assert source.state == "partial" and len(source.issues) == 2
    row = ds.metrics[ds.metrics["metric_name"] == "bgp_session_count"].iloc[0]
    assert lines[row["row_no"] - 1].split(",")[3] == "bgp_session_count"


def test_missing_column_invalidates_only_that_source(data_copy):
    path = data_copy / "device_inventory.csv"
    pd.read_csv(path).drop(columns="lab_network").to_csv(path, index=False)
    ds = load_dataset(data_copy)
    assert state(ds, "device_inventory.csv").state == "invalid"
    assert state(ds, "snmp_metrics.csv").state == "ok"


def test_bad_json_and_bad_records(data_copy):
    (data_copy / "network_topology.json").write_text("{oops")
    (data_copy / "incident_tickets.json").write_text(json.dumps({"incidents": [{"title": "no id"}, "text"]}))
    ds = load_dataset(data_copy)
    assert state(ds, "network_topology.json").state == "invalid"
    assert state(ds, "incident_tickets.json").state == "invalid"
    assert ds.topology.nodes == {} and ds.incidents == []


def test_threshold_direction():
    assert expected_status(92, 75, 90) == "CRITICAL"
    assert expected_status(82, 75, 90) == "WARNING"
    assert expected_status(2, 2, 1) == "WARNING"  # fewer BGP sessions is worse
    assert expected_status(3, 2, 1) == "OK"
    assert expected_status(5, 0, 0) is None


def test_quality_checks_find_the_known_contradictions(ds):
    text = "\n".join(e.text for e in find_quality_issues(ds))
    assert "cpu_utilization=82" in text and "imply WARNING" in text
    assert "10.0.0.3" in text
    assert "INC-2024-0228-003" in text
    assert "LB-LAB-02 was last seen at 06:45Z" in text


SYSLOG = """\
<187>Mar 15 08:15:02 ROUTER-LAB-01 %BGP-3-NOTIFICATION: sent to neighbor
2024-03-15T08:15:01Z ROUTER-LAB-01 CRITICAL interface GE0/2 down
Mar 15 2024 08:16:00 SW-LAB-01 %SYS-5-CONFIG_I: configured

free text without a timestamp
"""


def test_syslog_formats():
    a, b, c, d = parse_syslog(SYSLOG, {"ROUTER-LAB-01": "D001", "SW-LAB-01": "D003"}, 2024)
    assert (a.device_id, a.severity, f"{a.timestamp:%Y-%m-%d %H:%M}") == ("D001", 3, "2024-03-15 08:15")
    assert b.severity_name == "CRITICAL"
    assert (c.device_id, c.severity) == ("D003", 5)
    assert (d.line_no, d.timestamp, d.severity) == (5, None, None)


def test_syslog_is_retrieved_once_present(data_copy, offline):
    from src.pipeline import answer_question
    (data_copy / "router_syslog.log").write_text(SYSLOG)
    outcome = answer_question("Summarise critical syslog events", load_dataset(data_copy), offline)
    ids = {e.id for e in outcome.context.of_kind("syslog")}
    assert {"LOG-1", "LOG-2"} <= ids and "LOG-5" not in ids
    assert outcome.context.unavailable == []
