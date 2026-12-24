"""question -> query analysis -> retrieval -> context -> Gemini -> validation -> outcome."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .charts import Chart, build_charts
from .config import Settings
from .context_builder import Context, build_context
from .data_loader import Dataset
from .gemini_client import GeminiError, generate_analysis
from .prompts import build_prompt
from .query_analysis import Query, analyse_query
from .response import Analysis, evidence_brief
from .validation import Validation, validate_analysis


@dataclass
class Outcome:
    question: str
    query: Query
    context: Context
    mode: str  # gemini | evidence_only | chart
    analysis: Analysis | None = None
    validation: Validation | None = None  # only for Gemini answers
    charts: list[Chart] = field(default_factory=list)
    error: str | None = None
    model: str | None = None
    retrieval_s: float = 0.0
    total_s: float = 0.0


def answer_question(question: str, ds: Dataset, settings: Settings, previous: Outcome | None = None) -> Outcome:
    started = time.perf_counter()
    query = analyse_query(question, ds, previous.query if previous else None)
    context = build_context(ds, query, settings.max_context_chars)
    outcome = Outcome(question, query, context, "evidence_only", retrieval_s=time.perf_counter() - started)
    if query.has("chart"):
        outcome.charts = build_charts(ds, query)

    if query.chart_only:
        outcome.mode = "chart"
    elif settings.api_key and context.evidence:
        carried = None
        if query.carried_over and previous and previous.mode == "gemini" and previous.analysis:
            carried = f"Question: {previous.question}\nAnswer: {previous.analysis.summary}"
        try:
            draft = generate_analysis(settings, build_prompt(question, context.text, carried))
            outcome.analysis, outcome.validation = validate_analysis(draft, context, ds)
            outcome.mode, outcome.model = "gemini", settings.model
        except GeminiError as exc:
            outcome.error = str(exc)
    if outcome.mode == "evidence_only":
        outcome.analysis = evidence_brief(context, {v: k for k, v in ds.names_to_ids.items()})
        if settings.api_key and not outcome.error:
            # Nothing was retrieved, so there was nothing for Gemini to reason about.
            outcome.analysis.root_cause = "Cannot be determined: nothing in the dataset matches this question."
    outcome.total_s = time.perf_counter() - started
    return outcome
