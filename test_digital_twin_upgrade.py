"""Comprehensive backend verification tests for the Digital Twin overhaul."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import app
from topology_graph import NetworkPropertyGraph

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_topology_after_test():
    """Ensure global active topology stays clean across tests."""
    yield
    client.post("/api/topology/mutate", json={"action": "RESET"})


# ---------------------------------------------------------------------------
# 1. Campus Preset Loading (all 4 scenarios)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "scenario,expect_fault",
    [
        ("trunk_pruned", True),
        ("native_vlan_mismatch", True),
        ("ospf_area_mismatch", True),
        ("healthy", False),
    ],
)
def test_campus_load_all_scenarios(scenario: str, expect_fault: bool):
    """POST /api/topology/campus/load loads 21 devices with campus coords, is_campus=True, and unique edge IDs."""
    resp = client.post("/api/topology/campus/load", json={"scenario": scenario})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["is_campus"] is True
    assert body["campus_scenario"] == scenario
    assert body["campus_summary"] is not None
    assert body["campus_summary"]["total_devices"] == 21
    assert body["campus_meta"] is not None

    rf = body["react_flow"]
    nodes = rf["nodes"]
    edges = rf["edges"]
    assert len(nodes) == 21
    assert len(edges) > 0

    # Unique edge IDs and campus coordinates populated
    edge_ids = [e["id"] for e in edges]
    assert len(edge_ids) == len(set(edge_ids)), "React Flow edge IDs must be unique"

    for node in nodes:
        assert isinstance(node["position"]["x"], (int, float))
        assert isinstance(node["position"]["y"], (int, float))
        data = node["data"]
        assert "rawId" in data
        assert "building" in data
        assert "floor" in data
        assert "vendor" in data

    # Verify GET /api/topology/current reflects loaded campus
    cur = client.get("/api/topology/current").json()
    assert cur["is_campus"] is True
    assert cur["campus_scenario"] == scenario
    assert len(cur["react_flow"]["nodes"]) == 21

    if not expect_fault:
        assert body["has_mismatch"] is False


# ---------------------------------------------------------------------------
# 2. Fault-Cone Slicing + Offline RAG
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "scenario",
    ["trunk_pruned", "native_vlan_mismatch", "ospf_area_mismatch"],
)
def test_campus_slice_compression_findings_and_rag(scenario: str):
    """POST /api/topology/campus/slice shrinks 21 -> <=4 cone devices with >=75% token reduction and RAG hits."""
    load_resp = client.post("/api/topology/campus/load", json={"scenario": scenario})
    assert load_resp.status_code == 200

    slice_resp = client.post(
        "/api/topology/campus/slice",
        json={"max_cone_devices": 4, "include_rag": True},
    )
    assert slice_resp.status_code == 200
    body = slice_resp.json()
    assert body["status"] == "success"

    cone_ids = body["cone_device_ids"]
    assert 1 <= len(cone_ids) <= 4
    assert body["compression"]["total_campus_devices"] == 21
    assert body["compression"]["cone_device_count"] <= 4
    assert body["compression"]["token_reduction_pct"] >= 75.0
    assert body["slicer_latency_ms"] >= 0

    assert isinstance(body["cone_findings"], list)
    assert len(body["cone_findings"]) >= 1
    assert isinstance(body["rag_references"], list)
    assert len(body["rag_references"]) >= 1


# ---------------------------------------------------------------------------
# 3. Mutations: MOVE_NODE, UPDATE_DEVICE, UPDATE_LINK, parallel MultiGraph IDs
# ---------------------------------------------------------------------------

def test_mutate_move_node_and_update_device():
    """MOVE_NODE persists coordinates and UPDATE_DEVICE updates IP, VLAN, and status."""
    client.post("/api/topology/mutate", json={"action": "RESET"})

    # Move Host-A
    move_resp = client.post(
        "/api/topology/mutate",
        json={"action": "MOVE_NODE", "id": "Host-A", "x": 420.5, "y": 310.25},
    )
    assert move_resp.status_code == 200
    move_body = move_resp.json()
    assert move_body["status"] == "success"
    host_node = next(n for n in move_body["react_flow"]["nodes"] if n["data"]["rawId"] == "Host-A")
    assert host_node["position"]["x"] == pytest.approx(420.5)
    assert host_node["position"]["y"] == pytest.approx(310.25)

    # Update Host-A IP, VLAN, and status
    upd_resp = client.post(
        "/api/topology/mutate",
        json={
            "action": "UPDATE_DEVICE",
            "id": "Host-A",
            "ip": "10.99.10.55/24",
            "vlan": 20,
            "status": "down",
        },
    )
    assert upd_resp.status_code == 200
    upd_body = upd_resp.json()
    host_after = next(n for n in upd_body["react_flow"]["nodes"] if n["data"]["rawId"] == "Host-A")
    assert host_after["data"]["ip"].startswith("10.99.10.55")
    assert host_after["data"]["vlan"] in (20, "VLAN 20")
    assert host_after["data"]["status"] == "down"


def test_mutate_update_link_clears_native_vlan_mismatch():
    """UPDATE_LINK native_vlan sync clears native VLAN mismatch anomaly on default baseline."""
    reset_body = client.post("/api/topology/mutate", json={"action": "RESET"}).json()
    assert reset_body["has_mismatch"] is True

    # Sync native VLAN across SW1 <-> SW2 trunk
    upd_resp = client.post(
        "/api/topology/mutate",
        json={
            "action": "UPDATE_LINK",
            "dev_a": "SW1",
            "dev_b": "SW2",
            "is_trunk": True,
            "native_vlan": 1,
            "status": "up",
        },
    )
    assert upd_resp.status_code == 200
    upd_body = upd_resp.json()
    assert upd_body["status"] == "success"
    assert upd_body["has_mismatch"] is False


def test_parallel_multigraph_links_have_unique_react_flow_edge_ids():
    """Parallel links between the same pair of devices produce unique React Flow edge IDs."""
    g = NetworkPropertyGraph()
    g.add_device("SW1", "Switch")
    g.add_device("SW2", "Switch")
    g.add_link("SW1", "Gi0/1", "SW2", "Gi0/1", is_trunk=True, native_vlan=1, allowed_vlans=[1, 10])
    g.add_link("SW1", "Gi0/2", "SW2", "Gi0/2", is_trunk=True, native_vlan=1, allowed_vlans=[1, 20])

    rf = g.to_react_flow()
    edge_ids = [e["id"] for e in rf["edges"]]
    assert len(edge_ids) == 2
    assert len(set(edge_ids)) == 2, f"Duplicate edge IDs found: {edge_ids}"


# ---------------------------------------------------------------------------
# 4. Import CLI (show cdp neighbors + running-config)
# ---------------------------------------------------------------------------

def test_import_cli_parses_cdp_and_running_config():
    """POST /api/topology/import-cli materializes devices/links from pasted CDP & running-config."""
    cli_sample = """
