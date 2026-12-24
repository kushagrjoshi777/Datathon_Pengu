# AI-Powered Network Troubleshooting Assistant

A Gemini-powered prototype for telecom test-lab troubleshooting. It accepts natural-language questions and assembles relevant context from syslogs, SNMP metrics, device inventory, network topology and historical incident tickets. Gemini uses that context to produce a structured root-cause analysis, evidence, remediation guidance and impact summary.

## Recognition

**Best Idea Award — DATATHON 2.0**, a national-level intercollegiate competition organized by SRM Institute of Science and Technology's Faculty of Management. The project was recognized among the top 10 teams. The team reported participation from 150+ teams and 30+ colleges.

## Features

- Natural-language troubleshooting chat built with Streamlit.
- Gemini API for contextual reasoning and structured diagnostic responses.
- Keyword-based retrieval of relevant syslog lines and historical incidents.
- Structured filtering of SNMP metrics and device inventory using Pandas.
- Topology-aware context extraction from JSON network links and nodes.
- Evidence-focused prompting: the model is instructed not to invent missing lab facts.
- Optional SNMP charts when a user explicitly asks for a graph/chart/visualization.
- Session-based conversation history.

## Architecture

1. **Data ingestion:** Load local `.log`, `.csv` and `.json` files from `data/`.
2. **Context retrieval:** Match query terms against syslogs and incident text; filter inventory and metrics; extract relevant topology facts.
3. **Context engineering:** Assemble retrieved records into a bounded context block.
4. **LLM reasoning:** Send the question and context to Gemini with instructions to distinguish facts from hypotheses and cite available evidence.
5. **Presentation:** Display the response in a Streamlit chat interface; render charts only when requested and only from available numeric SNMP data.

> This prototype uses keyword-based retrieval and structured filtering. It does not currently implement embedding-based semantic search, a vector database, autonomous tool calling, or automatic network remediation.

## Project structure

```text
ai-powered-network-troubleshooting-assistant/
├── app.py
├── requirements.txt
├── .gitignore
├── .env.example
├── README.md
└── data/
    ├── README.md
    ├── device_inventory.csv
    ├── snmp_metrics.csv
    ├── network_topology.json
    ├── incident_tickets.json
    └── router_syslog.log       # add the supplied syslog file here
```

## Setup

### 1. Create and activate a virtual environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

**macOS/Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Add the data files

Place the five supplied data files in the `data/` directory. The app can start without `router_syslog.log`, but syslog-based analysis will be incomplete until that file is added.

Expected filenames:
- `router_syslog.log`
- `device_inventory.csv`
- `snmp_metrics.csv`
- `network_topology.json`
- `incident_tickets.json`

### 4. Run the app

```bash
streamlit run app.py
```

Open the local URL printed by Streamlit (usually `http://localhost:8501`), then enter your Gemini API key in the sidebar.

Alternatively, set `GEMINI_API_KEY` as an environment variable before starting Streamlit.

## Example prompts

- Why did the BGP session on ROUTER-LAB-01 drop?
- What happened to ROUTER-LAB-01 around 08:15?
- Has a similar CPU and BGP issue happened before?
- Compare the software versions of ROUTER-LAB-01 and ROUTER-LAB-02.
- Which devices are connected to ROUTER-LAB-01?
- Show a graph of CPU utilization for ROUTER-LAB-01.

## Evaluation and limitations

The prototype was exercised using the supplied sample troubleshooting scenarios. A formal, independently measured benchmark accuracy or production MTTR reduction has not been established. The reported 2–4 hour MTTR describes the problem statement's current-state baseline, not a measured result from this prototype.

- Retrieval is keyword-based, so paraphrased queries may miss relevant records.
- The model may still make mistakes; engineers should verify evidence and validate remediation commands before execution.
- The app analyzes supplied files; it does not connect to production network devices or execute configuration changes.
- Conversation history is held in Streamlit session state and is not a persistent knowledge base.

## Security

- Never commit API keys. Use the sidebar input or an environment variable.
- Review data files before publishing; remove any personal, confidential or organization-sensitive information.
- Do not upload real network credentials, private IP plans, or proprietary logs to a public repository.
