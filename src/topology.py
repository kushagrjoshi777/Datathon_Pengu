"""Topology lookup and reachability-based impact analysis."""
from __future__ import annotations

from collections import deque

from .evidence import Evidence

SOURCE = "network_topology.json"
# A SPAN link carries mirrored traffic, so it is not a path other devices can be reached over.
NON_FORWARDING = {"SPAN"}


class Topology:
    def __init__(self, raw: dict):
        body = raw.get("topology") or {}
        self.raw = raw
        self.network: str | None = raw.get("lab_network")
        self.as_of: str = str(raw.get("last_updated", "unknown time"))
        self.nodes = {n["id"]: n for n in body.get("nodes") or [] if n.get("id")}
        self.links = [link for link in body.get("links") or []
                      if link.get("from") in self.nodes and link.get("to") in self.nodes]

    def name(self, device_id: str) -> str:
        return self.nodes.get(device_id, {}).get("name", device_id)

    def neighbours(self, device_id: str) -> list[str]:
        return [link["to"] if link["from"] == device_id else link["from"]
                for link in self.links if device_id in (link["from"], link["to"])]

    def gateways(self) -> list[str]:
        return [i for i, node in self.nodes.items() if "router" in str(node.get("type", ""))]

    def isolated_by_loss_of(self, device_id: str) -> list[str]:
        """Devices that can no longer reach any router once `device_id` is gone."""
        starts = [g for g in self.gateways() if g != device_id]
        seen, queue = set(starts), deque(starts)
        while queue:
            current = queue.popleft()
            for link in self.links:
                ends = (link["from"], link["to"])
                if current not in ends or device_id in ends:
                    continue
                other = ends[1] if current == ends[0] else ends[0]
                if other in seen:
                    continue
                seen.add(other)
                # The tap end of a SPAN link is reached, but nothing is reached through it.
                if link.get("type") not in NON_FORWARDING:
                    queue.append(other)
        return [i for i in self.nodes if i != device_id and i not in seen]


def retrieve_topology(topo: Topology, query) -> list[Evidence]:
    if not topo.nodes or (query.networks and topo.network not in query.networks):
        return []
    focus = [d for d in query.device_ids if d in topo.nodes]
    if query.device_ids and not focus:
        return []
    broad = query.has("topology") or (query.has("impact") and bool(query.networks))
    if not focus and not broad:
        return _protocols(topo, query)

    out = []
    for number, link in enumerate(topo.links, start=1):
        touches = link["from"] in focus or link["to"] in focus
        if focus and not touches:
            continue
        vlan = link.get("vlan")
        out.append(Evidence(
            f"LINK-{number}", "topology", f"{SOURCE}, link {number}",
            f"{topo.name(link['from'])} <-> {topo.name(link['to'])}: {link.get('type')} "
            f"({link.get('protocol')}, vlan {vlan if vlan is not None else 'n/a'}, {link.get('bandwidth')}), "
            f"status {link.get('status')} as of {topo.as_of}",
            5.0 if query.has("impact") or query.has("topology") else 3.0,
            (link["from"], link["to"]), topo.network))
    for device_id in focus:
        out.append(_impact(topo, device_id, 8.0 if query.has("impact") else 4.0))
    return out + _protocols(topo, query)


def _impact(topo: Topology, device_id: str, score: float) -> Evidence:
    direct = ", ".join(topo.name(i) for i in topo.neighbours(device_id)) or "none"
    lost = topo.isolated_by_loss_of(device_id)
    kept = [i for i in topo.nodes if i != device_id and i not in lost]
    text = (
        f"If {topo.name(device_id)} ({topo.nodes[device_id].get('role', 'role unknown')}) goes offline: "
        f"directly connected devices are {direct}. "
        f"Lose every mapped path to a router: {', '.join(map(topo.name, lost)) or 'none'}. "
        f"Still have a mapped path: {', '.join(map(topo.name, kept)) or 'none'}. "
        "This is graph reachability only; it does not prove failover, capacity or service health."
    )
    return Evidence(f"IMPACT-{device_id}", "derived", f"computed from {SOURCE} links", text, score,
                    (device_id, *lost), topo.network)


def _protocols(topo: Topology, query) -> list[Evidence]:
    protocols = topo.raw.get("routing_protocols") or {}
    out = []
    for name, config in protocols.items():
        if name in query.terms or (name == "bgp" and "peer" in query.terms):
            detail = ", ".join(f"{k}={v}" for k, v in config.items())
            out.append(Evidence(f"PROTO-{name.upper()}", "topology", f"{SOURCE}, routing_protocols.{name}",
                                f"{topo.network} {name.upper()}: {detail}", 4.0, (), topo.network))
    vlans = topo.raw.get("vlans") or []
    if vlans and ({"vlan", "vlans"} & set(query.terms)):
        detail = "; ".join(f"{v.get('id')} {v.get('name')} {v.get('subnet')} gw {v.get('gateway')}" for v in vlans)
        out.append(Evidence("VLANS", "topology", f"{SOURCE}, vlans", f"{topo.network} VLANs: {detail}",
                            4.0, (), topo.network))
    return out
