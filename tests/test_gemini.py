from dataclasses import replace

import pytest

from src import gemini_client
from src.config import Settings
from src.gemini_client import GeminiError, generate_analysis, generate_with_fallback
from src.pipeline import answer_question
from src.response import parse_analysis, to_markdown
from src.validation import validate_analysis
from tests.gemini_stub import analysis_payload, failure, gemini_stub, success

QUESTION = "Why did the BGP session drop on ROUTER-LAB-01?"
KEY = "test-key-123"


@pytest.fixture(autouse=True)
def no_busy_models():
    gemini_client._busy_until.clear()


def settings(url):
    return Settings(api_key=KEY, base_url=url, timeout_s=10)


def validated(ds, offline, **overrides):
    ctx = answer_question(QUESTION, ds, offline).context
    import json
    return validate_analysis(parse_analysis(json.dumps(analysis_payload(**overrides))), ctx, ds)


def test_end_to_end_through_the_real_sdk(ds):
    with gemini_stub(success(analysis_payload())) as (url, requests):
        outcome = answer_question(QUESTION, ds, settings(url))
    assert outcome.mode == "gemini" and outcome.error is None
    assert outcome.validation.passed, outcome.validation.problems()
    sent = requests[0]
    assert sent["path"].startswith("/v1beta/models/gemini-flash-latest:")
    assert "SNMP-16" in sent["contents"][0]["parts"][0]["text"]
    assert "Never invent" in sent["systemInstruction"]["parts"][0]["text"]
    assert sent["generationConfig"]["responseMimeType"] == "application/json"
    assert "root_cause" in str(sent["generationConfig"])
    markdown = to_markdown(outcome.analysis)
    for title in ("ROOT CAUSE", "EVIDENCE", "CONFIDENCE", "RECOMMENDED ACTIONS", "IMPACT ANALYSIS", "HISTORICAL CORRELATION"):
        assert title in markdown


def test_retries_then_succeeds():
    waits = []
    with gemini_stub(failure(429, "Please retry in 3s."), failure(503), success(analysis_payload())) as (url, requests):
        generate_analysis(settings(url), "prompt", sleep=waits.append)
    assert len(requests) == 3 and waits[0] == 3.0


@pytest.mark.parametrize("reply, expected, calls", [
    (failure(400, f"API key not valid: {KEY}"), "rejected the API key", 1),
    (failure(404), "not found", 1),
    (failure(429, "Quota exceeded, retry in 55s."), "55 s", 1),
    (failure(500), "temporarily unavailable", 3),
    (success("not json"), "unexpected format", 3)])
def test_errors_are_explained_without_the_key(reply, expected, calls):
    with gemini_stub(reply) as (url, requests):
        with pytest.raises(GeminiError, match=expected) as caught:
            generate_analysis(settings(url), "prompt", sleep=lambda s: None)
    assert KEY not in str(caught.value) and len(requests) == calls


def test_failure_falls_back_to_evidence(ds):
    outcome = answer_question(QUESTION, ds, Settings(api_key=KEY, base_url="http://127.0.0.1:9", timeout_s=5))
    assert outcome.mode == "evidence_only" and "Could not reach Gemini" in outcome.error
    assert outcome.analysis.evidence and outcome.analysis.confidence == "Not assessed"


def test_unknown_device_never_reaches_gemini(ds):
    with gemini_stub(success(analysis_payload())) as (url, requests):
        outcome = answer_question("Why is ROUTER-LAB-99 down?", ds, settings(url))
    assert requests == [] and outcome.mode == "evidence_only"


def test_key_is_not_in_settings_repr():
    assert KEY not in repr(Settings(api_key=KEY))


def test_invented_facts_are_flagged(ds, offline):
    a, v = validated(ds, offline, summary="ROUTER-LAB-77 lost 47% at 09:42 on GE0/9 via 10.9.9.9, see INC-2024-0101-001.",
                     root_cause_citations=["SNMP-999"])
    problems = " ".join(v.problems())
    for item in ("ROUTER-LAB-77", "47%", "09:42", "GE0/9", "10.9.9.9", "INC-2024-0101-001", "SNMP-999", "Root cause"):
        assert item in problems
    assert a.root_cause_citations == []


def test_other_network_and_false_resolution_are_flagged(ds, offline):
    _, v = validated(ds, offline, summary="The issue is resolved and SW-LAB-02 also failed.")
    assert v.cross_network == ["SW-LAB-02 (NET-LAB-BETA)"] and "resolved" in v.warnings[0]


@pytest.mark.parametrize("command, kind, approval", [
    ("show ip bgp summary", "diagnostic", False), ("show version | include uptime", "diagnostic", False),
    ("kubectl -n <namespace> logs <pod>", "diagnostic", False), ("reload", "diagnostic", True),
    ("show version; reload", "diagnostic", True), ("", "remediation", True)])
def test_state_changes_always_need_approval(ds, offline, command, kind, approval):
    action = {"step": "Do this.", "kind": kind, "command": command, "requires_approval": False}
    a, _ = validated(ds, offline, actions=[action])
    assert a.actions[0].requires_approval is approval


def test_evidence_only_brief_makes_no_diagnosis(ds, offline):
    outcome = answer_question(QUESTION, ds, offline)
    assert outcome.analysis.root_cause.startswith("Not determined") and outcome.analysis.actions == []


@pytest.mark.parametrize("first, model, calls", [
    (success(analysis_payload()), "main", 1), (failure(503), "backup", 2), (failure(429, "retry in 55s"), "backup", 2)])
def test_fallback_model_is_used_only_when_needed(first, model, calls):
    with gemini_stub(first, success(analysis_payload())) as (url, requests):
        _, used = generate_with_fallback(replace(settings(url), model="main", fallback_model="backup"), "prompt")
    assert used == model and len(requests) == calls and f"/{model}:" in requests[-1]["path"]


def test_bad_key_does_not_trigger_the_fallback():
    with gemini_stub(failure(403)) as (url, requests):
        with pytest.raises(GeminiError, match="rejected"):
            generate_with_fallback(replace(settings(url), fallback_model="backup"), "prompt")
    assert len(requests) == 1


def test_port_name_variants_are_recognised(ds, offline):
    _, v = validated(ds, offline, summary="GigabitEthernet0/0 had CRC errors and Gi0/2 went down.")
    assert v.passed, v.problems()


def test_busy_model_is_skipped_on_the_next_question():
    with gemini_stub(failure(503), success(analysis_payload())) as (url, requests):
        config = replace(settings(url), model="main", fallback_model="backup")
        generate_with_fallback(config, "prompt")
        generate_with_fallback(config, "prompt")
    assert [r["path"].split("/")[-1].split(":")[0] for r in requests] == ["main", "backup", "backup"]


def test_iso_times_and_missing_source_statements_are_not_flagged(ds, offline):
    finding = {"statement": "router_syslog.log is unavailable.", "citations": ["router_syslog.log (Syslog): File not found"]}
    _, v = validated(ds, offline, evidence=[finding], summary="Uptime was last confirmed at 2024-03-15T08:30:00Z, not 09:41.")
    assert v.unsupported == ["time 09:41"] and not v.unknown_citations and not v.uncited
