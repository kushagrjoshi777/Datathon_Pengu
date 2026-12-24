# AI-Powered Network Troubleshooting Assistant

Ask a question about a lab outage in plain English and get a root-cause analysis that cites the records it rests on. Built with Streamlit, Pandas, Plotly and Google Gemini.

![Home screen](docs/home.png)

## Problem

Telecom R&D labs have recurring outages. According to the challenge brief, engineers spend about 2–4 hours per incident working through syslogs, SNMP metrics, inventories, topology and old tickets by hand. This project brings those sources together behind one question box.

The 2–4 hours is the brief's baseline and 60 seconds is its response target. Neither is a measured result of this project.

## Recognition

**Best Idea Award, DATATHON 2.0**, a national-level intercollegiate competition organised by the Faculty of Management, SRM Institute of Science and Technology. The project placed among the top 10 teams. The team reported 150+ teams and 30+ colleges taking part.

This repository is a rebuild of that prototype. The first commit holds the original code.

## Setup

Needs Python 3.11 or newer (tested on 3.13).

```powershell
# Windows PowerShell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

Open http://localhost:8501.

### Gemini API key

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), then either:

- paste it into the sidebar, which keeps it for that browser session only, or
- copy `.env.example` to `.env` and set `GEMINI_API_KEY`.

The default model is `gemini-flash-latest`; change it with `GEMINI_MODEL`. If it is overloaded, rate limited or slower than 40 s, `gemini-3.5-flash-lite` answers instead (`GEMINI_FALLBACK_MODEL`), the busy model is skipped for two minutes, and the report names the model used. The app uses the `google-genai` SDK because Google has deprecated `google-generativeai`, which the prototype used.

**Without a key** the app still retrieves evidence, computes impact and draws charts. It does not guess a root cause.

**Privacy:** with a key, your question and the retrieved records are sent to Google. The reporter and assignee e-mail fields of tickets are left out.

## Sample questions

- Why did the BGP session drop on ROUTER-LAB-01?
- Has this happened before? *(as a follow-up)*
- What is the impact of ROUTER-LAB-01 going offline?
- Which devices have critical alerts?
- What happened between 08:10 and 08:20?
- Summarise all P1 incidents
- Plot CPU utilisation for ROUTER-LAB-01
- Compare CPU across devices

![CPU chart](docs/chart.png)

## Architecture

```text
Question
  -> query_analysis    devices, networks, tickets, time window, intent
  -> retrievers        syslog, metrics, inventory, topology, incidents, data_quality
  -> context_builder   rank, trim to budget, give every record an id
  -> gemini_client     structured JSON answer, retries, safe errors
  -> validation        check the answer against the evidence
  -> ui                six-section report, charts, source records
```

| Path | Role |
|---|---|
| `app.py` | Streamlit entry point |
| `src/pipeline.py` | Runs the steps above |
| `src/data_loader.py` | Loads and validates the five files |
| `src/syslog.py`, `metrics.py`, `inventory.py`, `topology.py`, `incidents.py` | One retriever per source |
| `src/data_quality.py` | Finds contradictions between sources |
| `src/query_analysis.py`, `evidence.py`, `context_builder.py` | Scope, scoring and context |
| `src/prompts.py`, `gemini_client.py`, `response.py` | Prompt, API call and answer schema |
| `src/validation.py` | Evidence check and approval rules |
| `src/charts.py`, `ui.py` | Plotly charts and page rendering |
| `evaluation/`, `tests/` | Benchmark and automated tests |

## How retrieval works

Retrieval is keyword-based with structured filters. There are no embeddings, vector database or semantic search.

1. **Scope.** The question is matched to devices ("router lab 1" and "D001" both work), networks, tickets, severities and times. A follow-up such as "Has this happened before?" keeps the previous scope.
2. **Filter.** Once a network is in scope, records from other networks are excluded.
3. **Score.** Rare matching words count more, with boosts for named devices, critical status and time matches. A small synonym list links words such as "offline" and "unreachable".
4. **Compute.** Code, not the model, works out metric trends, version differences, the order of incident events, and which devices lose every path to a router.
5. **Trim.** The best records are kept within about 14,000 characters. Each has an id such as `SNMP-16`, which is line 16 of `snmp_metrics.csv`.

A question about an unknown device gets a "not in the inventory" note, never another device's data.

### What the evidence check does

After Gemini answers, code confirms that cited ids exist and that device names, tickets, IP addresses, interfaces, clock times and percentages appear in the evidence. It also flags devices from other networks and unsupported "resolved" claims, and marks state-changing actions as needing human approval.

It **cannot** tell whether the reasoning is right. Confidence is the model's explained judgement, not a calibrated probability.

## Known contradictions in the supplied data

The app reports these instead of hiding them:

- The BGP peer in INC-2024-0315-001 (`10.0.0.3`) is not a configured peer or an inventory address.
- CPU at 08:20 is 82% and labelled CRITICAL, but the critical threshold is 90%.
- LB-LAB-02 was last seen at 06:45, an hour before its ticket marks it as lost and before SW-LAB-02 failed.
- The three "similar" past incidents are ids only, so their causes and fixes are unknown.
- Both ASR 9000 routers are listed with IOS-XE. That platform normally runs IOS XR, so check command syntax.

## Tests and evaluation

```bash
pip install -r requirements-dev.txt
pytest

python -m evaluation.run_evaluation --retrieval-only   # no key needed
python -m evaluation.run_evaluation                    # calls Gemini
python -m evaluation.run_evaluation --delay 10         # for low rate limits
```

`evaluation/benchmark.json` holds the ten challenge questions, each with hand-picked expected evidence and required facts. For each one, the script records the question, retrieved evidence, answer, unsupported claims, missing claims and latency in `evaluation/results/`. Fill in the `human_verdict` field yourself: the automatic checks look for specific facts and do not judge correctness.

**Current status** (24 December 2026)

- Retrieval finds all the expected evidence for the ten questions ([results](evaluation/results/retrieval_only.md)).
- A live run answered all ten, and the automatic checks found no unsupported identifiers or missing facts ([results](evaluation/results/run_20261224_174755_gemini-flash-latest.md)). Nine answers took 2–7 s and the first took 30 s, because it waited for the overloaded main model first.
- **All ten answers came from the fallback model, `gemini-3.5-flash-lite`.** `gemini-flash-latest` was overloaded during testing, so its answers have not been evaluated.
- Known miss: asked which devices have critical alerts, the model left out LB-LAB-02, which is down, although the evidence listed it.

Retrieval rules and the prompt were adjusted using these same ten questions, so the results show how the app handles the benchmark, not how accurate it is in general. Nobody has completed the human review fields yet.

## Limitations

- `router_syslog.log` was not supplied. The parser handles common Cisco and ISO formats but has only been tested on made-up lines.
- Keyword retrieval can miss unusual wording.
- Topology covers NET-LAB-ALPHA only, so downstream impact cannot be computed for the other networks.
- Impact analysis is graph reachability. It does not model failover, capacity or services.
- The data is a 30-minute snapshot, not a live feed.
- The conversation is lost when the page is reloaded.
- The app never connects to devices or runs commands. Review every suggestion before using it.
