"""First-class Digital Twin tool suite for the NetSage Copilot (native Ollama tool-calling).

The main LLM drives the live Digital Twin through 8 tools:
inspect (``twin_get_state``), construct (``twin_build_topology``), customize
(``twin_edit_device`` / ``twin_edit_link``), trace (``twin_trace_packet``),
slice (``twin_slice_fault_cone``), verify (``twin_verify_fix``) and load demo
presets (``twin_load_preset``).

Tools never import ``server`` (no circular import). They operate through a
``state_api`` dict of callables supplied by the host:

    get_topology() -> NetworkPropertyGraph
    set_topology(graph, source=, title=, campus=, scenario=, meta=) -> None   # replace live graph
    refresh_campus() -> None            # re-wrap campus view (if buildings present) after edits
    mark_custom() -> None               # topology_source baseline/campus_preset -> custom
    get_campus() -> Optional[CampusTopology]
    get_campus_meta() -> dict
    get_selection() -> {"node_id":..., "edge_id":...}
    get_state_meta() -> {"source","title","packet_walk","fault_cone"}
    set_packet_walk(walk) / set_fault_cone(cone)
    load_campus_preset(scenario) -> None
    reset_baseline() -> None
    build_response() -> dict            # full topology payload (react_flow etc.)
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional

from topology_graph import (
    NetworkPropertyGraph,
    _balanced_json_objects,
    _loads_lenient,
    _normalize_twin_type,
    _synthesize_links_for_nodes,
    calculate_relative_distances,
)

DEVICE_TYPES = ["Router", "Switch", "Host", "Server", "Firewall", "AccessPoint", "Cloud"]
LAYOUTS = ["campus", "hierarchical", "star", "mesh", "ring"]
PRESETS = {
    "campus_trunk_pruned": "trunk_pruned",
    "campus_native_vlan": "native_vlan_mismatch",
    "campus_ospf": "ospf_area_mismatch",
    "campus_healthy": "healthy",
    "baseline": None,
}

_NODE_PROPS = {
    "id": {"type": "string", "description": "Unique device id, e.g. CORE-R1, DIST-A, ACC-A-F1, PC-A-F1"},
    "type": {"type": "string", "enum": DEVICE_TYPES},
    "ip": {"type": "string", "description": "IPv4 with optional /prefix, e.g. 10.1.10.1/24"},
    "vlan": {"type": "integer"},
    "building": {"type": "string", "description": "e.g. Bldg-A (enables campus layout)"},
    "floor": {"type": "string"},
    "tier": {"type": "string", "enum": ["core", "distribution", "access", "host"]},
    "vendor": {"type": "string", "description": "cisco_ios | juniper | arista | ..."},
    "model": {"type": "string"},
    "gw": {"type": "string", "description": "Default gateway for hosts/servers"},
    "status": {"type": "string", "enum": ["up", "down"]},
    "label": {"type": "string"},
}
_LINK_PROPS = {
    "source": {"type": "string"},
    "target": {"type": "string"},
    "is_trunk": {"type": "boolean"},
    "native_vlan": {"type": "integer"},
    "allowed_vlans": {"type": "array", "items": {"type": "integer"}},
    "status": {"type": "string", "enum": ["up", "down"]},
    "label": {"type": "string"},
}


def _fn(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required or []},
        },
    }


TWIN_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    _fn(
        "twin_get_state",
        "Read the live Digital Twin: devices, links, health/faults, active fault cone, active packet walk and the user's selected node/edge.",
        {"focus_device": {"type": "string", "description": "Optional device id to return only that device and its neighbours"}},
    ),
    _fn(
        "twin_build_topology",
        "Construct ANY custom topology from scratch (replaces the live twin). Design rich, realistic nodes and links; "
        "set building/floor/tier on nodes for multi-building campuses.",
        {
            "nodes": {"type": "array", "items": {"type": "object", "properties": _NODE_PROPS, "required": ["id", "type"]}},
            "links": {"type": "array", "items": {"type": "object", "properties": _LINK_PROPS, "required": ["source", "target"]}},
            "layout": {"type": "string", "enum": LAYOUTS},
            "title": {"type": "string"},
        },
        ["nodes"],
    ),
    _fn(
        "twin_edit_device",
        "Add, update or remove ONE device on the live twin (incremental customization).",
        {
            "action": {"type": "string", "enum": ["add", "update", "remove"]},
            "id": {"type": "string"},
            "type": {"type": "string", "enum": DEVICE_TYPES},
            "ip": {"type": "string"},
            "vlan": {"type": "integer"},
            "building": {"type": "string"},
            "floor": {"type": "string"},
            "tier": {"type": "string"},
            "vendor": {"type": "string"},
            "model": {"type": "string"},
            "status": {"type": "string", "enum": ["up", "down"]},
        },
        ["action", "id"],
    ),
    _fn(
        "twin_edit_link",
        "Add, update (trunk/native VLAN/allowed VLANs/shut/no-shut) or remove a link between two existing devices.",
        {"action": {"type": "string", "enum": ["add", "update", "remove"]}, **_LINK_PROPS},
        ["action", "source", "target"],
    ),
    _fn(
        "twin_trace_packet",
        "Run a hop-by-hop L1-L4 packet walk between two devices; returns the hop trace and exact drop layer/reason.",
        {
            "src": {"type": "string"},
            "dst": {"type": "string"},
            "protocol": {"type": "string", "enum": ["icmp", "tcp", "udp"]},
            "dst_port": {"type": "integer"},
        },
        ["src", "dst"],
    ),
    _fn(
        "twin_slice_fault_cone",
        "Slice the multi-device topology down to the 2-4 devices responsible for an outage and fetch offline multi-vendor RAG references.",
        {"symptom_device": {"type": "string"}, "symptom_text": {"type": "string"}},
    ),
    _fn(
        "twin_verify_fix",
        "CEGIS pre-change check: stage CLI commands on a cloned twin, diff reachability and run the constraint guard. "
        "Only commits when commit=true AND it is safe.",
        {
            "target_device": {"type": "string"},
            "cli_commands": {"type": "array", "items": {"type": "string"}},
            "commit": {"type": "boolean"},
        },
        ["target_device", "cli_commands"],
    ),
    _fn(
        "twin_load_preset",
        "Load a built-in demo twin. ONLY call when the user explicitly asks for a preset/demo/baseline.",
        {"preset": {"type": "string", "enum": list(PRESETS.keys())}},
        ["preset"],
    ),
]

TOOL_NAMES = [t["function"]["name"] for t in TWIN_TOOL_DEFINITIONS]

TEXT_TOOL_GUIDE = (
    "TOOL USE (text mode): you cannot call tools natively, so emit ONE fenced block per action and the studio executes it:\n"
    "```tool-call\n"
    '{"tool": "twin_build_topology", "arguments": {"title": "...", "layout": "campus", "nodes": [{"id": "CORE-R1", "type": "Router", "ip": "10.0.0.1/24", "building": "Bldg-Core", "tier": "core"}, ...], '
    '"links": [{"source": "CORE-R1", "target": "DIST-A", "is_trunk": true}, ...]}}\n'
    "```\n"
    "Tools: " + ", ".join(TOOL_NAMES) + ". Types: " + "|".join(DEVICE_TYPES) + ". "
    "Keep each node on one compact line. Never output prose JSON outside the fence."
)


# --------------------------------------------------------------------------- helpers
def _ok(tool: str, summary: str, **extra: Any) -> Dict[str, Any]:
    out = {"ok": True, "tool": tool, "summary": summary, "topology_changed": False,
           "topology_payload": None, "packet_walk": None, "fault_cone": None, "result": {}}
    out.update(extra)
    return out


def _err(tool: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "tool": tool, "summary": message, "topology_changed": False,
            "topology_payload": None, "packet_walk": None, "fault_cone": None, "result": {"error": message}}


def _device_ids(g: NetworkPropertyGraph) -> List[str]:
    return [n for n, d in g.graph.nodes(data=True) if d.get("node_type") == "device"]


def _device_summary(g: NetworkPropertyGraph, nid: str) -> Dict[str, Any]:
    d = g.graph.nodes[nid]
    ip = None
    vlan = d.get("vlan")
    for _iname, idata in (g.device_interfaces.get(nid) or {}).items():
        if idata.get("ip") and not ip:
            ip = idata.get("cidr") or idata.get("ip")
        if vlan is None and idata.get("vlan") and not idata.get("is_trunk"):
            vlan = idata.get("vlan")
    out = {
        "id": nid, "type": d.get("device_type"), "ip": ip or d.get("ip") or "", "vlan": vlan,
        "building": d.get("building") or "", "floor": d.get("floor") or "", "tier": d.get("tier") or "",
        "vendor": d.get("vendor") or "cisco_ios", "model": d.get("model") or "",
        "status": str(d.get("status", "up")).lower(),
    }
    return out


def _links(g: NetworkPropertyGraph) -> List[Dict[str, Any]]:
    out = []
    for u, v, _k, ed in g.graph.edges(data=True, keys=True):
        if ed.get("relation") != "physical_link":
            continue
        out.append({
            "source": u, "target": v, "is_trunk": bool(ed.get("is_trunk")),
            "native_vlan": ed.get("native_vlan", 1), "allowed_vlans": list(ed.get("allowed_vlans") or []),
            "status": str(ed.get("status", "up")).lower(), "label": ed.get("label") or ed.get("link_type") or "",
        })
    return out


def _edge_id(g: NetworkPropertyGraph, u: str, v: str) -> str:
    return f"e-{u.lower().replace(' ', '-')}-{v.lower().replace(' ', '-')}"


def _to_int(val: Any) -> Optional[int]:
    try:
        return int(re.sub(r"[^0-9]", "", str(val))) if val not in (None, "") else None
    except Exception:
        return None


def normalize_topology_spec(
    nodes: Any, links: Any = None, layout: Optional[str] = None
) -> Dict[str, Any]:
    """Normalize a model-authored node/link spec (aliases tolerated). Raises ValueError when unusable."""
    if not isinstance(nodes, list):
        raise ValueError("'nodes' must be a list of device objects")
    clean_nodes: List[Dict[str, Any]] = []
    seen: set = set()
    for raw in nodes:
        if isinstance(raw, str):
            raw = {"id": raw}
        if not isinstance(raw, dict):
            continue
        nid = str(raw.get("id") or raw.get("name") or raw.get("device_id") or "").strip()
        if not nid or nid.lower() in seen:
            continue
        seen.add(nid.lower())
        nd: Dict[str, Any] = {"id": nid, "type": _normalize_twin_type(raw.get("type") or raw.get("device_type") or nid)}
        for k in ("ip", "building", "floor", "tier", "vendor", "model", "gw", "label"):
            if raw.get(k) not in (None, ""):
                nd[k] = str(raw[k])
        v = _to_int(raw.get("vlan"))
        if v is not None:
            nd["vlan"] = v
        st = str(raw.get("status") or "").lower()
        if st in ("up", "down"):
            nd["status"] = st
        if raw.get("x") is not None and raw.get("y") is not None:
            try:
                nd["x"], nd["y"] = int(raw["x"]), int(raw["y"])
            except (TypeError, ValueError):
                pass
        clean_nodes.append(nd)
    if not clean_nodes:
        raise ValueError("no valid nodes (each needs an 'id')")

    id_map = {n["id"].lower(): n["id"] for n in clean_nodes}
    clean_links: List[Dict[str, Any]] = []
    seen_l: set = set()
    for raw in (links if isinstance(links, list) else []):
        if not isinstance(raw, dict):
            continue
        a = id_map.get(str(raw.get("source") or raw.get("from") or raw.get("src") or raw.get("dev_a") or "").strip().lower())
        b = id_map.get(str(raw.get("target") or raw.get("to") or raw.get("dst") or raw.get("dev_b") or "").strip().lower())
        if not a or not b or a == b:
            continue
        key = (a, b, str(raw.get("label") or ""))
        if key in seen_l:
            continue
        seen_l.add(key)
        lk: Dict[str, Any] = {"source": a, "target": b, "is_trunk": bool(raw.get("is_trunk", False))}
        lk["native_vlan"] = _to_int(raw.get("native_vlan")) or 1
        av = raw.get("allowed_vlans")
        if isinstance(av, list):
            vals = [x for x in (_to_int(i) for i in av) if x is not None]
            if vals:
                lk["allowed_vlans"] = vals
        if raw.get("label"):
            lk["label"] = str(raw["label"])
        st = str(raw.get("status") or "").lower()
        if st in ("up", "down"):
            lk["status"] = st
        clean_links.append(lk)
    synthesized = False
    if not clean_links and len(clean_nodes) > 1:
        clean_links = _synthesize_links_for_nodes(clean_nodes)
        synthesized = True

    lay = str(layout or "").lower().strip()
    if any(n.get("building") for n in clean_nodes):
        lay = "campus"
    elif lay not in LAYOUTS:
        lay = "hierarchical"
    return {"nodes": clean_nodes, "links": clean_links, "layout": lay, "synthesized_links": synthesized}


# --------------------------------------------------------------------------- tools
def _tool_get_state(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    g: NetworkPropertyGraph = api["get_topology"]()
    ids = _device_ids(g)
    links = _links(g)
    focus = args.get("focus_device")
    if focus:
        fid = g._resolve_node_id(focus)
        if not fid:
            return _err("twin_get_state", f"Device '{focus}' not found. Known: {', '.join(ids[:30])}")
        links = [l for l in links if fid in (l["source"], l["target"])]
        keep = {fid} | {l["source"] for l in links} | {l["target"] for l in links}
        ids = [i for i in ids if i in keep]
    health = g.analyze_health()
    meta = api["get_state_meta"]()
    sel = api["get_selection"]()
    cone = meta.get("fault_cone") or {}
    walk = meta.get("packet_walk") or {}
    device_type_counts: Dict[str, int] = {}
    for i in ids:
        dtype = str(g.graph.nodes[i].get("device_type") or "device").strip().lower()
        device_type_counts[dtype] = device_type_counts.get(dtype, 0) + 1
    result = {
        "title": meta.get("title"), "topology_source": meta.get("source"),
        "node_count": len(ids), "device_count": len(ids), "link_count": len(links),
        "device_type_counts": dict(sorted(device_type_counts.items())),
        "devices": [_device_summary(g, i) for i in ids],
        "links": links,
        "health": {
            "has_mismatch": health.get("has_mismatch"), "fault_label": health.get("fault_label"),
            "anomalies": (health.get("anomalies") or [])[:8],
        },
        "active_fault_cone": (cone.get("cone_device_ids") or cone.get("cone_devices") or []) if cone else [],
        "active_packet_walk": (
            {"src": walk.get("src"), "dst": walk.get("dst"), "delivered": walk.get("delivered"),
             "drop_layer": walk.get("drop_layer"), "drop_reason": walk.get("drop_reason")} if walk else None
        ),
        "selected": sel,
    }
    return _ok("twin_get_state", f"Twin has {len(ids)} devices and {len(links)} links"
               + (f"; fault: {health.get('fault_label')}" if health.get("has_mismatch") else "; healthy"), result=result)


def _tool_build_topology(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    try:
        spec = normalize_topology_spec(args.get("nodes"), args.get("links"), args.get("layout"))
    except ValueError as exc:
        return _err("twin_build_topology", f"Invalid topology: {exc}")
    title = str(args.get("title") or f"Custom topology ({len(spec['nodes'])} devices)")
    g = NetworkPropertyGraph()
    res = g.apply_mutation({"action": "BUILD_TOPOLOGY", "nodes": spec["nodes"], "links": spec["links"], "layout": spec["layout"]})
    if res.get("status") != "success":
        return _err("twin_build_topology", res.get("message", "build failed"))
    for nd in spec["nodes"]:
        if g.graph.has_node(nd["id"]):
            if nd.get("label"):
                g.graph.nodes[nd["id"]]["label"] = nd["label"]
            if nd.get("status"):
                g.graph.nodes[nd["id"]]["status"] = nd["status"]
            if nd.get("vlan") is not None:
                g.graph.nodes[nd["id"]]["vlan"] = nd["vlan"]
    for lk in spec["links"]:
        if lk.get("status") == "down":
            g.apply_mutation({"action": "SET_LINK_STATUS", "source": lk["source"], "target": lk["target"], "status": "down"})
    # Persist computed coordinates so the studio keeps a non-overlapping layout.
    pos = calculate_relative_distances(g.graph, layout=spec["layout"])
    for nid, p in pos.items():
        if g.graph.has_node(nid) and "x" not in g.graph.nodes[nid]:
            g.graph.nodes[nid]["x"], g.graph.nodes[nid]["y"] = p["x"], p["y"]
    campus = None
    if any(n.get("building") for n in spec["nodes"]):
        from campus_engine import campus_from_property_graph
        campus = campus_from_property_graph(g)
    api["set_topology"](g, source="llm", title=title, campus=campus,
                        scenario="llm_generated" if campus else None, meta={"title": title} if campus else {})
    buildings = sorted({n["building"] for n in spec["nodes"] if n.get("building")})
    summary = f"Built '{title}': {len(spec['nodes'])} devices, {len(spec['links'])} links" + (
        f", {len(buildings)} buildings" if buildings else "") + (" (links auto-synthesized)" if spec["synthesized_links"] else "")
    return _ok("twin_build_topology", summary, topology_changed=True,
               result={"title": title, "devices": len(spec["nodes"]), "links": len(spec["links"]),
                       "buildings": buildings, "layout": spec["layout"], "synthesized_links": spec["synthesized_links"]})


def _tool_edit_device(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    g: NetworkPropertyGraph = api["get_topology"]()
    action = str(args.get("action") or "").lower()
    raw_id = str(args.get("id") or "").strip()
    if action not in ("add", "update", "remove") or not raw_id:
        return _err("twin_edit_device", "Need action add|update|remove and a device id")
    existing = g._resolve_node_id(raw_id)
    fields = {k: args[k] for k in ("ip", "vlan", "building", "floor", "tier", "vendor", "model", "status", "gw", "label") if args.get(k) not in (None, "")}
    if action == "add":
        if existing:
            return _err("twin_edit_device", f"Device {existing} already exists; use action=update")
        dtype = _normalize_twin_type(args.get("type") or raw_id)
        res = g.apply_mutation({"action": "ADD_DEVICE", "id": raw_id, "type": dtype, **fields})
        node = g.graph.nodes[raw_id]
        if fields.get("status") in ("up", "down"):
            node["status"] = fields["status"]
        if fields.get("label"):
            node["label"] = fields["label"]
        if fields.get("vlan") is not None:
            node["vlan"] = _to_int(fields["vlan"])
        msg = f"Added {dtype} {raw_id}"
    elif action == "update":
        if not existing:
            return _err("twin_edit_device", f"Device '{raw_id}' not found")
        payload = {"action": "UPDATE_DEVICE", "id": existing, **fields}
        if args.get("type"):
            payload["device_type"] = _normalize_twin_type(args["type"])
        res = g.apply_mutation(payload)
        msg = f"Updated {existing}: " + ", ".join(f"{k}={v}" for k, v in {**fields, **({'type': args['type']} if args.get('type') else {})}.items())
    else:
        if not existing:
            return _err("twin_edit_device", f"Device '{raw_id}' not found")
        res = g.apply_mutation({"action": "REMOVE_DEVICE", "id": existing})
        msg = f"Removed device {existing}"
    if res.get("status") != "success":
        return _err("twin_edit_device", res.get("message", "edit failed"))
    api["mark_custom"]()
    api["refresh_campus"]()
    return _ok("twin_edit_device", msg, topology_changed=True, result={"action": action, "id": existing or raw_id})


def _tool_edit_link(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    g: NetworkPropertyGraph = api["get_topology"]()
    action = str(args.get("action") or "").lower()
    a = g._resolve_node_id(args.get("source"))
    b = g._resolve_node_id(args.get("target"))
    if action not in ("add", "update", "remove"):
        return _err("twin_edit_link", "action must be add|update|remove")
    if not a or not b:
        return _err("twin_edit_link", f"Unknown endpoint(s): {args.get('source')} / {args.get('target')}")
    extras: Dict[str, Any] = {}
    for k in ("is_trunk", "native_vlan", "allowed_vlans", "status", "label"):
        if args.get(k) is not None:
            extras[k] = args[k]
    if action == "add":
        res = g.apply_mutation({"action": "ADD_LINK", "source": a, "target": b,
                                "is_trunk": bool(extras.get("is_trunk", False)),
                                "native_vlan": _to_int(extras.get("native_vlan")) or 1})
        rest = {k: v for k, v in extras.items() if k in ("allowed_vlans", "status", "label")}
        if rest and res.get("status") == "success":
            g.apply_mutation({"action": "UPDATE_LINK", "source": a, "target": b, **rest})
        msg = f"Linked {a} <-> {b}" + (" (trunk)" if extras.get("is_trunk") else "")
    elif action == "update":
        res = g.apply_mutation({"action": "UPDATE_LINK", "source": a, "target": b, **extras})
        bits = ", ".join(f"{k}={v}" for k, v in extras.items())
        msg = f"Updated link {a} <-> {b}: {bits}"
    else:
        res = g.apply_mutation({"action": "REMOVE_LINK", "source": a, "target": b})
        msg = f"Removed link {a} <-> {b}"
    if res.get("status") != "success":
        return _err("twin_edit_link", res.get("message", "link edit failed"))
    api["mark_custom"]()
    return _ok("twin_edit_link", msg, topology_changed=True, result={"action": action, "source": a, "target": b})


def _tool_trace_packet(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    g: NetworkPropertyGraph = api["get_topology"]()
    src = g._resolve_node_id(args.get("src"))
    dst = g._resolve_node_id(args.get("dst"))
    if not src or not dst:
        return _err("twin_trace_packet", f"Unknown endpoint(s): {args.get('src')} / {args.get('dst')}")
    proto = str(args.get("protocol") or "tcp").lower()
    port = _to_int(args.get("dst_port")) or (0 if proto == "icmp" else 80)
    walk = g.simulate_packet_walk(src_node=src, dst_node=dst, protocol=proto, dst_port=port)
    walk = dict(walk)
    walk.setdefault("src", src)
    walk.setdefault("dst", dst)
    walk.setdefault("protocol", proto)
    walk.setdefault("dst_port", port)
    api["set_packet_walk"](walk)
    delivered = bool(walk.get("delivered", walk.get("reachable", False)))
    hops = walk.get("hops") or walk.get("path") or []
    names = [str(h.get("device") or h.get("node") or h.get("id") or h) if isinstance(h, dict) else str(h) for h in hops]
    if delivered:
        summary = f"Traced {src} -> {dst} ({proto.upper()}): DELIVERED in {len(names) or '?'} hops"
    else:
        summary = f"Traced {src} -> {dst} ({proto.upper()}): DROPPED at {walk.get('drop_device') or (names[-1] if names else '?')} - {walk.get('drop_layer')}: {walk.get('drop_reason')}"
    return _ok("twin_trace_packet", summary, packet_walk=walk, result={
        "delivered": delivered, "hops": names, "drop_layer": walk.get("drop_layer"),
        "drop_reason": walk.get("drop_reason"), "drop_device": walk.get("drop_device"),
        "packet_walk_update": {"type": "packet_walk_update", "walk": walk},
    })


def _pick_hosts(g: NetworkPropertyGraph, symptom_device: Optional[str], symptom_text: str) -> tuple:
    hosts = [n for n in _device_ids(g) if str(g.graph.nodes[n].get("device_type", "")).lower() in ("host", "pc")]
    servers = [n for n in _device_ids(g) if str(g.graph.nodes[n].get("device_type", "")).lower() == "server"]
    sd = g._resolve_node_id(symptom_device) if symptom_device else None
    if not sd and symptom_text:
        low = symptom_text.lower()
        named = [n for n in _device_ids(g) if re.search(r"(?<![a-z0-9])" + re.escape(n.lower()) + r"(?![a-z0-9])", low)]
        sd = named[0] if named else None
    src = dst = None
    if sd:
        dtype = str(g.graph.nodes[sd].get("device_type", "")).lower()
        if dtype in ("host", "pc"):
            src = sd
        elif dtype == "server":
            dst = sd
        else:
            bld = g.graph.nodes[sd].get("building")
            same = [h for h in hosts if bld and g.graph.nodes[h].get("building") == bld]
            src = (same or hosts or [None])[0]
    pool_dst = [s for s in servers if s != src] or [h for h in hosts if h != src]
    if dst is None and pool_dst:
        dst = pool_dst[-1] if not servers else servers[0]
    if src is None:
        cand = [h for h in hosts if h != dst]
        src = cand[0] if cand else None
    return src, dst, sd


def _tool_slice_fault_cone(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    from campus_engine import campus_from_property_graph, extract_fault_cone
    from rag_engine import get_rag_engine
    g: NetworkPropertyGraph = api["get_topology"]()
    campus = api["get_campus"]() or campus_from_property_graph(g)
    meta = api["get_campus_meta"]() or {}
    text = str(args.get("symptom_text") or "")
    src, dst, sd = _pick_hosts(g, args.get("symptom_device"), text)
    src = src or meta.get("src_host")
    dst = dst or meta.get("dst_host")
    if not src or not dst:
        return _err("twin_slice_fault_cone", "Need at least two hosts/servers in the twin to slice a fault cone")
    cone = extract_fault_cone(campus, src_host=src, dst_host=dst, protocol="tcp", dst_port=80, max_cone_devices=4)
    cone = dict(cone)
    cone["cone_device_ids"] = list(cone.get("cone_devices") or [])
    rag_hits: List[Dict[str, Any]] = []
    try:
        findings = " ".join(str(f.get("description", "")) for f in (cone.get("cone_findings") or [])[:4])
        q = f"{text} {meta.get('symptom', '')} {findings}".strip() or str(cone.get("cone_show_outputs", ""))[:400]
        if q:
            rag_hits = get_rag_engine().search(q, top_k=3).get("results") or []
    except Exception:
        rag_hits = []
    cone["rag_references"] = rag_hits
    cone["symptom_device"] = sd
    cone["src_host"], cone["dst_host"] = src, dst
    api["set_fault_cone"](cone)
    ids = cone["cone_device_ids"]
    red = cone.get("token_reduction_pct") or cone.get("token_reduction") or cone.get("reduction_pct")
    summary = f"Sliced fault cone: {len(ids)} devices ({', '.join(ids)})" + (f", {red}% token cut" if red else "")
    return _ok("twin_slice_fault_cone", summary, fault_cone=cone, result={
        "cone_device_ids": ids, "token_reduction": red,
        "findings": [str(f.get("description", f))[:200] for f in (cone.get("cone_findings") or [])[:5]],
        "drop_device": cone.get("drop_device"), "drop_reason": cone.get("drop_reason"),
        "rag_snippets": [str(h.get("text") or h.get("snippet") or h.get("title") or h)[:240] for h in rag_hits[:3]],
        "fault_cone_update": {"type": "fault_cone_update", "cone": cone},
    })


def _tool_verify_fix(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    g: NetworkPropertyGraph = api["get_topology"]()
    cmds = args.get("cli_commands") or []
    if isinstance(cmds, str):
        cmds = [c for c in cmds.splitlines() if c.strip()]
    if not cmds:
        return _err("twin_verify_fix", "cli_commands is empty")
    target = g._resolve_node_id(args.get("target_device"))
    if not target:
        return _err("twin_verify_fix", f"Unknown target device '{args.get('target_device')}'")
    impact = g.evaluate_staged_cli_impact(fix_steps=list(cmds), target_device=target)
    committed = False
    if args.get("commit") and impact.get("safe_to_commit"):
        g.apply_cli_commands(list(cmds), target_device=target)
        committed = True
        api["mark_custom"]()
    verdict = "SAFE" if impact.get("safe_to_commit") else "BLOCKED"
    summary = (f"CEGIS {verdict}: reachability {impact['pre_reachability_pct']}% -> {impact['post_reachability_pct']}%, "
               f"{len(impact['regressed_flows'])} regressions, guard {'ok' if impact['guard_verified'] else 'violated'}"
               + (", committed" if committed else ""))
    compact = {k: impact[k] for k in ("pre_reachability_pct", "post_reachability_pct", "delta_pct", "guard_verified",
                                      "guard_violations", "zero_collateral_regression", "safe_to_commit", "target_device")}
    compact["restored_flows"] = [f["flow_id"] for f in impact["restored_flows"][:8]]
    compact["regressed_flows"] = [f["flow_id"] for f in impact["regressed_flows"][:8]]
    compact["committed"] = committed
    return _ok("twin_verify_fix", summary, topology_changed=committed, result=compact)


def _tool_load_preset(args: Dict[str, Any], api: Dict[str, Callable]) -> Dict[str, Any]:
    preset = str(args.get("preset") or "").lower()
    if preset not in PRESETS:
        return _err("twin_load_preset", f"Unknown preset '{preset}'. Use one of: {', '.join(PRESETS)}")
    if PRESETS[preset] is None:
        api["reset_baseline"]()
        msg = "Loaded baseline 4-node enterprise twin"
    else:
        api["load_campus_preset"](PRESETS[preset])
        msg = f"Loaded campus preset '{preset}' (21 devices)"
    return _ok("twin_load_preset", msg, topology_changed=True, result={"preset": preset})


_TOOL_IMPL: Dict[str, Callable] = {
    "twin_get_state": _tool_get_state,
    "twin_build_topology": _tool_build_topology,
    "twin_edit_device": _tool_edit_device,
    "twin_edit_link": _tool_edit_link,
    "twin_trace_packet": _tool_trace_packet,
    "twin_slice_fault_cone": _tool_slice_fault_cone,
    "twin_verify_fix": _tool_verify_fix,
    "twin_load_preset": _tool_load_preset,
}


def execute_twin_tool(name: str, args: Dict[str, Any], state_api: Dict[str, Callable]) -> Dict[str, Any]:
    """Execute one tool. Returns {ok, tool, summary, topology_changed, topology_payload, packet_walk, fault_cone, result}."""
    impl = _TOOL_IMPL.get(name)
    if impl is None:
        return _err(name, f"Unknown tool '{name}'. Available: {', '.join(TOOL_NAMES)}")
    if isinstance(args, str):
        args = _loads_lenient(args) or {}
    if not isinstance(args, dict):
        args = {}
    try:
        out = impl(args, state_api)
    except Exception as exc:  # never let a tool crash the chat stream
        return _err(name, f"{type(exc).__name__}: {exc}")
    if out.get("topology_changed"):
        try:
            out["topology_payload"] = state_api["build_response"]()
        except Exception:
            out["topology_payload"] = None
    return out


def compact_tool_result(res: Dict[str, Any], limit: int = 2400) -> Dict[str, Any]:
    """Small JSON-safe version of a tool result to feed back to the model (no react_flow payloads)."""
    result = res.get("result") or {}
    slim = {k: v for k, v in result.items() if k not in ("packet_walk_update", "fault_cone_update")}
    text = json.dumps(slim, default=str)
    if len(text) > limit:
        slim = {"truncated": True, "preview": text[:limit]}
    return {"ok": res.get("ok"), "tool": res.get("tool"), "summary": res.get("summary"),
            "topology_changed": res.get("topology_changed"), "result": slim}


def tool_call_label(name: str, args: Dict[str, Any]) -> str:
    args = args if isinstance(args, dict) else {}
    if name == "twin_build_topology":
        return f"Building topology ({len(args.get('nodes') or [])} devices)..."
    if name == "twin_edit_device":
        return f"{str(args.get('action', 'edit')).capitalize()} device {args.get('id', '')}..."
    if name == "twin_edit_link":
        return f"{str(args.get('action', 'edit')).capitalize()} link {args.get('source', '')} <-> {args.get('target', '')}..."
    if name == "twin_trace_packet":
        return f"Tracing packet {args.get('src', '?')} -> {args.get('dst', '?')}..."
    if name == "twin_slice_fault_cone":
        return "Slicing fault cone..."
    if name == "twin_verify_fix":
        return f"Verifying fix on {args.get('target_device', '?')}..."
    if name == "twin_load_preset":
        return f"Loading preset {args.get('preset', '')}..."
    return "Reading twin state..."


# --------------------------------------------------------------------------- text fallback
_LEGACY_ACTIONS = {"RESET": ("twin_load_preset", {"preset": "baseline"})}


def _calls_from_obj(obj: Any, fence_tag: str = "") -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    if isinstance(obj, list):
        for it in obj:
            calls.extend(_calls_from_obj(it, fence_tag))
        return calls
    if not isinstance(obj, dict):
        return calls
    name = obj.get("tool") or obj.get("name") or obj.get("function")
    if isinstance(name, dict):  # {"function": {"name":..,"arguments":..}}
        inner = name
        name, obj = inner.get("name"), inner
    if isinstance(name, str) and name in _TOOL_IMPL:
        args = obj.get("arguments") or obj.get("args") or obj.get("parameters") or {}
        if isinstance(args, str):
            args = _loads_lenient(args) or {}
        calls.append({"name": name, "arguments": args if isinstance(args, dict) else {}})
        return calls
    nodes = next((obj[k] for k in ("nodes", "devices") if isinstance(obj.get(k), list)), None)
    if nodes is not None and len(nodes) >= 1:
        links = next((obj[k] for k in ("links", "edges", "connections") if isinstance(obj.get(k), list)), [])
        args = {"nodes": nodes, "links": links}
        if obj.get("layout"):
            args["layout"] = obj["layout"]
        if obj.get("title") or obj.get("reason"):
            args["title"] = obj.get("title") or obj.get("reason")
        calls.append({"name": "twin_build_topology", "arguments": args})
        return calls
    act = str(obj.get("action") or "").upper()
    if act in _LEGACY_ACTIONS:
        n, a = _LEGACY_ACTIONS[act]
        calls.append({"name": n, "arguments": dict(a)})
    return calls


def extract_fallback_tool_calls(text: str) -> List[Dict[str, Any]]:
    """Extract tool calls from plain text for models without native tool_calls support."""
    if not text or not isinstance(text, str):
        return []
    calls: List[Dict[str, Any]] = []
    fenced = False
    pat = r"```[ \t]*([A-Za-z_\-]*)[ \t]*\r?\n(.*?)(?:```|\Z)"
    for m in re.finditer(pat, text, re.DOTALL):
        tag, body = m.group(1).lower(), m.group(2).strip()
        if tag in ("tool-call", "tool_call", "toolcall", "topology-json", "topology_json", "topology-action",
                   "topology_action", "json", "") and body.startswith(("{", "[")):
            obj = _loads_lenient(body)
            if obj is None:
                objs = _balanced_json_objects(body)
                found = [c for o in objs for c in _calls_from_obj(_loads_lenient(o), tag)]
            else:
                found = _calls_from_obj(obj, tag)
            if found:
                fenced = True
                calls.extend(found)
    if not fenced:
        for blob in _balanced_json_objects(text):
            obj = _loads_lenient(blob)
            found = _calls_from_obj(obj)
            if found:
                calls.extend(found)
                break  # largest balanced object wins (blobs are sorted largest-first)
    return calls
