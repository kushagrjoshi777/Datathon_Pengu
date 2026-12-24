import os
import re
import json
import time
from pathlib import Path

import pandas as pd
import streamlit as st
import google.generativeai as genai

# -------------------- APP CONFIG --------------------
st.set_page_config(
    page_title="AI Network Troubleshooting Assistant",
    page_icon="📡",
    layout="wide",
)

DATA_DIR = Path(__file__).parent / "data"
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-flash-latest")

# -------------------- STYLING --------------------
st.markdown("""
<style>
.stApp {
    background: radial-gradient(circle at top right, #172554 0%, #0f172a 38%, #020617 100%);
    color: #e2e8f0;
}
.block-container { padding-top: 2rem; max-width: 1250px; }
.hero {
    padding: 1.35rem 1.5rem;
    border: 1px solid rgba(148,163,184,.22);
    border-radius: 20px;
    background: linear-gradient(120deg, rgba(30,64,175,.28), rgba(8,145,178,.12));
    box-shadow: 0 12px 40px rgba(2,6,23,.28);
    margin-bottom: 1.2rem;
}
.hero-title {
    font-size: clamp(1.45rem, 3vw, 2.25rem);
    font-weight: 800;
    letter-spacing: -.04em;
    background: linear-gradient(90deg, #93c5fd, #67e8f9);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
}
.hero-sub { color: #cbd5e1; margin-top: .35rem; }
div[data-testid="stChatMessage"] {
    border: 1px solid rgba(148,163,184,.16);
    border-radius: 16px;
    background: rgba(15,23,42,.48);
    padding: .8rem;
}
.stButton > button {
    border-radius: 10px;
    border: 1px solid rgba(96,165,250,.35);
    background: linear-gradient(90deg, #2563eb, #0891b2);
    color: white;
    font-weight: 650;
}
.stButton > button:hover { border-color: #67e8f9; color: white; }
div[data-testid="stSidebar"] {
    background: rgba(15,23,42,.92);
    border-right: 1px solid rgba(148,163,184,.16);
}
.small-muted { color: #94a3b8; font-size: .85rem; }
</style>
""", unsafe_allow_html=True)

st.markdown("""
<div class="hero">
  <div class="hero-title">📡 AI-Powered Network Troubleshooting Assistant</div>
  <div class="hero-sub">Evidence-grounded diagnostics · Root-cause analysis · Remediation guidance</div>
</div>
""", unsafe_allow_html=True)

# -------------------- DATA LOADING --------------------
@st.cache_data
def load_data(data_path: str):
    folder = Path(data_path)

    log_path = folder / "router_syslog.log"
    logs = []
    if log_path.exists():
        logs = [
            line.strip()
            for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        ]

    inventory_path = folder / "device_inventory.csv"
    metrics_path = folder / "snmp_metrics.csv"
    topology_path = folder / "network_topology.json"
    incidents_path = folder / "incident_tickets.json"

    inventory = pd.read_csv(inventory_path) if inventory_path.exists() else pd.DataFrame()
    metrics = pd.read_csv(metrics_path) if metrics_path.exists() else pd.DataFrame()

    topology = {}
    if topology_path.exists():
        with topology_path.open(encoding="utf-8") as f:
            topology = json.load(f)

    incidents = []
    if incidents_path.exists():
        with incidents_path.open(encoding="utf-8") as f:
            incidents = json.load(f).get("incidents", [])

    return logs, inventory, metrics, topology, incidents


logs, inventory, metrics, topology, incidents = load_data(str(DATA_DIR))

# -------------------- CONTEXT RETRIEVAL --------------------
STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "why", "what", "when",
    "where", "how", "has", "have", "this", "that", "with", "from", "for",
    "show", "tell", "me", "please", "can", "you", "happened", "issue",
    "problem", "network", "before", "happen", "again", "any", "all"
}

def query_terms(query: str):
    terms = re.findall(r"[a-zA-Z0-9_.-]+", query.lower())
    return [t for t in terms if t not in STOPWORDS and len(t) > 1]

def retrieve_logs(query: str, limit: int = 8):
    terms = query_terms(query)
    if not logs:
        return []
    if not terms:
        return logs[:limit]

    scored = []
    for line in logs:
        lower = line.lower()
        score = sum(2 if term in lower else 0 for term in terms)
        if score:
            scored.append((score, line))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [line for _, line in scored[:limit]]

