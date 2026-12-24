"""The Evidence record every retriever returns, plus the shared keyword scorer."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

STOPWORDS = set(
    "a an and any all are around as at be been before by can cause caused could did do does explain "
    "for from give had happen happened has have how i identify if in into is it its let list me my of "
    "on or our please potential recommend relevant show similar summarise summarize summary tell that "
    "the there these this to us was we were what when where which who why will with you your "
    "issue problem network lab incident incidents device devices".split()
)

# Query-side expansion: engineers' wording -> wording used in the datasets.
SYNONYMS = {
    "crash": ["crashloop", "crashloopbackoff", "crashing"],
    "crashed": ["crash", "crashloopbackoff"],
    "crashing": ["crash", "crashloopbackoff"],
    "offline": ["down", "unreachable"],
    "outage": ["down", "unreachable"],
    "unreachable": ["down", "reachable"],
    "drop": ["dropped", "drops"],
    "dropped": ["drop", "drops"],
    "flap": ["drop", "down", "dropped"],
    "loss": ["drops", "loss"],
    "slow": ["cpu", "loss"],
    "upgrade": ["helm", "chart"],
    "tunnel": ["gtp"],
    "tunnels": ["gtp"],
}


@dataclass
class Evidence:
    """One citable fact. `id` is what Gemini cites; `source` says where it came from."""

    id: str
    kind: str  # syslog | metric | trend | incident | device | topology | derived | quality
    source: str  # e.g. "snmp_metrics.csv, line 14"
    text: str
    score: float = 0.0
    device_ids: tuple[str, ...] = ()
    network: str | None = None
    # Finer-grained citable parts, e.g. {"INC-1/T3": "08:15 GE0/2 went DOWN"}.
    parts: dict[str, str] = field(default_factory=dict)

    def render(self) -> str:
        lines = [f"[{self.id}] ({self.source}) {self.text}"]
        lines += [f"  [{pid}] {text}" for pid, text in self.parts.items()]
        return "\n".join(lines)


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def query_terms(query: str) -> list[str]:
    """Content words of a query with synonyms appended, in order, de-duplicated."""
    terms: list[str] = []
    for token in tokenize(query):
        if token in STOPWORDS or len(token) < 2:
            continue
        terms.append(token)
        terms.extend(SYNONYMS.get(token, []))
    return list(dict.fromkeys(terms))


def keyword_scores(terms: list[str], documents: list[str]) -> list[float]:
    """Sum of inverse document frequency over matched terms (rare words count more)."""
    token_sets = [set(tokenize(doc)) for doc in documents]
    total = len(documents)
    idf = {}
    for term in terms:
        hits = sum(term in tokens for tokens in token_sets)
        idf[term] = math.log(1 + total / hits) if hits else 0.0
    return [round(sum(idf[t] for t in terms if t in tokens), 3) for tokens in token_sets]
