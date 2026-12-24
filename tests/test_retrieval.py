import pytest

from evaluation.run_evaluation import load_benchmark
from src.charts import build_charts
from src.context_builder import build_context
from src.query_analysis import analyse_query


def context(ds, text, previous=None, **kwargs):
    return build_context(ds, analyse_query(text, ds, previous), **kwargs)


def ids(ctx):
    return {e.id for e in ctx.evidence}


@pytest.mark.parametrize("text", ["ROUTER-LAB-01 status", "is router lab 1 ok", "check D001", "what is 10.0.0.1"])
def test_device_name_variants(ds, text):
    assert analyse_query(text, ds).device_ids == ("D001",)


def test_alias_and_network_names(ds):
    assert analyse_query("why is the UPF crashing", ds).device_ids == ("D011",)
    assert analyse_query("what is wrong in beta", ds).networks == ("NET-LAB-BETA",)
    assert analyse_query("packet loss on the network", ds).device_ids == ()


def test_vendor_question_selects_its_devices_once(ds):
    query = analyse_query("Recommend relevant Cisco diagnostic commands", ds)
    assert query.device_ids == ("D001", "D002") and query.networks == ("NET-LAB-ALPHA",)


def test_time_windows(ds):
    assert analyse_query("what happened at 08:15", ds).time_window == (485, 505)
    assert analyse_query("between 08:10 and 08:20", ds).time_window == (490, 500)


@pytest.mark.parametrize("case", load_benchmark(), ids=lambda c: c["id"])
def test_benchmark_evidence_is_retrieved(ds, case):
    previous = analyse_query(case["follows"], ds) if case.get("follows") else None
    assert set(case["expected_evidence"]) <= ids(context(ds, case["question"], previous))


def test_history_question_without_context_is_not_empty(ds):
    ctx = context(ds, "Has this happened before?")
    assert {"INC-2024-0315-001", "INC-2024-0228-003"} <= ids(ctx)


def test_follow_up_keeps_scope_and_new_subject_drops_it(ds):
    first = analyse_query("Why did BGP drop on ROUTER-LAB-01?", ds)
    assert analyse_query("Has this happened before?", ds, first).device_ids == ("D001",)
    assert analyse_query("Is this affecting SW-LAB-02?", ds, first).device_ids == ("D004",)
    assert analyse_query("Which devices have critical alerts?", ds, first).device_ids == ()


@pytest.mark.parametrize("question, network", [
    ("Why did the BGP session drop on ROUTER-LAB-01?", "NET-LAB-ALPHA"),
    ("Explain the impact of the 5G-UPF-01 crash", "NET-LAB-5G"),
    ("Why is SW-LAB-02 down?", "NET-LAB-BETA")])
def test_networks_are_not_mixed(ds, question, network):
    assert {e.network for e in context(ds, question).evidence} == {network}


@pytest.mark.parametrize("question", ["Why is ROUTER-LAB-99 down?", "Tell me about INC-2023-0101-001"])
def test_unknown_subject_returns_a_note_not_another_devices_data(ds, question):
    ctx = context(ds, question)
    assert ctx.evidence == [] and "is not in the" in ctx.text


def test_vague_question_gets_an_overview(ds):
    ctx = context(ds, "hello")
    assert ctx.evidence and "overview" in ctx.notes[0]


def test_context_respects_its_budget_and_omits_emails(ds):
    ctx = context(ds, "Which devices have critical alerts?", max_chars=3000)
    assert sum(len(e.render()) + 1 for e in ctx.evidence) <= 3000
    assert "@" not in context(ds, "Summarise all incidents and alerts").text


def test_reachability(ds):
    assert ds.topology.isolated_by_loss_of("D001") == ["D014"]
    assert set(ds.topology.isolated_by_loss_of("D003")) == {"D005", "D007", "D013"}
    assert ds.topology.isolated_by_loss_of("D005") == ["D007"]


@pytest.mark.parametrize("question, points", [
    ("Plot CPU utilisation for ROUTER-LAB-01.", 7), ("Show memory utilisation over time.", 9),
    ("Graph interface traffic.", 3), ("Compare CPU across devices.", 10)])
def test_charts_plot_exactly_the_recorded_samples(ds, question, points):
    query = analyse_query(question, ds)
    assert query.chart_only
    charts = build_charts(ds, query)
    recorded = set(ds.metrics["metric_value"])
    plotted = [v for c in charts for t in c.figure.data for v in t.y]
    assert len(plotted) == points and set(plotted) <= recorded


def test_chart_for_absent_metric_is_empty(ds):
    assert build_charts(ds, analyse_query("Plot memory for 5G-UPF-01", ds)) == []


def test_helm_chart_is_not_a_chart_request(ds):
    assert not analyse_query("Did the Helm chart upgrade break the UPF?", ds).has("chart")


def test_event_order_is_computed(ds):
    order = {e.id: e.text for e in context(ds, "Summarise all P1 incidents").evidence}
    router = order["ORDER-INC-2024-0315-001"]
    assert "'bgpd process crash detected' (T6) was recorded AFTER" in router and "session dropped' (T4)" in router
    assert "14 h 8 min before 'UPF pod entered CrashLoopBackOff'" in order["ORDER-INC-2024-0315-003"]


def test_unhealthy_devices_are_listed_completely(ds):
    text = next(e.text for e in context(ds, "Which devices have critical alerts?").evidence if e.id == "NOT-UP")
    assert all(name in text for name in ("ROUTER-LAB-01", "SW-LAB-02", "LB-LAB-02", "5G-UPF-01"))