def retrieve_incidents(query: str, limit: int = 3):
    terms = query_terms(query)
    if not incidents:
        return []

    scored = []
    for incident in incidents:
        searchable = " ".join([
            str(incident.get("title", "")),
            str(incident.get("symptom_summary", "")),
            str(incident.get("user_reported_description", "")),
            " ".join(incident.get("alerts_triggered", [])),
            " ".join(incident.get("affected_devices", [])),
            str(incident.get("ticket_id", "")),
        ]).lower()

        score = sum(2 if term in searchable else 0 for term in terms)
        # A generic historical question should still retrieve the most recent sample incidents.
        scored.append((score, incident))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [incident for score, incident in scored[:limit] if score > 0] or [
        incident for _, incident in scored[:min(limit, len(scored))]
    ]

def retrieve_inventory(query: str):
    if inventory.empty:
        return pd.DataFrame()

    q = query.lower()
    if "device_name" in inventory.columns:
        matched = inventory[
            inventory["device_name"].astype(str).str.lower().apply(
                lambda value: value in q or any(term in value for term in query_terms(query))
            )
        ]
        if not matched.empty:
            return matched.head(8)

    # For broad status/version questions, return the available inventory snapshot.
    if any(word in q for word in ["status", "version", "device", "inventory", "network", "lab"]):
        return inventory.head(15)
    return pd.DataFrame()

def retrieve_metrics(query: str):
    if metrics.empty:
        return pd.DataFrame()

    result = metrics.copy()
    q = query.lower()

    if "device" in result.columns:
        named_devices = []
        if "device_name" in inventory.columns:
            named_devices = [
                name for name in inventory["device_name"].dropna().astype(str).tolist()
                if name.lower() in q
            ]
        if named_devices:
            result = result[result["device"].astype(str).isin(named_devices)]

    terms = query_terms(query)
    if "metric_name" in result.columns and terms:
        metric_mask = result["metric_name"].astype(str).str.lower().apply(
            lambda value: any(term in value for term in terms)
        )
        device_terms = [term for term in terms if "router" in term or "sw-" in term or "5g-" in term]
        if metric_mask.any() and not device_terms:
            result = result[metric_mask]

    if "status" in result.columns:
        critical = result[result["status"].astype(str).str.upper().isin(["CRITICAL", "WARNING"])]
        if not critical.empty and not any(term in q for term in ["all", "every", "trend", "history", "chart", "graph"]):
            result = critical

    return result.head(30)

def retrieve_topology(query: str):
    if not topology:
        return {}

    topo = topology.get("topology", {})
    nodes = topo.get("nodes", [])
    links = topo.get("links", [])
    q = query.lower()

    matched_names = [
        node.get("name", "") for node in nodes
        if node.get("name", "").lower() in q
    ]

    if matched_names:
        matched_ids = {
            node.get("id") for node in nodes if node.get("name") in matched_names
        }
        relevant_links = [
            link for link in links
            if link.get("from") in matched_ids or link.get("to") in matched_ids
        ]
        relevant_nodes = [
            node for node in nodes
            if node.get("id") in matched_ids
            or any(
                link.get("from") == node.get("id") or link.get("to") == node.get("id")
                for link in relevant_links
            )
        ]
        return {"nodes": relevant_nodes, "links": relevant_links}

    if any(word in q for word in ["topology", "blast radius", "connected", "downstream", "affected", "network"]):
        return {"nodes": nodes, "links": links}

    return {}

def build_context(query: str):
    log_hits = retrieve_logs(query)
    incident_hits = retrieve_incidents(query)
    inventory_hits = retrieve_inventory(query)
    metric_hits = retrieve_metrics(query)
    topology_hits = retrieve_topology(query)

    inventory_text = (
        inventory_hits.to_string(index=False)
        if not inventory_hits.empty else "No matching inventory rows retrieved."
    )
    metrics_text = (
        metric_hits.to_string(index=False)
        if not metric_hits.empty else "No matching SNMP metric rows retrieved."
    )

    incident_text = json.dumps(incident_hits, indent=2, ensure_ascii=False)
    topology_text = json.dumps(topology_hits, indent=2, ensure_ascii=False)

    context = f"""
SYSLOG EVIDENCE:
{chr(10).join(log_hits) if log_hits else "No matching syslog lines available."}

SNMP METRICS:
{metrics_text}

DEVICE INVENTORY:
{inventory_text}

NETWORK TOPOLOGY:
{topology_text if topology_hits else "No matching topology facts retrieved."}

HISTORICAL INCIDENTS:
{incident_text if incident_hits else "No matching historical incidents retrieved."}
"""
    return context, {
        "logs": log_hits,
        "incidents": incident_hits,
        "metrics": metric_hits,
        "inventory": inventory_hits,
        "topology": topology_hits,
    }