hostname CORE-SW1
!
interface GigabitEthernet0/1
 description Uplink to DIST-SW1
 switchport mode trunk
 switchport trunk native vlan 1
 switchport trunk allowed vlan 10,20
!
CORE-SW1#show cdp neighbors
Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID
DIST-SW1         Gig 0/1           145             S I    WS-C3750  Gig 0/1
ACC-SW1          Gig 0/2           120             S I    WS-C2960  Gig 0/24
""".strip()

    resp = client.post("/api/topology/import-cli", json={"cli_text": cli_sample})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["is_campus"] is False

    node_ids = {n["data"]["rawId"] for n in body["react_flow"]["nodes"]}
    assert "CORE-SW1" in node_ids
    assert "DIST-SW1" in node_ids
    assert "ACC-SW1" in node_ids

    edge_ids = [e["id"] for e in body["react_flow"]["edges"]]
    assert len(edge_ids) == len(set(edge_ids))


def test_import_cli_rejects_empty_text():
    """POST /api/topology/import-cli returns HTTP 400 on unrecognizable text."""
    resp = client.post("/api/topology/import-cli", json={"cli_text": "hello world nothing here"})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 5. Pre-Change CEGIS Diff (stage vs commit vs block unsafe CLI)
# ---------------------------------------------------------------------------

def test_pre_change_diff_stage_commit_and_block_unsafe():
    """POST /api/topology/pre-change-diff verifies staged delta, commits valid fix, and blocks unsafe CLI."""
    # Load baseline with native VLAN mismatch
    client.post("/api/topology/mutate", json={"action": "RESET"})

    # 1) Stage valid fix (commit=False) -> should NOT mutate active twin yet
    valid_fix = [
        "interface Gi0/1",
        "switchport trunk native vlan 1",
    ]
    stage_resp = client.post(
        "/api/topology/pre-change-diff",
        json={"fix_steps": valid_fix, "commit": False, "target_device": "SW2"},
    )
    assert stage_resp.status_code == 200
    stage_body = stage_resp.json()
    assert stage_body["committed"] is False
    diff = stage_body["impact_diff"]
    assert "guard_verified" in diff
    assert "delta_pct" in diff
    assert "pre_reachability_pct" in diff
    assert "post_reachability_pct" in diff
    assert diff["guard_verified"] is True
    assert diff["safe_to_commit"] is True
    # Active topology should still have the mismatch before commit
    assert stage_body["has_mismatch"] is True

    # 2) Block unsafe CLI (bare shutdown) even with commit=True
    unsafe_fix = [
        "interface Gi0/1",
        "shutdown",
    ]
    block_resp = client.post(
        "/api/topology/pre-change-diff",
        json={"fix_steps": unsafe_fix, "commit": True, "target_device": "SW1"},
    )
    assert block_resp.status_code == 200
    block_body = block_resp.json()
    assert block_body["status"] == "blocked"
    assert block_body["committed"] is False
    assert block_body["impact_diff"]["safe_to_commit"] is False
    assert block_body["impact_diff"]["guard_verified"] is False
    assert block_body["has_mismatch"] is True

    # 3) Commit valid fix (commit=True) -> mutates active twin
    commit_resp = client.post(
        "/api/topology/pre-change-diff",
        json={"fix_steps": valid_fix, "commit": True, "target_device": "SW2"},
    )
    assert commit_resp.status_code == 200
    commit_body = commit_resp.json()
    assert commit_body["status"] == "success"
    assert commit_body["committed"] is True
    assert commit_body["has_mismatch"] is False


# ---------------------------------------------------------------------------
# LLM-to-Digital-Twin JSON topology generation
# ---------------------------------------------------------------------------

import json as _json
import server as _server
from topology_graph import (
    extract_topology_json_from_llm_output,
    is_llm_topology_request,
    calculate_relative_distances,
)
from campus_engine import campus_from_property_graph, extract_fault_cone

_LLM_PROMPT = "Build the most complex topology you can spanning multiple buildings"


def _llm_json(buildings=("Building-1", "HQ", "Engineering", "Data-Center")):
    nodes = [
        {"id": "CORE-R1", "type": "router", "ip": "10.0.0.1/30", "building": "Core-MDF", "floor": "MDF", "tier": "core", "vendor": "Cisco", "model": "Catalyst 9500"},
        {"id": "CORE-R2", "type": "Router", "ip": "10.0.0.5/30", "building": "Core-MDF", "floor": "MDF", "tier": "core"},
        {"id": "FW1", "type": "firewall", "ip": "10.0.1.1/24", "tier": "core", "building": "Core-MDF"},
    ]
    links = [{"source": "CORE-R1", "target": "CORE-R2", "is_trunk": False}, {"source": "CORE-R1", "target": "FW1"}]
    for i, b in enumerate(buildings):
        d, a, h = f"DIST-{i}", f"ACC-{i}", f"PC-{i}"
        nodes += [
            {"id": d, "type": "Switch", "building": b, "floor": "F1", "tier": "distribution", "vendor": "Cisco"},
            {"id": a, "type": "L2 Switch", "building": b, "floor": "F2", "tier": "access"},
            {"id": h, "type": "Workstation", "building": b, "floor": "F2", "tier": "host", "ip": f"192.168.{i}.10/24", "vlan": 10},
        ]
        links += [
            {"source": "CORE-R1", "target": d, "is_trunk": True, "native_vlan": 1, "allowed_vlans": [10, 20, 30], "label": "10G Fiber"},
            {"source": d, "target": a, "is_trunk": True, "allowed_vlans": [10, 20]},
            {"source": a, "target": h},
        ]
    return {"action": "BUILD_TOPOLOGY", "layout": "campus", "reason": "test", "nodes": nodes, "links": links}


def test_is_llm_topology_request_defers_open_ended_prompts():
    assert is_llm_topology_request(_LLM_PROMPT)
    assert is_llm_topology_request("Design an enterprise network for a campus with redundancy")
    assert not is_llm_topology_request("build a star topology")
    assert not is_llm_topology_request("build a campus network with 3 routers and 4 switches")
    assert not is_llm_topology_request("reset the topology")
    # open-ended prompt must NOT be hijacked by the pre-LLM baked-in 5-node default
    g = NetworkPropertyGraph()
    assert _server.detect_and_execute_topology_intent(_LLM_PROMPT, g, [], "") is None


def test_extract_valid_multi_building_json():
    text = "Here is my design.\n```topology-json\n" + _json.dumps(_llm_json()) + "\n```\nDone."
    m = extract_topology_json_from_llm_output(text)
    assert m and m["action"] == "BUILD_TOPOLOGY" and m["layout"] == "campus"
    types = {n["type"] for n in m["nodes"]}
    assert types <= {"Router", "Switch", "Host", "Server", "Firewall", "AccessPoint", "Cloud"}
    assert next(n for n in m["nodes"] if n["id"] == "PC-0")["type"] == "Host"
    assert next(n for n in m["nodes"] if n["id"] == "CORE-R1")["model"] == "Catalyst 9500"
    lk = next(l for l in m["links"] if l["target"] == "DIST-0")
    assert lk["allowed_vlans"] == [10, 20, 30] and lk["label"] == "10G Fiber" and lk["is_trunk"]


def test_extract_tolerates_trailing_commas_and_filters_bad_links():
    raw = '```json\n{"nodes":[{"id":"A","type":"Router"},{"id":"a","type":"Router"},{"id":"B","type":"switch"},],' \
          '"links":[{"source":"A","target":"B",},{"source":"A","target":"GHOST"}]}\n```'
    m = extract_topology_json_from_llm_output(raw)
    assert m and [n["id"] for n in m["nodes"]] == ["A", "B"]
    assert len(m["links"]) == 1 and m["layout"] == "hierarchical"


@pytest.mark.parametrize("bad", ["", "no json here", "```json\n{not valid}\n```", '```json\n{"nodes":[{"id":"A"}],"links":[]}\n```'])
def test_extract_rejects_malformed(bad):
    assert extract_topology_json_from_llm_output(bad) is None


def test_build_topology_preserves_metadata_and_campus_layout_no_overlap():
    g = NetworkPropertyGraph()
    m = extract_topology_json_from_llm_output("```topology-json\n" + _json.dumps(_llm_json()) + "\n```")
    assert g.apply_mutation(m)["status"] == "success"
    nd = g.graph.nodes["DIST-1"]
    assert nd["building"] == "HQ" and nd["floor"] == "F1" and nd["tier"] == "distribution" and nd["vendor"] == "Cisco"
    assert g.graph.nodes["CORE-R1"]["model"] == "Catalyst 9500"
    edge = next(d for _, _, d in g.graph.edges("CORE-R1", data=True) if d.get("label"))
    assert edge["allowed_vlans"] == [10, 20, 30] and edge["label"] == "10G Fiber"
    coords = [(d["x"], d["y"]) for _, d in g.graph.nodes(data=True) if d.get("node_type") == "device"]
    assert len(coords) == len(set(coords))
    # buildings occupy disjoint x-ranges
    xs = {}
    for n, d in g.graph.nodes(data=True):
        b = d.get("building")
        if b and b not in ("Core-MDF", "Data-Center"):
            xs.setdefault(b, []).append(d["x"])
    ranges = sorted((min(v), max(v)) for v in xs.values())
    for (_, hi), (lo, _) in zip(ranges, ranges[1:]):
        assert hi < lo
    # Fault-cone slicing works out of the box
    campus = campus_from_property_graph(g)
    assert campus.devices["DIST-2"].building == "Engineering"
    cone = extract_fault_cone(campus, src_host="PC-0", dst_host="PC-3")
    assert cone


def test_campus_layout_many_nodes_per_building_no_overlap():
    nodes = [{"id": f"S{i}", "type": "Switch", "building": "Big", "tier": "access"} for i in range(9)]
    nodes += [{"id": f"H{i}", "type": "Host", "building": "Big", "tier": "host"} for i in range(9)]
    nodes += [{"id": "O1", "type": "Switch", "building": "Other", "tier": "distribution"}]
    pos = calculate_relative_distances(nodes, layout="campus")
    assert len({(p["x"], p["y"]) for p in pos.values()}) == len(nodes)


def test_apply_llm_topology_response_llm_path_and_fallbacks():
    text = "Design:\n```topology-json\n" + _json.dumps(_llm_json()) + "\n```"
    built = _server.apply_llm_topology_response(_LLM_PROMPT, text)
    assert built and built["source"] == "llm" and built["detail"]["is_campus"]
    assert len(built["detail"]["react_flow"]["nodes"]) >= 15
    assert _server._active_campus is not None
    # LLM emits no JSON on multi-building prompt -> 21-device campus twin (not the 5-node default)
    fb = _server.apply_llm_topology_response(_LLM_PROMPT, "I would use a core and some switches.")
    assert fb and fb["source"] == "fallback"
    devs = [n for n, d in _server._active_topology.graph.nodes(data=True) if d.get("node_type") == "device"]
    assert len(devs) == 21
    # non-campus prompt with nothing usable -> no mutation
    assert _server.apply_llm_topology_response("design a network", "no idea") is None


# ---------------------------------------------------------------------------
# LLM topology extraction + topology_source (live-issue fixes)
# ---------------------------------------------------------------------------
_LLM_NODES = (
    '[{"id":"CORE-R1","type":"Router","building":"A","tier":"core"},'
    '{"id":"DIST-A","type":"Switch","building":"A","tier":"distribution"},'
    '{"id":"ACC-A","type":"Switch","building":"A","tier":"access"},'
    '{"id":"PC-A","type":"Host","building":"A","tier":"host"}]'
)


def test_extract_topology_action_tag_with_other_blocks():
    from topology_graph import extract_topology_json_from_llm_output as ex
    text = (
        "Summary.\n```cisco\ninterface Gi0/1\n no shutdown\n```\n"
        "```topology-action\n{\"layout\":\"campus\",\"nodes\":" + _LLM_NODES +
        ",\"links\":[{\"source\":\"CORE-R1\",\"target\":\"DIST-A\",\"is_trunk\":true}]}\n```\nmore {prose}"
    )
    m = ex(text)
    assert m and len(m["nodes"]) == 4 and m["links"][0]["source"] == "CORE-R1"
    assert m["layout"] == "campus"


def test_extract_topology_json_tag_and_aliases():
    from topology_graph import extract_topology_json_from_llm_output as ex
    text = (
        "```topology-json\n{\"devices\":" + _LLM_NODES +
        ",\"edges\":[{\"from\":\"CORE-R1\",\"to\":\"DIST-A\"},{\"src\":\"DIST-A\",\"dst\":\"ACC-A\"}]}\n```"
    )
    m = ex(text)
    assert m and len(m["links"]) == 2 and m["links"][1]["target"] == "ACC-A"


def test_extract_missing_links_autosynthesized():
    from topology_graph import extract_topology_json_from_llm_output as ex
    m = ex("```topology-json\n{\"nodes\":" + _LLM_NODES + "}\n```")
    assert m and len(m["nodes"]) == 4
    ids = {n["id"] for n in m["nodes"]}
    assert len(m["links"]) >= 3
    assert all(l["source"] in ids and l["target"] in ids for l in m["links"])


def test_topology_source_llm_then_campus_preset():
    import server
    from fastapi.testclient import TestClient
    text = "```topology-json\n{\"nodes\":" + _LLM_NODES + ",\"links\":[{\"source\":\"CORE-R1\",\"target\":\"DIST-A\"}]}\n```"
    info = server.apply_llm_topology_response("build the most complex topology spanning buildings", text)
    assert info and info["source"] == "llm"
    assert server._build_topology_response()["topology_source"] == "llm"
    client = TestClient(server.app)
    r = client.post("/api/topology/campus/load", json={"scenario": "trunk_pruned"})
    assert r.status_code == 200
    assert server._build_topology_response()["topology_source"] == "campus_preset"
