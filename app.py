"""Streamlit entry point: streamlit run app.py"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import streamlit as st

from src import ui
from src.config import load_settings
from src.data_loader import Dataset, load_dataset
from src.pipeline import answer_question

st.set_page_config(page_title="Network Troubleshooting Assistant", page_icon="📡", layout="wide")


@st.cache_resource(show_spinner="Loading lab data")
def cached_dataset(folder: str, fingerprint: tuple) -> Dataset:
    return load_dataset(Path(folder))


def get_dataset(folder: Path) -> Dataset:
    # The fingerprint makes the cache reload when a data file is added or changed.
    files = sorted(folder.glob("*")) if folder.is_dir() else []
    return cached_dataset(str(folder), tuple((f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in files))


settings = load_settings()
dataset = get_dataset(settings.data_dir)
history = st.session_state.setdefault("history", [])

with st.sidebar:
    st.subheader("Gemini")
    entered = st.text_input("API key", type="password", placeholder="Paste a Gemini API key",
                            help="Kept in this browser session only. It is never written to disk.").strip()
    if entered:
        settings = replace(settings, api_key=entered)
    if entered:
        st.caption(f"Using the key entered above with `{settings.model}`.")
    elif settings.api_key:
        st.caption(f"Using the key from the environment with `{settings.model}`.")
    else:
        st.caption("No key set. You can still search the evidence and plot metrics, without AI analysis.")
    st.subheader("Data sources")
    ui.source_status(dataset)
    if history:
        st.subheader("Conversation")
        st.caption(f"{len(history)} question(s) in this session")
        if st.button("Clear conversation", width="stretch"):
            history.clear()
            st.rerun()

ui.header()
question = None
if not history:
    ui.network_overview(dataset)
    question = ui.suggestions()

for number, outcome in enumerate(history):
    ui.report(outcome, dataset, number, latest=number == len(history) - 1,
              requested_model=settings.model)

typed = st.chat_input("Describe a symptom or ask about a device", max_chars=1000)
question = typed or question
if question:
    with st.spinner("Correlating logs, metrics, topology and incidents"):
        history.append(answer_question(question, dataset, settings, history[-1] if history else None))
    st.rerun()
