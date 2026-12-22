"""NetSage AI — Hierarchical Multi-Building / Multi-Floor Campus Engine.

Implements Graph-First Hierarchical Fault Localization ("Fault-Cone Slicing")
and Ordered Multi-Device Global CEGIS Verification so a 4B offline edge SLM
(4,096-token context on a 6 GB RTX 4050) can accurately diagnose and safely
remediate 18–30+ device enterprise campus topologies spanning multiple
buildings and floors without context truncation or collateral regressions.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from checker import extract_relevant_context, run_all_checks
from constraint_guard import RemediationConstraintGuard
from llm_engine import clean_json_response
from topology_graph import NetworkPropertyGraph

VALID_OSI_LAYERS = {
    "Physical",
    "Data Link",
    "Network",
    "Transport",
    "Session",
    "Presentation",
    "Application",
}

CAMPUS_DIAGNOSIS_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": [
        "case_id",
        "root_cause",
        "osi_layer",
        "confidence_score",
        "cli_evidence_quote",
        "affected_devices",
        "device_fixes",
        "verification_commands",
        "deterministic_agreement",
    ],
    "properties": {
        "case_id": {"type": "string"},
        "root_cause": {"type": "string"},
        "osi_layer": {"type": "string", "enum": sorted(VALID_OSI_LAYERS)},
        "confidence_score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "cli_evidence_quote": {"type": "string"},
        "affected_devices": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
        },
        "device_fixes": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["order", "device", "commands"],
                "properties": {
                    "order": {"type": "integer", "minimum": 1},
                    "device": {"type": "string"},
                    "commands": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                },
                "additionalProperties": False,
            },
        },
        "verification_commands": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
        },
        "deterministic_agreement": {"type": "boolean"},
    },
    "additionalProperties": False,
}

CAMPUS_SYSTEM_PROMPT = (
    "You are NetSage AI Campus Edition, an offline hierarchical neuro-symbolic AIOps engine "
    "for multi-building, multi-floor enterprise networks.\n"
    "You receive a deterministically sliced Fault Cone (the 2–4 devices bordering the outage) "
    "along with campus path-walk telemetry, per-device deterministic findings, and optional "
    "multi-vendor CLI reference snippets.\n"
    "Return ONLY a single valid JSON object with keys: "
    "case_id, root_cause, osi_layer, confidence_score, cli_evidence_quote, "
    "affected_devices, device_fixes, verification_commands, deterministic_agreement.\n"
    "Rules:\n"
    "1. osi_layer MUST be one of: Physical, Data Link, Network, Transport, Session, Presentation, Application.\n"
    "2. confidence_score MUST be a float strictly between 0.00 and 1.00.\n"
    "3. cli_evidence_quote MUST be an exact verbatim substring from the provided device CLI outputs.\n"
    "4. device_fixes MUST be an ordered array of {order, device, commands} objects targeting ONLY the "
    "broken devices in safe execution order (e.g. upstream/core or trunk peer before access ports), "
    "with valid syntax-accurate CLI commands and ZERO collateral regressions on healthy buildings/floors.\n"
    "5. Never emit shadowed ACL rules, overlapping RFC 1812 subnets, or destructive shutdown commands "
    "on healthy inter-building uplinks.\n"
    "6. Output ONLY raw JSON with no markdown preamble or trailing text."
)


@dataclass
class CampusDeviceRecord:
    """Metadata and CLI telemetry for a single device in a multi-building campus."""

    device_id: str
    device_type: str = "Switch"
    building: str = "Bldg-A"
    floor: str = "F1"
    tier: str = "access"  # core | distribution | access | host | firewall
    vendor: str = "cisco_ios"
    model: str = ""
    show_output: str = ""
    interfaces: List[Dict[str, Any]] = field(default_factory=list)
    acls: List[Dict[str, Any]] = field(default_factory=list)
    static_routes: List[Dict[str, Any]] = field(default_factory=list)
    default_gateway: Optional[str] = None
    ip: Optional[str] = None
    subnet_mask: Optional[str] = None
    vlan: Optional[int] = None


class CampusTopology:
    """Multi-building, multi-floor enterprise campus Digital Twin wrapper."""

    def __init__(self, name: str = "Enterprise-Campus"):
        self.name = name
        self.graph = NetworkPropertyGraph(name=name)
        self.devices: Dict[str, CampusDeviceRecord] = {}
        self.links: List[Dict[str, Any]] = []

    def add_campus_device(self, rec: CampusDeviceRecord) -> None:
        self.devices[rec.device_id] = rec
        self.graph.add_device(rec.device_id, device_type=rec.device_type, model=rec.model)
        # Attach hierarchical campus metadata directly to the NetworkX node
        node = self.graph.graph.nodes[rec.device_id]
        node["building"] = rec.building
        node["floor"] = rec.floor
        node["tier"] = rec.tier
        node["vendor"] = rec.vendor

        if rec.ip:
            node["ip"] = rec.ip
        if rec.subnet_mask:
            node["subnet_mask"] = rec.subnet_mask
        if rec.default_gateway:
            node["default_gateway"] = rec.default_gateway
        if rec.vlan is not None:
            node["vlan"] = rec.vlan
        if rec.acls:
            acl_lines: List[str] = []
            for a in rec.acls:
                if isinstance(a, str):
                    acl_lines.append(a)
                elif isinstance(a, dict):
                    action = a.get("action", "permit")
                    proto = a.get("proto", "ip")
                    src = a.get("src", "any")
                    dst = a.get("dst", "any")
                    dport = a.get("dst_port")
                    line = f"{action} {proto} {src} {dst}"
                    if dport:
                        line += f" eq {dport}"
                    acl_lines.append(line)
            self.graph.device_acls[rec.device_id] = acl_lines
        if rec.static_routes:
            node["static_routes"] = list(rec.static_routes)

        for intf in rec.interfaces:
            self.graph.add_interface(
                rec.device_id,
                interface_name=str(intf.get("name", "Gi0/1")),
                ip_addr=intf.get("ip"),
                subnet_mask=intf.get("subnet_mask"),
                vlan=intf.get("vlan"),
                status=str(intf.get("status", "up")),
                is_trunk=bool(intf.get("is_trunk", False)),
                native_vlan=int(intf.get("native_vlan", 1)),
                allowed_vlans=intf.get("allowed_vlans"),
            )

    def add_campus_link(
        self,
        dev_a: str,
        intf_a: str,
        dev_b: str,
        intf_b: str,
        is_trunk: bool = False,
        vlan: Optional[int] = None,
        status: str = "up",
    ) -> None:
        self.links.append(
            {
                "dev_a": dev_a,
                "intf_a": intf_a,
                "dev_b": dev_b,
                "intf_b": intf_b,
                "is_trunk": is_trunk,
                "vlan": vlan,
                "status": status,
            }
        )
        # Infer native/allowed VLANs from connected trunk interfaces if available
        native_vlan = 1
        allowed_vlans: Optional[List[int]] = None
        end_natives: List[int] = []
        if is_trunk:
            for d_id, i_name in ((dev_a, intf_a), (dev_b, intf_b)):
                i_dict = self.graph.device_interfaces.get(d_id, {}).get(i_name)
                if i_dict:
                    nv = int(i_dict.get("native_vlan", native_vlan))
                    end_natives.append(nv)
                    native_vlan = nv
                    if i_dict.get("allowed_vlans"):
                        if allowed_vlans is None:
                            allowed_vlans = list(i_dict["allowed_vlans"])
                        else:
                            # Intersection preserves pruned-VLAN faults across trunk peers
                            allowed_vlans = [v for v in allowed_vlans if v in i_dict["allowed_vlans"]]
        elif vlan is not None:
            allowed_vlans = [int(vlan)]

        self.graph.add_link(
            dev_a=dev_a,
            intf_a=intf_a,
            dev_b=dev_b,
            intf_b=intf_b,
            is_trunk=is_trunk,
            native_vlan=native_vlan,
            allowed_vlans=allowed_vlans,
        )
        edge_status = (status or "up").lower()
        if edge_status == "up" and is_trunk and len(end_natives) == 2 and end_natives[0] != end_natives[1]:
            edge_status = "mismatch"
        # Apply computed status to the edge just added between dev_a and dev_b
        edge_dict = self.graph.graph.get_edge_data(dev_a, dev_b)
        if edge_dict:
            last_key = list(edge_dict.keys())[-1]
            edge_dict[last_key]["status"] = edge_status

    def get_hierarchy_summary(self) -> Dict[str, Any]:
        buildings: Dict[str, Dict[str, List[str]]] = {}
        tiers: Dict[str, int] = {}
        for dev_id, rec in self.devices.items():
            buildings.setdefault(rec.building, {}).setdefault(rec.floor, []).append(dev_id)
            tiers[rec.tier] = tiers.get(rec.tier, 0) + 1
        return {
            "campus_name": self.name,
            "total_devices": len(self.devices),
            "total_links": len(self.links),
            "building_count": len(buildings),
            "buildings": buildings,
            "tier_counts": tiers,
        }

    def run_campus_deterministic_audit(self) -> Dict[str, Any]:
        """Run checker.py across every device + campus backbone protocol checks."""
        t0 = time.perf_counter()
        per_device_findings: Dict[str, List[Dict[str, Any]]] = {}
        all_findings: List[Dict[str, Any]] = []

        for dev_id, rec in self.devices.items():
            if not rec.show_output.strip():
                continue
            findings = run_all_checks(rec.show_output)
            # Campus-specific multi-building/floor protocol enrichment
            findings.extend(_run_campus_backbone_checks(dev_id, rec))
            # Deduplicate by (rule_id, evidence_snippet)
            seen: Set[Tuple[str, str]] = set()
            deduped: List[Dict[str, Any]] = []
            for f in findings:
                key = (str(f.get("rule_id", "")), str(f.get("evidence_snippet", ""))[:80])
                if key not in seen:
                    seen.add(key)
                    enriched = dict(f)
                    enriched["device"] = dev_id
                    enriched["building"] = rec.building
                    enriched["floor"] = rec.floor
                    enriched["tier"] = rec.tier
                    deduped.append(enriched)
            if deduped:
                per_device_findings[dev_id] = deduped
                all_findings.extend(deduped)

        graph_health = self.graph.analyze_health()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "per_device_findings": per_device_findings,
            "all_findings": all_findings,
            "anomalous_devices": sorted(per_device_findings.keys()),
            "graph_health": graph_health,
            "audit_latency_ms": elapsed_ms,
        }


def _run_campus_backbone_checks(dev_id: str, rec: CampusDeviceRecord) -> List[Dict[str, Any]]:
    """Campus-scale deterministic checks (STP root misplacement, HSRP, EtherChannel, OSPF)."""
    out: List[Dict[str, Any]] = []
    txt = rec.show_output or ""

    # 1. Suboptimal STP root bridge on an access-tier switch
    if rec.tier == "access" and re.search(
        r"This bridge is the root|Priority\s+(?:4096|8192)\b", txt, re.IGNORECASE
    ):
        m = re.search(r".*(?:This bridge is the root|Priority\s+\d+).*", txt, re.IGNORECASE)
        out.append(
            {
                "rule_id": "RULE-CAMPUS-STP-SUBOPTIMAL-ROOT",
                "layer": "Data Link",
                "severity": "HIGH",
                "description": (
                    f"Access-tier switch {dev_id} ({rec.building}/{rec.floor}) claimed STP Root Bridge; "
                    "root bridge must reside on Core/Distribution tier."
                ),
                "evidence_snippet": m.group(0).strip() if m else "This bridge is the root",
            }
        )

    # 2. EtherChannel / Port-Channel suspended or standalone member link
    ec_match = re.search(
        r"^(?:.*Port-channel\d+.*(?:SD|down).*|.*(?:Gi|Fa|Te)\d+/\d+(?:/\d+)?\((?:s|I|D)\).*)$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if ec_match:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-ETHERCHANNEL-SUSPENDED",
                "layer": "Data Link",
                "severity": "HIGH",
                "description": (
                    f"EtherChannel uplink on {dev_id} ({rec.building}/{rec.floor}) has suspended/down "
                    "member interface(s) causing inter-building bandwidth/path degradation."
                ),
                "evidence_snippet": ec_match.group(0).strip(),
            }
        )

    # 3. HSRP/VRRP active-active or standby unknown on distribution SVI
    hsrp_match = re.search(
        r"^.*(?:Standby router is unknown|Duplicate address|Active router is local.*Standby router is unknown).*$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if hsrp_match:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-HSRP-SPLIT-BRAIN",
                "layer": "Network",
                "severity": "HIGH",
                "description": (
                    f"Distribution gateway {dev_id} ({rec.building}/{rec.floor}) shows HSRP/VRRP "
                    "split-brain or unreachable standby peer."
                ),
                "evidence_snippet": hsrp_match.group(0).strip(),
            }
        )

    # 4. OSPF stuck in EXSTART / INIT / ATTEMPT across inter-building links
    ospf_stuck = re.search(
        r"^.*\b(?:EXSTART|EXCHANGE|INIT|ATTEMPT)\s*/.*$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if ospf_stuck:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-OSPF-ADJACENCY-STUCK",
                "layer": "Network",
                "severity": "HIGH",
                "description": (
                    f"OSPF neighbor on {dev_id} ({rec.building}/{rec.floor}) is stuck in non-FULL state "
                    "(check MTU, area ID, timers, or authentication)."
                ),
                "evidence_snippet": ospf_stuck.group(0).strip(),
            }
        )

    # 5. BGP Idle/Active inter-building/WAN peer failure
    bgp_stuck = re.search(
        r"^\d{1,3}(?:\.\d{1,3}){3}\s+4\s+\d+.*\b(?:Idle|Active|Connect)\b.*$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if bgp_stuck:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-BGP-SESSION-DOWN",
                "layer": "Network",
                "severity": "HIGH",
                "description": f"BGP peer session on {dev_id} is stuck in Idle/Active state.",
                "evidence_snippet": bgp_stuck.group(0).strip(),
            }
        )

    # 6. Trunk VLAN pruning alert or explicit missing VLAN on distribution/access trunk
    prune_match = re.search(
        r"^.*(?:SW_VLAN-4-PRUNED|VLAN\s+\d+\s+pruned\s+from\s+trunk).*$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if prune_match:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-TRUNK-VLAN-PRUNED",
                "layer": "Data Link",
                "severity": "HIGH",
                "description": (
                    f"Trunk port on {dev_id} ({rec.building}/{rec.floor}) pruned an active floor VLAN; "
                    "restore using additive `switchport trunk allowed vlan add`."
                ),
                "evidence_snippet": prune_match.group(0).strip(),
            }
        )

    # 7. Missing DHCP relay / ip helper-address on Distribution SVI
    dhcp_relay_match = re.search(
        r"^.*(?:no ip helper-address|DHCP-4-NO_RELAY|DHCPDISCOVER.*dropped).*$",
        txt,
        re.IGNORECASE | re.MULTILINE,
    )
    if dhcp_relay_match:
        out.append(
            {
                "rule_id": "RULE-CAMPUS-DHCP-RELAY-MISSING",
                "layer": "Application",
                "severity": "HIGH",
                "description": (
                    f"SVI gateway on {dev_id} ({rec.building}/{rec.floor}) lacks `ip helper-address` "
                    "to forward cross-building DHCPDISCOVER broadcasts to the central DHCP server."
                ),
                "evidence_snippet": dhcp_relay_match.group(0).strip(),
            }
        )

    return out


def build_campus_from_bundle(bundle: Dict[str, Any]) -> CampusTopology:
    """Construct a CampusTopology from a JSON bundle of devices and links."""
    campus = CampusTopology(name=str(bundle.get("campus_name") or bundle.get("case_id") or "Enterprise-Campus"))
    for d in bundle.get("devices") or []:
        rec = CampusDeviceRecord(
            device_id=str(d["device_id"]),
            device_type=str(d.get("device_type", "Switch")),
            building=str(d.get("building", "Bldg-A")),
            floor=str(d.get("floor", "F1")),
            tier=str(d.get("tier", "access")),
            vendor=str(d.get("vendor", "cisco_ios")),
            model=str(d.get("model", "")),
            show_output=str(d.get("show_output", "")),
            interfaces=list(d.get("interfaces") or []),
            acls=list(d.get("acls") or []),
            static_routes=list(d.get("static_routes") or []),
            default_gateway=d.get("default_gateway"),
            ip=d.get("ip"),
            subnet_mask=d.get("subnet_mask"),
            vlan=d.get("vlan"),
        )
        campus.add_campus_device(rec)

    for lnk in bundle.get("links") or []:
        campus.add_campus_link(
            dev_a=str(lnk["dev_a"]),
            intf_a=str(lnk.get("intf_a", "Gi0/1")),
            dev_b=str(lnk["dev_b"]),
            intf_b=str(lnk.get("intf_b", "Gi0/1")),
            is_trunk=bool(lnk.get("is_trunk", False)),
            vlan=lnk.get("vlan"),
            status=str(lnk.get("status", "up")),
        )
    return campus


def estimate_tokens(text: str) -> int:
    """Fast ~4 chars/token approximation for budget accounting."""
    return max(1, (len(text) + 3) // 4) if text else 0


def format_raw_campus_dump(campus: CampusTopology, max_chars: int = 0) -> str:
    """Serialize ALL campus devices in building/floor order (naive raw baseline).

    When `max_chars > 0`, simulates a 4,096-token context window truncating the
    middle/tail of a large multi-building dump (the exact failure mode of
    feeding an unsliced campus directly to a 4B edge model).
    """
    sections: List[str] = []
    for dev_id in sorted(
        campus.devices.keys(),
        key=lambda d: (campus.devices[d].building, campus.devices[d].floor, d),
    ):
        rec = campus.devices[dev_id]
        if not rec.show_output.strip():
            continue
        header = f"=== DEVICE: {dev_id} [{rec.building} | {rec.floor} | {rec.tier} | {rec.vendor}] ==="
        sections.append(f"{header}\n{rec.show_output.strip()}")
    full = "\n\n".join(sections)
    if max_chars > 0 and len(full) > max_chars:
        return full[:max_chars] + "\n... [CONTEXT TRUNCATED AT 4096-TOKEN EDGE BUDGET] ..."
    return full


def extract_fault_cone(
    campus: CampusTopology,
    src_host: Optional[str] = None,
    dst_host: Optional[str] = None,
    protocol: str = "tcp",
    dst_port: int = 80,
    max_cone_devices: int = 4,
    max_lines_per_device: int = 24,
) -> Dict[str, Any]:
    """Deterministic Fault-Cone Subgraph Slicer.

    Reduces an 18–30+ device multi-building campus down to strictly the 2–4
    border devices responsible for the outage, keeping SLM prompt size < 1,500
    tokens while preserving 100% of fault evidence.
    """
    t0 = time.perf_counter()
    audit = campus.run_campus_deterministic_audit()
    per_device_findings = audit["per_device_findings"]

    packet_walk: Optional[Dict[str, Any]] = None
    cut_set: List[Tuple[str, str]] = []
    path_nodes: List[str] = []
    drop_device: Optional[str] = None

    if src_host and dst_host and campus.graph.graph.has_node(src_host) and campus.graph.graph.has_node(dst_host):
        packet_walk = campus.graph.simulate_packet_walk(
            src_host, dst_host, protocol=protocol, dst_port=dst_port
        )
        cut_set = campus.graph.compute_cut_set(src_host, dst_host)
        for hop in packet_walk.get("hops") or []:
            node_id = hop.get("node") or hop.get("device")
            if node_id and node_id not in path_nodes:
                path_nodes.append(str(node_id))
            if hop.get("status") in ("DROP", "FAIL", "ERROR", "BLOCKED"):
                drop_device = str(node_id) if node_id else drop_device
        if not drop_device and packet_walk.get("drop_node"):
            drop_device = str(packet_walk["drop_node"])

    # Priority ranking for Fault-Cone inclusion:
    # 1. Devices with active deterministic rule findings (highest priority!)
    # 2. Drop device from packet walk
    # 3. Direct graph neighbors of drop device on the failing path
    # 4. Cut-set endpoints
    scored: Dict[str, Tuple[int, int, str]] = {}

    def _bump(dev: str, score: int) -> None:
        if dev not in campus.devices:
            return
        prev = scored.get(dev, (0, 0, dev))
        finding_cnt = len(per_device_findings.get(dev) or [])
        scored[dev] = (prev[0] + score, finding_cnt, dev)

    for dev_id, flist in per_device_findings.items():
        if campus.devices[dev_id].tier != "host":
            _bump(dev_id, 100 + 15 * len(flist))
            # Include direct upstream/peer network neighbor of any anomalous device (e.g. Access -> Dist)
            if campus.graph.graph.has_node(dev_id):
                for nbr in campus.graph.graph.neighbors(dev_id):
                    if nbr in campus.devices and campus.devices[nbr].tier in ("distribution", "core"):
                        _bump(str(nbr), 45)
        else:
            _bump(dev_id, 80 + 10 * len(flist))

    if drop_device and drop_device in campus.devices:
        _bump(drop_device, 90)
        for nbr in campus.graph.graph.neighbors(drop_device):
            if nbr in campus.devices and campus.devices[nbr].tier != "host":
                _bump(str(nbr), 35)

    for u, v in cut_set:
        if u in campus.devices and campus.devices[u].tier != "host":
            _bump(u, 25)
        if v in campus.devices and campus.devices[v].tier != "host":
            _bump(v, 25)

    for pnode in path_nodes:
        if pnode in campus.devices and campus.devices[pnode].tier != "host":
            _bump(pnode, 15)

    # Guarantee at least anomalous devices are never dropped if <= max_cone_devices
    ranked = sorted(scored.values(), key=lambda x: (-x[0], -x[1], x[2]))
    cone_ids: List[str] = [dev for _, _, dev in ranked[:max_cone_devices]]

    # Fallback: if nothing triggered (healthy or non-rule fault), include path non-host devices
    if not cone_ids:
        cone_ids = [
            d for d in path_nodes if d in campus.devices and campus.devices[d].tier != "host"
        ][:max_cone_devices]
    if not cone_ids:
        cone_ids = list(campus.devices.keys())[:max_cone_devices]

    cone_sections: List[str] = []
    cone_findings: List[Dict[str, Any]] = []
    for dev_id in cone_ids:
        rec = campus.devices[dev_id]
        dev_findings = per_device_findings.get(dev_id) or []
        cone_findings.extend(dev_findings)
        trimmed_cli = (
            extract_relevant_context(rec.show_output, dev_findings, context_lines=3, max_lines=max_lines_per_device)
            if rec.show_output.strip()
            else "(no CLI snapshot)"
        )
        header = (
            f"=== CONE DEVICE: {dev_id} "
            f"[{rec.building} | {rec.floor} | tier={rec.tier} | vendor={rec.vendor}] ==="
        )
        cone_sections.append(f"{header}\n{trimmed_cli.strip()}")

    cone_show_outputs = "\n\n".join(cone_sections)
    raw_full_dump = format_raw_campus_dump(campus, max_chars=0)
    raw_chars = len(raw_full_dump)
    cone_chars = len(cone_show_outputs)
    raw_tokens = estimate_tokens(raw_full_dump)
    cone_tokens = estimate_tokens(cone_show_outputs)
    reduction_pct = round(100.0 * (1.0 - (cone_chars / max(1, raw_chars))), 2)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "campus_summary": campus.get_hierarchy_summary(),
        "cone_devices": cone_ids,
        "cone_device_metadata": [
            {
                "device_id": d,
                "building": campus.devices[d].building,
                "floor": campus.devices[d].floor,
                "tier": campus.devices[d].tier,
                "vendor": campus.devices[d].vendor,
            }
            for d in cone_ids
        ],
        "cone_show_outputs": cone_show_outputs,
        "cone_findings": cone_findings,
        "packet_walk": packet_walk,
        "cut_set": [list(edge) for edge in cut_set],
        "drop_device": drop_device,
        "compression": {
            "total_campus_devices": len(campus.devices),
            "cone_device_count": len(cone_ids),
            "raw_campus_chars": raw_chars,
            "cone_chars": cone_chars,
            "raw_est_tokens": raw_tokens,
            "cone_est_tokens": cone_tokens,
            "token_reduction_pct": reduction_pct,
        },
        "slicer_latency_ms": elapsed_ms,
    }


def build_campus_chat_messages(
    case_data: Dict[str, Any],
    fault_cone: Optional[Dict[str, Any]] = None,
    raw_show_outputs: Optional[str] = None,
    rag_snippets: Optional[List[Dict[str, Any]]] = None,
    system_prompt: str = CAMPUS_SYSTEM_PROMPT,
) -> List[Dict[str, str]]:
    """Build ChatML messages for Campus Diagnosis (either Fault-Cone or Raw Dump)."""
    if fault_cone is not None:
        payload: Dict[str, Any] = {
            "case_id": str(case_data.get("case_id", "CAMPUS-CASE")),
            "symptom": str(case_data.get("symptom", "")),
            "topology_note": str(case_data.get("topology_note", "")),
            "campus_scale": {
                "total_devices": fault_cone["compression"]["total_campus_devices"],
                "buildings": fault_cone["campus_summary"]["building_count"],
                "sliced_cone_devices": fault_cone["cone_devices"],
            },
            "fault_cone_cli": fault_cone["cone_show_outputs"],
            "deterministic_findings": fault_cone["cone_findings"],
        }
        if fault_cone.get("drop_device"):
            payload["packet_walk_drop_device"] = fault_cone["drop_device"]
    else:
        payload = {
            "case_id": str(case_data.get("case_id", "CAMPUS-CASE")),
            "symptom": str(case_data.get("symptom", "")),
            "topology_note": str(case_data.get("topology_note", "")),
            "campus_cli_dump": raw_show_outputs or "",
        }

    if rag_snippets:
        payload["offline_rag_cli_references"] = [
            {
                "vendor": s.get("vendor", "cisco_ios"),
                "topic": s.get("topic", ""),
                "syntax_reference": s.get("content", ""),
            }
            for s in rag_snippets
        ]

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": (
                "Diagnose the following multi-building enterprise campus incident and output ONLY "
                "the required JSON object with ordered per-device fixes:\n\n"
                + json.dumps(payload, indent=2, ensure_ascii=False)
            ),
        },
    ]


def verify_campus_device_fixes(
    raw_output: str,
    case_data: Dict[str, Any],
    campus: Optional[CampusTopology] = None,
    reference_cli_corpus: Optional[str] = None,
) -> Dict[str, Any]:
    """Global Campus CEGIS Verifier & 0.0–5.0 RLVR Reward Scorer.

    Validates:
      1. Strict JSON schema + ordered `device_fixes` structure (1.0 pt)
      2. Verbatim `cli_evidence_quote` grounding in campus CLI outputs (1.0 pt)
      3. Per-device CEGIS Guard + Global Full-Campus Digital Twin Zero Collateral
         Regression check (`Delta R`: healthy building/floor pairs MUST NOT regress) (1.0 pt)
      4. Exact OSI Layer accuracy (1.0 pt)
      5. Combined Target Device + Expected CLI Remediation Coverage (1.0 pt)
    """
    result: Dict[str, Any] = {
        "case_id": str(case_data.get("case_id", "CAMPUS-CASE")),
        "schema_ok": False,
        "quote_ok": False,
        "guard_ok": False,
        "zero_regression_ok": True,
        "layer_ok": False,
        "device_coverage": 0.0,
        "cli_coverage": 0.0,
        "guard_violations": [],
        "regressed_flows": [],
        "restored_flows": [],
        "total_reward": 0.0,
        "strict_pass": False,
    }

    try:
        parsed = clean_json_response(raw_output)
    except Exception as exc:
        result["parse_error"] = str(exc)
        return result

    required_keys = set(CAMPUS_DIAGNOSIS_JSON_SCHEMA["required"])
    device_fixes = parsed.get("device_fixes")
    affected_devices = parsed.get("affected_devices")
    ver_cmds = parsed.get("verification_commands")
    conf = parsed.get("confidence_score")
    osi = str(parsed.get("osi_layer", "")).strip()

    device_fixes_valid = (
        isinstance(device_fixes, list)
        and len(device_fixes) >= 1
        and all(
            isinstance(item, dict)
            and isinstance(item.get("order"), int)
            and item["order"] >= 1
            and isinstance(item.get("device"), str)
            and bool(item["device"].strip())
            and isinstance(item.get("commands"), list)
            and len(item["commands"]) >= 1
            and all(isinstance(c, str) and bool(c.strip()) for c in item["commands"])
            for item in device_fixes
        )
    )

    schema_ok = (
        required_keys.issubset(parsed.keys())
        and isinstance(parsed.get("case_id"), str)
        and isinstance(parsed.get("root_cause"), str)
        and len(parsed["root_cause"].strip()) >= 8
        and osi in VALID_OSI_LAYERS
        and isinstance(conf, (int, float))
        and not isinstance(conf, bool)
        and 0.0 <= float(conf) <= 1.0
        and isinstance(parsed.get("cli_evidence_quote"), str)
        and len(parsed["cli_evidence_quote"].strip()) >= 4
        and isinstance(affected_devices, list)
        and len(affected_devices) >= 1
        and device_fixes_valid
        and isinstance(ver_cmds, list)
        and len(ver_cmds) >= 1
        and isinstance(parsed.get("deterministic_agreement"), bool)
    )
    result["schema_ok"] = schema_ok

    # 2. Verbatim quote check against full campus CLI corpus
    corpus = reference_cli_corpus
    if corpus is None and campus is not None:
        corpus = format_raw_campus_dump(campus, max_chars=0)
    corpus = corpus or str(case_data.get("show_outputs", ""))
    quote = str(parsed.get("cli_evidence_quote", "")).strip()
    norm_quote = re.sub(r"\s+", " ", quote).lower()
    norm_corpus = re.sub(r"\s+", " ", corpus).lower()
    quote_ok = bool(norm_quote and len(norm_quote) >= 4 and norm_quote in norm_corpus)
    result["quote_ok"] = quote_ok

    # 3. Per-device CEGIS Guard + Global Full-Campus Reachability Diff (Delta R)
    all_violations: List[str] = []
    existing_subnets = list(case_data.get("existing_subnets") or [])
    ordered_fixes = (
        sorted(device_fixes, key=lambda x: int(x.get("order", 999)))
        if device_fixes_valid
        else []
    )
    all_cmds_flat: List[str] = []
    predicted_devices: Set[str] = set()

    for step in ordered_fixes:
        dev = str(step["device"]).strip()
        cmds = [str(c).strip() for c in step["commands"]]
        predicted_devices.add(dev.lower())
        all_cmds_flat.extend(cmds)

        # Validate per-device commands with CEGIS guard (only Cisco IOS / IOS-XE devices use IOS grammar)
        dev_vendor = (
            campus.devices[dev].vendor
            if (campus is not None and dev in campus.devices)
            else str(case_data.get("vendor", "cisco_ios"))
        )
        if dev_vendor.startswith("cisco"):
            g_res = RemediationConstraintGuard.verify_remediation_bundle(cmds, existing_subnets=existing_subnets)
            if not g_res.get("verified", False):
                for v in g_res.get("violations") or []:
                    all_violations.append(f"[{dev}] {v}")
        # Check forbidden destructive commands on healthy uplinks
        for cmd in cmds:
            if re.search(r"^\s*shutdown\s*$", cmd, re.IGNORECASE):
                if "no shutdown" not in " ".join(cmds).lower():
                    all_violations.append(
                        f"[{dev}] Destructive bare 'shutdown' without recovery risks collateral outage"
                    )

    # Full-Campus Digital Twin Pre-Change Reachability Diff (Delta R)
    zero_regression_ok = True
    if campus is not None and ordered_fixes:
        before_mat = campus.graph.compute_reachability_matrix()
        staged_graph = campus.graph.clone()
        for step in ordered_fixes:
            dev = str(step["device"]).strip()
            if staged_graph.graph.has_node(dev):
                staged_graph.apply_cli_commands(step["commands"], target_device=dev)
        after_mat = staged_graph.compute_reachability_matrix()

        before_pairs = {
            f"{p['src']}->{p['dst']}": bool(p.get("reachable"))
            for p in (before_mat.get("pairs") or [])
        }
        after_pairs = {
            f"{p['src']}->{p['dst']}": bool(p.get("reachable"))
            for p in (after_mat.get("pairs") or [])
        }
        regressed = [k for k, was_ok in before_pairs.items() if was_ok and not after_pairs.get(k, False)]
        restored = [k for k, was_ok in before_pairs.items() if (not was_ok) and after_pairs.get(k, False)]
        result["regressed_flows"] = regressed
        result["restored_flows"] = restored
        if regressed:
            zero_regression_ok = False
            all_violations.append(
                f"[CAMPUS-DELTA-R] Collateral regression on {len(regressed)} healthy flow(s): "
                + ", ".join(regressed[:3])
            )

    guard_ok = bool(device_fixes_valid) and len(all_violations) == 0 and zero_regression_ok
    result["guard_violations"] = all_violations
    result["zero_regression_ok"] = zero_regression_ok
    result["guard_ok"] = guard_ok

    # 4. OSI Layer accuracy
    expected_layer = str(case_data.get("osi_layer", "")).strip()
    layer_ok = (osi.lower() == expected_layer.lower()) if expected_layer else (osi in VALID_OSI_LAYERS)
    result["layer_ok"] = layer_ok

    # 5. Target device & expected CLI token coverage
    expected_devices = [str(d).strip().lower() for d in (case_data.get("expected_devices") or []) if str(d).strip()]
    if expected_devices:
        dev_hits = sum(1 for d in expected_devices if d in predicted_devices)
        device_cov = dev_hits / len(expected_devices)
    else:
        device_cov = 1.0 if predicted_devices else 0.0

    expected_tokens = [str(t).strip().lower() for t in (case_data.get("expected_cli_tokens") or []) if str(t).strip()]
    joined_cmds = "\n".join(all_cmds_flat).lower()
    if expected_tokens:
        tok_hits = sum(1 for tok in expected_tokens if tok in joined_cmds)
        cli_cov = tok_hits / len(expected_tokens)
    else:
        cli_cov = 1.0 if all_cmds_flat else 0.0

    result["device_coverage"] = round(device_cov, 3)
    result["cli_coverage"] = round(cli_cov, 3)

    combined_cov = 0.45 * device_cov + 0.55 * cli_cov
    total_reward = (
        (1.0 if schema_ok else 0.0)
        + (1.0 if quote_ok else 0.0)
        + (1.0 if guard_ok else 0.0)
        + (1.0 if layer_ok else 0.0)
        + combined_cov
    )
    result["total_reward"] = round(total_reward, 3)
    result["strict_pass"] = bool(
        schema_ok
        and quote_ok
        and guard_ok
        and zero_regression_ok
        and layer_ok
        and device_cov >= 0.5
        and cli_cov >= 0.65
        and total_reward >= 4.2
    )
    result["parsed"] = parsed
    return result


def campus_from_property_graph(graph: NetworkPropertyGraph) -> CampusTopology:
    """Wrap any existing NetworkPropertyGraph into a CampusTopology so Fault-Cone slicing works universally."""
    campus = CampusTopology(name=graph.name or "Active-Topology")
    campus.graph = graph
    for n, d in graph.graph.nodes(data=True):
        if d.get("node_type") != "device":
            continue
        dtype = str(d.get("device_type", "Switch"))
        low_t = dtype.lower()
        default_tier = (
            "core"
            if ("router" in low_t or "firewall" in low_t or "cloud" in low_t)
            else ("distribution" if "dist" in n.lower() else ("access" if "switch" in low_t else "host"))
        )
        intfs_list = [dict(v, name=k) for k, v in graph.device_interfaces.get(n, {}).items()]
        # Build synthetic show output from live graph state so deterministic rules can also inspect it
        lines = [f"! {n} ({dtype})"]
        for iname, idata in graph.device_interfaces.get(n, {}).items():
            st = idata.get("status", "up")
            ip_str = idata.get("ip") or "unassigned"
            lines.append(f"{iname:<20} {ip_str:<16} YES manual {st:<10} {st}")
            if idata.get("is_trunk"):
                allowed = ",".join(str(x) for x in (idata.get("allowed_vlans") or [1]))
                lines.append(f"{iname} on 802.1q trunking native vlan {idata.get('native_vlan', 1)} allowed {allowed}")
        rec = CampusDeviceRecord(
            device_id=n,
            device_type=dtype,
            building=str(d.get("building") or "Lab-Main"),
            floor=str(d.get("floor") or "F1"),
            tier=str(d.get("tier") or default_tier),
            vendor=str(d.get("vendor") or "cisco_ios"),
            model=str(d.get("model") or ""),
            show_output="\n".join(lines),
            interfaces=intfs_list,
            acls=list(graph.device_acls.get(n, [])),
            default_gateway=d.get("default_gateway"),
            ip=d.get("ip"),
            subnet_mask=d.get("subnet_mask"),
            vlan=d.get("vlan"),
        )
        campus.devices[n] = rec

    for u, v, edata in graph.graph.edges(data=True):
        if edata.get("relation") == "member_of":
            continue
        campus.links.append(
            {
                "dev_a": u,
                "intf_a": edata.get("intf_a", "Gi0/1"),
                "dev_b": v,
                "intf_b": edata.get("intf_b", "Gi0/1"),
                "is_trunk": bool(edata.get("is_trunk", False)),
                "status": str(edata.get("status", "up")),
            }
        )
    return campus


def _demo_access_cli(dev_id: str, bldg: str, floor: str, access_vlan: int, native_vlan: int = 99, allowed: str = "10,20,30,40,99") -> str:
    return (
        f"! {dev_id} ({bldg} {floor} Access Switch)\n"
        f"{dev_id}# show interfaces status\n"
        f"Port      Name               Status       Vlan       Duplex  Speed Type\n"
        f"Gi0/1     Uplink-Dist        connected    trunk      a-full a-1000 1000BaseSX\n"
        f"Fa0/1     {bldg}-{floor}-WS01   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"Fa0/2     {bldg}-{floor}-WS02   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"Fa0/3     {bldg}-{floor}-AP01   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"{dev_id}# show interfaces trunk\n"
        f"Port        Mode         Encapsulation  Status        Native vlan\n"
        f"Gi0/1       on           802.1q         trunking      {native_vlan}\n"
        f"Port        Vlans allowed on trunk\n"
        f"Gi0/1       {allowed}\n"
        f"{dev_id}# show spanning-tree vlan {access_vlan}\n"
        f"  Root ID    Priority    24586  (CORE-R1)\n"
        f"  Bridge ID  Priority    32778  ({dev_id})\n"
    )


def _demo_dist_cli(dev_id: str, bldg: str, ospf_ip: str, svi_vlan: int, svi_ip: str, peer_ip: str, native_vlan: int = 99, allowed_g3: str = "10,20,30,40,99", ospf_state: str = "FULL/DR") -> str:
    return (
        f"! {dev_id} ({bldg} MDF Distribution Switch)\n"
        f"{dev_id}# show ip interface brief\n"
        f"Interface              IP-Address      OK? Method Status                Protocol\n"
        f"GigabitEthernet0/1     {ospf_ip:<15} YES manual up                    up\n"
        f"Vlan{svi_vlan:<18} {svi_ip:<15} YES manual up                    up\n"
        f"{dev_id}# show interfaces trunk\n"
        f"Port        Mode         Encapsulation  Status        Native vlan\n"
        f"Gi0/2       on           802.1q         trunking      {native_vlan}\n"
        f"Gi0/3       on           802.1q         trunking      {native_vlan}\n"
        f"Gi0/4       on           802.1q         trunking      {native_vlan}\n"
        f"Gi0/5       on           802.1q         trunking      {native_vlan}\n"
        f"Port        Vlans allowed on trunk\n"
        f"Gi0/2       10,20,30,40,99\n"
        f"Gi0/3       {allowed_g3}\n"
        f"Gi0/4       10,20,30,40,99\n"
        f"Gi0/5       10,20,30,40,99\n"
        f"{dev_id}# show ip ospf neighbor\n"
        f"Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
        f"10.255.0.1        1   {ospf_state:<15} 00:00:34    {peer_ip:<15} GigabitEthernet0/1\n"
        f"{dev_id}# show etherchannel summary\n"
        f"1      Po1(SU)         LACP      Te0/1(P)    Te0/2(P)\n"
    )


def _demo_core_cli(dev_id: str, loopback: str, peers: List[Tuple[str, str, str]]) -> str:
    nbr_lines = "\n".join(
        f"10.255.1.{i}        1   {state:<15} 00:00:35    {ip:<15} {intf}"
        for i, (ip, intf, state) in enumerate(peers, 1)
    )
    return (
        f"! {dev_id} (Campus Core Router - Data Center MDF)\n"
        f"{dev_id}# show ip interface brief\n"
        f"Interface              IP-Address      OK? Method Status                Protocol\n"
        f"Loopback0              {loopback:<15} YES manual up                    up\n"
        f"GigabitEthernet0/1     10.0.1.1        YES manual up                    up\n"
        f"GigabitEthernet0/2     10.0.2.1        YES manual up                    up\n"
        f"GigabitEthernet0/3     10.0.3.1        YES manual up                    up\n"
        f"{dev_id}# show ip ospf neighbor\n"
        f"Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
        f"{nbr_lines}\n"
        f"{dev_id}# show ip route ospf\n"
        f"O    10.10.0.0/16 [110/2] via 10.0.1.2, GigabitEthernet0/1\n"
        f"O    10.20.0.0/16 [110/2] via 10.0.2.2, GigabitEthernet0/2\n"
        f"O    10.30.0.0/16 [110/2] via 10.0.3.2, GigabitEthernet0/3\n"
    )


def build_demo_campus_scenario(scenario: str = "trunk_pruned") -> Dict[str, Any]:
    """Build an interactive 21-device (3 Buildings x 4 Floors) Enterprise Campus Twin with realistic faults.

    Scenarios:
      - 'trunk_pruned': VLAN 20 pruned on Bldg-B Floor-2 trunk (DIST-B Gi0/3 <-> ACC-B-F2 Gi0/1).
      - 'native_vlan_mismatch': Native VLAN mismatch on Bldg-A Floor-3 trunk (DIST-A VLAN 99 vs ACC-A-F3 VLAN 1).
      - 'ospf_area_mismatch': OSPF adjacency stuck in EXSTART on Bldg-C uplink (CORE-R1 <-> DIST-C).
      - 'healthy': All 21 devices operational baseline.
    """
    sc = (scenario or "trunk_pruned").strip().lower()
    if sc not in {"trunk_pruned", "native_vlan_mismatch", "ospf_area_mismatch", "healthy"}:
        sc = "trunk_pruned"

    devices: List[Dict[str, Any]] = []
    links: List[Dict[str, Any]] = []

    core_r1_peers = [
        ("10.0.1.2", "GigabitEthernet0/1", "FULL/BDR"),
        ("10.0.2.2", "GigabitEthernet0/2", "FULL/BDR"),
        ("10.0.3.2", "GigabitEthernet0/3", "EXSTART/BDR" if sc == "ospf_area_mismatch" else "FULL/BDR"),
    ]
    devices.append(
        {
            "device_id": "CORE-R1",
            "device_type": "Router",
            "building": "Bldg-Core",
            "floor": "MDF",
            "tier": "core",
            "vendor": "cisco_ios",
            "model": "Catalyst 8500",
            "interfaces": [
                {"name": "Gi0/1", "ip": "10.0.1.1", "subnet_mask": "255.255.255.252", "status": "up"},
                {"name": "Gi0/2", "ip": "10.0.2.1", "subnet_mask": "255.255.255.252", "status": "up"},
                {"name": "Gi0/3", "ip": "10.0.3.1", "subnet_mask": "255.255.255.252", "status": "down" if sc == "ospf_area_mismatch" else "up"},
                {"name": "Gi0/4", "ip": "10.99.0.1", "subnet_mask": "255.255.255.0", "vlan": 40, "status": "up"},
            ],
            "static_routes": [
                {"network": "10.10.0.0", "mask": "255.255.0.0", "next_hop": "10.0.1.2"},
                {"network": "10.20.0.0", "mask": "255.255.0.0", "next_hop": "10.0.2.2"},
                {"network": "10.30.0.0", "mask": "255.255.0.0", "next_hop": "10.0.3.2"},
            ],
            "show_output": _demo_core_cli("CORE-R1", "10.255.0.1", core_r1_peers),
        }
    )
    devices.append(
        {
            "device_id": "CORE-R2",
            "device_type": "Router",
            "building": "Bldg-Core",
            "floor": "MDF",
            "tier": "core",
            "vendor": "arista_eos",
            "model": "Arista 7280R3",
            "interfaces": [
                {"name": "Gi0/1", "ip": "10.0.11.1", "subnet_mask": "255.255.255.252", "status": "up"},
                {"name": "Gi0/2", "ip": "10.0.12.1", "subnet_mask": "255.255.255.252", "status": "up"},
                {"name": "Gi0/3", "ip": "10.0.13.1", "subnet_mask": "255.255.255.252", "status": "up"},
            ],
            "show_output": _demo_core_cli(
                "CORE-R2",
                "10.255.0.2",
                [
                    ("10.0.11.2", "GigabitEthernet0/1", "FULL/BDR"),
                    ("10.0.12.2", "GigabitEthernet0/2", "FULL/BDR"),
                    ("10.0.13.2", "GigabitEthernet0/3", "FULL/BDR"),
                ],
            ),
        }
    )
    devices.append(
        {
            "device_id": "DC-SRV-01",
            "device_type": "Server",
            "building": "Bldg-Core",
            "floor": "DC",
            "tier": "host",
            "vendor": "linux_frr",
            "model": "Enterprise Blade",
            "ip": "10.99.0.10",
            "subnet_mask": "255.255.255.0",
            "default_gateway": "10.99.0.1",
            "vlan": 40,
            "interfaces": [{"name": "Eth0", "ip": "10.99.0.10", "subnet_mask": "255.255.255.0", "vlan": 40, "status": "up"}],
            "show_output": "! DC-SRV-01 (Central Data Center ERP/DHCP Server)\nip addr: 10.99.0.10/24 gw 10.99.0.1\n",
        }
    )
    links.append({"dev_a": "CORE-R1", "intf_a": "Gi0/4", "dev_b": "DC-SRV-01", "intf_b": "Eth0", "is_trunk": False, "vlan": 40, "status": "up"})
    links.append({"dev_a": "CORE-R1", "intf_a": "Gi0/0", "dev_b": "CORE-R2", "intf_b": "Gi0/0", "is_trunk": True, "status": "up"})

    bldg_specs = [
        ("Bldg-A", "DIST-A", "10.0.1.2", "10.0.1.1", 10, "10.10.10.1", "Gi0/1", "cisco_ios"),
        ("Bldg-B", "DIST-B", "10.0.2.2", "10.0.2.1", 20, "10.20.20.1", "Gi0/2", "cisco_ios"),
        ("Bldg-C", "DIST-C", "10.0.3.2", "10.0.3.1", 30, "10.30.30.1", "Gi0/3", "juniper_junos"),
    ]

    for bldg, dist_id, dist_ip, core_peer, bldg_vlan, svi_ip, core_intf, vendor in bldg_specs:
        is_b_prune = sc == "trunk_pruned" and dist_id == "DIST-B"
        is_c_ospf = sc == "ospf_area_mismatch" and dist_id == "DIST-C"
        allowed_g3_list = [10, 30, 40, 99] if is_b_prune else [10, 20, 30, 40, 99]
        allowed_g3_str = ",".join(str(x) for x in allowed_g3_list)

        dist_cli = _demo_dist_cli(
            dist_id,
            bldg,
            dist_ip,
            bldg_vlan,
            svi_ip,
            core_peer,
            native_vlan=99,
            allowed_g3=allowed_g3_str,
            ospf_state="EXSTART/DR" if is_c_ospf else "FULL/DR",
        )
        if is_b_prune:
            dist_cli += "\n%SW_VLAN-4-PRUNED: VLAN 20 pruned from trunk GigabitEthernet0/3\n"
        if is_c_ospf:
            dist_cli += "\n%OSPF-4-ERRRCV: Received invalid packet: mismatch area ID from 10.0.3.1 on GigabitEthernet0/1\n"

        devices.append(
            {
                "device_id": dist_id,
                "device_type": "Switch",
                "building": bldg,
                "floor": "MDF",
                "tier": "distribution",
                "vendor": vendor,
                "model": "Catalyst 9300" if vendor == "cisco_ios" else "Juniper EX4400",
                "interfaces": [
                    {"name": "Gi0/1", "ip": dist_ip, "subnet_mask": "255.255.255.252", "status": "down" if is_c_ospf else "up"},
                    {"name": f"Vlan{bldg_vlan}", "ip": svi_ip, "subnet_mask": "255.255.255.0", "vlan": bldg_vlan, "status": "up"},
                    {"name": "Gi0/2", "is_trunk": True, "native_vlan": 99, "allowed_vlans": [10, 20, 30, 40, 99], "status": "up"},
                    {"name": "Gi0/3", "is_trunk": True, "native_vlan": 99, "allowed_vlans": allowed_g3_list, "status": "up"},
                    {"name": "Gi0/4", "is_trunk": True, "native_vlan": 99, "allowed_vlans": [10, 20, 30, 40, 99], "status": "up"},
                    {"name": "Gi0/5", "is_trunk": True, "native_vlan": 99, "allowed_vlans": [10, 20, 30, 40, 99], "status": "up"},
                ],
                "show_output": dist_cli,
            }
        )
        links.append(
            {
                "dev_a": "CORE-R1",
                "intf_a": core_intf,
                "dev_b": dist_id,
                "intf_b": "Gi0/1",
                "is_trunk": False,
                "status": "down" if is_c_ospf else "up",
            }
        )

        # 4 Floor Access Switches per Building (12 total)
        b_letter = bldg.split("-")[1]
        for fl_idx in range(1, 5):
            floor = f"F{fl_idx}"
            acc_id = f"ACC-{b_letter}-{floor}"
            dist_port = f"Gi0/{fl_idx + 1}"
            is_a_mismatch = sc == "native_vlan_mismatch" and acc_id == "ACC-A-F3"
            acc_native = 1 if is_a_mismatch else 99
            acc_cli = _demo_access_cli(acc_id, bldg, floor, bldg_vlan, native_vlan=acc_native)
            if is_a_mismatch:
                acc_cli += "\n%CDP-4-NATIVE_VLAN_MISMATCH: Native VLAN mismatch discovered on GigabitEthernet0/1 (1), with DIST-A GigabitEthernet0/4 (99).\n"

            devices.append(
                {
                    "device_id": acc_id,
                    "device_type": "Switch",
                    "building": bldg,
                    "floor": floor,
                    "tier": "access",
                    "vendor": "cisco_ios",
                    "model": "Catalyst 2960-X",
                    "vlan": bldg_vlan,
                    "interfaces": [
                        {"name": "Gi0/1", "is_trunk": True, "native_vlan": acc_native, "allowed_vlans": [10, 20, 30, 40, 99], "status": "up"},
                        {"name": "Fa0/1", "vlan": bldg_vlan, "status": "up"},
                    ],
                    "show_output": acc_cli,
                }
            )
            link_st = "mismatch" if is_a_mismatch else ("down" if (is_b_prune and fl_idx == 2) else "up")
            links.append(
                {
                    "dev_a": dist_id,
                    "intf_a": dist_port,
                    "dev_b": acc_id,
                    "intf_b": "Gi0/1",
                    "is_trunk": True,
                    "status": link_st,
                }
            )

    # 3 Representative Floor Workstations (one per building -> 21 total devices)
    host_specs = [
        ("PC-A-F3", "Bldg-A", "F3", "ACC-A-F3", "10.10.10.25", "10.10.10.1", 10),
        ("PC-B-F2", "Bldg-B", "F2", "ACC-B-F2", "10.20.20.25", "10.20.20.1", 20),
        ("PC-C-F3", "Bldg-C", "F3", "ACC-C-F3", "10.30.30.25", "10.30.30.1", 30),
    ]
    for hid, bldg, floor, acc_sw, hip, hgw, hvlan in host_specs:
        devices.append(
            {
                "device_id": hid,
                "device_type": "Host",
                "building": bldg,
                "floor": floor,
                "tier": "host",
                "vendor": "cisco_ios",
                "model": "Workstation PC",
                "ip": hip,
                "subnet_mask": "255.255.255.0",
                "default_gateway": hgw,
                "vlan": hvlan,
                "interfaces": [{"name": "Fa0", "ip": hip, "subnet_mask": "255.255.255.0", "vlan": hvlan, "status": "up"}],
                "show_output": f"! {hid} ({bldg} {floor} Host)\nIPv4 Address: {hip}/24\nDefault Gateway: {hgw}\n",
            }
        )
        links.append({"dev_a": acc_sw, "intf_a": "Fa0/1", "dev_b": hid, "intf_b": "Fa0", "is_trunk": False, "vlan": hvlan, "status": "up"})

    scenario_meta = {
        "trunk_pruned": {
            "title": "Bldg-B Floor-2 Trunk VLAN 20 Pruned",
            "symptom": "Workstations on Bldg-B Floor 2 (PC-B-F2) cannot reach DC-SRV-01; Bldg-A and Bldg-C remain healthy.",
            "src_host": "PC-B-F2",
            "dst_host": "DC-SRV-01",
            "suggested_fix_steps": [
                "interface GigabitEthernet0/3",
                "switchport trunk allowed vlan add 20",
                "no shutdown",
            ],
            "target_device": "DIST-B",
        },
        "native_vlan_mismatch": {
            "title": "Bldg-A Floor-3 Native VLAN Mismatch",
            "symptom": "CDP reports Native VLAN mismatch on Bldg-A F3 uplink (DIST-A VLAN 99 vs ACC-A-F3 VLAN 1), isolating PC-A-F3.",
            "src_host": "PC-A-F3",
            "dst_host": "DC-SRV-01",
            "suggested_fix_steps": [
                "interface GigabitEthernet0/1",
                "switchport trunk native vlan 99",
            ],
            "target_device": "ACC-A-F3",
        },
        "ospf_area_mismatch": {
            "title": "Bldg-C Core OSPF Adjacency Stuck (EXSTART)",
            "symptom": "All Bldg-C floors lost cross-building routing to DC-SRV-01; OSPF neighbor on CORE-R1 <-> DIST-C stuck in EXSTART.",
            "src_host": "PC-C-F3",
            "dst_host": "DC-SRV-01",
            "suggested_fix_steps": [
                "interface GigabitEthernet0/1",
                "no shutdown",
            ],
            "target_device": "DIST-C",
        },
        "healthy": {
            "title": "Healthy 21-Device 3-Building Campus Baseline",
            "symptom": "All 3 buildings x 4 floors operational with 100% inter-building reachability.",
            "src_host": "PC-B-F2",
            "dst_host": "DC-SRV-01",
            "suggested_fix_steps": [],
            "target_device": None,
        },
    }[sc]

    return {
        "campus_name": f"Medi-Caps Enterprise Campus ({sc})",
        "scenario": sc,
        "meta": scenario_meta,
        "devices": devices,
        "links": links,
    }
