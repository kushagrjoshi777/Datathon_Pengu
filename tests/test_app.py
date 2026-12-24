from streamlit.testing.v1 import AppTest

from src.config import ROOT


def run_app(monkeypatch):
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(name, "")  # also stops a local .env from being used
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()


def test_question_chart_and_clear(monkeypatch):
    app = run_app(monkeypatch)
    assert not app.exception
    app.chat_input[0].set_value("Why did the BGP session drop on ROUTER-LAB-01?").run()
    assert not app.exception and app.session_state["history"][0].mode == "evidence_only"
    app.chat_input[0].set_value("Plot CPU utilisation for ROUTER-LAB-01").run()
    assert not app.exception and app.session_state["history"][1].charts
    app.toggle[0].set_value(True).run()
    assert not app.exception
    next(b for b in app.button if b.label == "Clear conversation").click().run()
    assert not app.exception and app.session_state["history"] == []