# -------------------- GEMINI REASONING --------------------
def ask_ai(query: str, api_key: str):
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(MODEL_NAME)
    context, retrieved = build_context(query)

    prompt = f"""
You are an AI network troubleshooting assistant supporting telecom test-lab engineers.

Answer the engineer's question using ONLY the supplied context for claims about this lab.
Do not invent log lines, timestamps, device relationships, incident IDs, metrics, test cases,
or remediation commands. If evidence is missing or contradictory, say so clearly.
Distinguish observed facts from hypotheses. Do not claim that a problem is resolved unless
the supplied data explicitly confirms recovery.

For every diagnosis:
1. Give the most likely root cause and clearly label confidence as High, Medium, or Low.
2. Cite exact supporting evidence using the source type and available timestamp/device/ticket.
3. Explain the operational impact and affected devices only where supported by data.
4. Give safe, actionable remediation steps. Mark commands as examples and ask engineers
   to validate them against the device/vendor/version before execution.
5. If a similar historical incident exists, cite its ticket ID and explain the similarity.
6. If the question asks for a graph/chart, describe which supplied numeric data is suitable.

Use these headings:
### Root Cause
### Evidence
### Recommended Remediation
### Impact
### Historical Correlation

ENGINEER QUESTION:
{query}

RETRIEVED LAB CONTEXT:
{context}
"""
    response = model.generate_content(prompt)
    return response.text or "The model returned an empty response.", retrieved

# -------------------- OPTIONAL METRIC VISUALIZATION --------------------
def wants_chart(query: str):
    q = query.lower()
    return any(word in q for word in ["graph", "chart", "plot", "visualize", "visualise"])

def show_metric_chart(query: str, retrieved: dict):
    metric_data = retrieved.get("metrics", pd.DataFrame())
    if metric_data is None or metric_data.empty:
        st.info("No matching numeric SNMP metrics were retrieved, so there is no grounded chart to display.")
        return

    required = {"timestamp", "metric_name", "value"}
    if not required.issubset(set(metric_data.columns)):
        st.info("The retrieved metrics do not contain the columns needed for a chart.")
        return

    chart_df = metric_data.copy()
    chart_df["value"] = pd.to_numeric(chart_df["value"], errors="coerce")
    chart_df["timestamp"] = pd.to_datetime(chart_df["timestamp"], errors="coerce", utc=True)
    chart_df = chart_df.dropna(subset=["value", "timestamp"])

    if chart_df.empty:
        st.info("No valid numeric metric observations were available to chart.")
        return

    st.markdown("#### 📊 Retrieved network telemetry")
    st.caption("Chart uses supplied SNMP observations; it does not estimate or fabricate time savings.")
    pivot = chart_df.pivot_table(
        index="timestamp",
        columns="metric_name",
        values="value",
        aggfunc="mean"
    ).sort_index()
    st.line_chart(pivot, use_container_width=True)

# -------------------- SIDEBAR --------------------
with st.sidebar:
    st.markdown("## 🎛️ Control Center")
    api_key = st.text_input(
        "Gemini API Key",
        type="password",
        value=os.getenv("GEMINI_API_KEY", ""),
        help="Your key is used for this session and should never be committed to GitHub."
    )
    st.divider()
    st.markdown("### 📡 Data Sources")
    st.metric("Syslog lines", len(logs))
    st.metric("Inventory devices", len(inventory))
    st.metric("SNMP observations", len(metrics))
    st.metric("Incident records", len(incidents))
    if not logs:
        st.warning("router_syslog.log is missing. Add it to the data/ folder.")
    st.caption(f"Model: {MODEL_NAME}")
    if st.button("Clear conversation"):
        st.session_state.messages = []
        st.rerun()

# -------------------- CHAT --------------------
if "messages" not in st.session_state:
    st.session_state.messages = [{
        "role": "assistant",
        "content": (
            "👋 **Welcome to the Network Troubleshooting Assistant.**\n\n"
            "Ask about router instability, BGP drops, device status, SNMP anomalies, "
            "topology impact or historical incidents.\n\n"
            "Try: *Why did the BGP session on ROUTER-LAB-01 drop?*"
        )
    }]

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

prompt = st.chat_input("Query the network...")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    if not api_key:
        st.warning("Add your Gemini API key in the sidebar to run an analysis.")
    else:
        with st.chat_message("assistant"):
            with st.spinner("🧠 Correlating telemetry, topology and incident history..."):
                start = time.time()
                try:
                    answer, retrieved = ask_ai(prompt, api_key)
                    latency = round(time.time() - start, 2)
                    st.markdown(answer)
                    st.caption(f"⚡ Analysis generated in {latency}s · Model: {MODEL_NAME}")

                    if wants_chart(prompt):
                        show_metric_chart(prompt, retrieved)

                    st.session_state.messages.append({
                        "role": "assistant",
                        "content": answer
                    })
                except Exception as exc:
                    st.error(f"Analysis failed: {exc}")
