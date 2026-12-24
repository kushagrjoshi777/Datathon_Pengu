"""A local HTTP stand-in for the Gemini API, so tests cover the real SDK without a key."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def analysis_payload(**overrides) -> dict:
    """A hand-written, valid answer to the BGP question. Test data, not model output."""
    payload = {
        "summary": "BGP dropped at 08:15 while the router was short of CPU and memory and GE0/2 went down.",
        "root_cause": "Resource exhaustion on ROUTER-LAB-01 is the most likely trigger. The bgpd crash at 08:17 came "
                      "after the drop, so it cannot be the initial cause.",
        "root_cause_status": "hypothesis",
        "root_cause_citations": ["INC-2024-0315-001/T4", "TREND-D001-cpu_utilization"],
        "evidence": [
            {"statement": "CPU reached 92% and memory 95% at 08:15.", "citations": ["SNMP-14", "SNMP-15"]},
            {"statement": "The BGP session count fell from 3 to 2.", "citations": ["TREND-D001-bgp_session_count"]},
        ],
        "confidence": "Medium",
        "confidence_rationale": "SNMP and the ticket agree on timing, but there is no syslog to show what came first.",
        "missing_evidence": ["router_syslog.log is unavailable."],
        "actions": [
            {"step": "Confirm the platform.", "kind": "diagnostic", "command": "show version", "requires_approval": False},
            {"step": "Restart BGP if it is stuck.", "kind": "remediation", "command": "clear ip bgp <peer-ip> soft",
             "requires_approval": False},
        ],
        "impact": {"severity": "P1", "affected_devices": ["ROUTER-LAB-01"], "affected_services": ["5G regression tests"],
                   "description": "30% packet loss was reported.", "citations": ["INC-2024-0315-001"]},
        "historical_correlation": [
            {"statement": "INC-2024-0228-003 is listed as similar, with no details.", "citations": ["INC-2024-0228-003"]}],
    }
    return {**payload, **overrides}


def success(payload: dict | str) -> tuple[int, dict]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return 200, {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}]}


def failure(code: int, message: str = "error", status: str = "ERROR") -> tuple[int, dict]:
    return code, {"error": {"code": code, "message": message, "status": status}}


@contextmanager
def gemini_stub(*replies, port: int = 0):
    """Serve the replies in order, repeating the last. Yields (base_url, received request bodies)."""
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append({**json.loads(body), "path": self.path})
            code, reply = replies[min(len(requests), len(replies)) - 1]
            data = json.dumps(reply).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
