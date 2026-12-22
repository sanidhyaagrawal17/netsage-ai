from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import llm_engine
import server
from twin_tools import execute_twin_tool, extract_fallback_tool_calls

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def _reset():
    server._twin_state_api()["reset_baseline"]()
    yield
    server._twin_state_api()["reset_baseline"]()


def run(name, args, api=None):
    return execute_twin_tool(name, args, api or server._twin_state_api())


SMALL = {
    "title": "Mini LAN",
    "nodes": [
        {"id": "R1", "type": "Router", "ip": "10.0.0.1/24"},
        {"id": "SW1", "type": "Switch"},
        {"id": "PC1", "type": "Host", "ip": "10.0.0.10/24", "gw": "10.0.0.1", "vlan": 10},
        {"id": "SRV1", "type": "Server", "ip": "10.0.0.20/24", "gw": "10.0.0.1"},
    ],
    "links": [
        {"source": "R1", "target": "SW1"},
        {"source": "SW1", "target": "PC1"},
        {"source": "SW1", "target": "SRV1"},
    ],
}


# ---------------- tools ----------------
def test_get_state_baseline():
    res = run("twin_get_state", {})
    assert res["ok"] and res["result"]["device_count"] > 0


def test_build_topology_updates_server_state():
    res = run("twin_build_topology", SMALL)
    assert res["ok"] and res["topology_changed"]
    assert server._topology_source == "llm"
    assert server._topology_title == "Mini LAN"
    assert res["topology_payload"]["topology_title"] == "Mini LAN"
    assert server._active_topology.graph.has_node("PC1")


def test_edit_device_and_link():
    run("twin_build_topology", SMALL)
    r1 = run("twin_edit_device", {"action": "update", "id": "PC1", "ip": "10.0.0.11/24"})
    assert r1["ok"], r1
    r2 = run("twin_edit_link", {"action": "update", "source": "SW1", "target": "PC1", "status": "down"})
    assert r2["ok"], r2
    assert server._topology_source == "llm"


def test_trace_packet_stores_walk():
    run("twin_build_topology", SMALL)
    res = run("twin_trace_packet", {"src": "PC1", "dst": "SRV1", "protocol": "tcp", "dst_port": 80})
    assert res["ok"]
    assert server._active_packet_walk is not None
    assert server._build_topology_response()["active_packet_walk"]["src"] == "PC1"


def test_slice_fault_cone_stores_cone():
    run("twin_load_preset", {"preset": "campus_trunk_pruned"})
    res = run("twin_slice_fault_cone", {"symptom_text": "Hosts in building A cannot reach server"})
    assert res["ok"], res
    assert server._active_fault_cone is not None
    assert server._build_topology_response()["active_fault_cone"]["cone_device_ids"]


def test_verify_fix_runs_cegis():
    run("twin_load_preset", {"preset": "campus_trunk_pruned"})
    res = run("twin_verify_fix", {"cli_commands": ["interface Gi0/1", "switchport trunk allowed vlan add 10"],
                                  "target_device": "CORE-R1"})
    assert res["ok"], res
    assert "pre_reachability_pct" in res["result"]


def test_load_preset_and_baseline():
    res = run("twin_load_preset", {"preset": "campus_healthy"})
    assert res["ok"] and server._active_campus is not None
    assert server._topology_source == "campus_preset"
    res = run("twin_load_preset", {"preset": "baseline"})
    assert res["ok"] and server._active_campus is None and server._topology_source == "baseline"
    assert not run("twin_load_preset", {"preset": "nope"})["ok"]


def test_unknown_tool():
    assert not run("twin_nope", {})["ok"]


def test_state_api_has_all_callables():
    api = server._twin_state_api("PC1", "e-a-b")
    for k in ("get_topology", "set_topology", "refresh_campus", "mark_custom", "get_campus", "get_campus_meta",
              "get_selection", "get_state_meta", "set_packet_walk", "set_fault_cone", "load_campus_preset",
              "reset_baseline", "build_response"):
        assert callable(api[k])
    assert api["get_selection"]() == {"node_id": "PC1", "edge_id": "e-a-b"}


# ---------------- mocked Ollama loop ----------------
class FakeResp:
    def __init__(self, lines, status=200):
        self.status_code = status
        self._lines = lines

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_lines(self):
        return iter([json.dumps(l).encode() if not isinstance(l, (bytes, str)) else l for l in self._lines])


def _collect(monkeypatch, responses, **kw):
    calls = []
    it = iter(responses)

    def fake_post(endpoint, payload):
        calls.append({**payload, 'tools': 'tools' in payload})
        return next(it)

    monkeypatch.setattr(llm_engine, "_post_chat_stream", fake_post)
    events = list(llm_engine.chat_with_twin_tools_stream(
        message="build it", model_name="llama3.1", state_api=server._twin_state_api(), max_rounds=4, **kw))
    return events, calls


def test_native_tool_calls_multi_round(monkeypatch):
    r1 = FakeResp([{"message": {"content": "", "tool_calls": [
        {"function": {"name": "twin_build_topology", "arguments": SMALL}}]}}])
    r2 = FakeResp([{"message": {"content": "", "tool_calls": [
        {"function": {"name": "twin_trace_packet", "arguments": json.dumps({"src": "PC1", "dst": "SRV1"})}}]}}])
    r3 = FakeResp([{"message": {"content": "All good."}}])
    events, calls = _collect(monkeypatch, [r1, r2, r3])
    types = [e["type"] for e in events]
    assert types.count("tool_call") == 2 and types.count("tool_result") == 2
    assert "topology_update" in types and "packet_walk_update" in types
    assert events[-1] == {"type": "token", "token": "All good."}
    assert all(e["ok"] for e in events if e["type"] == "tool_result")
    assert calls[0]["tools"] is True
    assert any(m["role"] == "tool" for m in calls[2]["messages"])
    assert server._topology_title == "Mini LAN"


def test_http_400_falls_back_to_text_tools(monkeypatch):
    block = "```json\n" + json.dumps({"tool": "twin_load_preset", "arguments": {"preset": "campus_healthy"}}) + "\n```"
    assert extract_fallback_tool_calls(block), "fallback extractor must parse fenced call"
    r_400 = FakeResp([], status=400)
    r_text = FakeResp([{"message": {"content": block}}])
    r_final = FakeResp([{"message": {"content": "Loaded."}}])
    events, calls = _collect(monkeypatch, [r_400, r_text, r_final])
    types = [e["type"] for e in events]
    assert "tool_call" in types and "tool_result" in types and "topology_update" in types
    assert calls[0]["tools"] is True and calls[1]["tools"] is False
    assert server._active_campus is not None
    assert events[-1]["token"] == "Loaded."


def test_dedup_repeated_twin_get_state_forces_final_synthesis(monkeypatch):
    import twin_tools

    exec_count = 0
    real_exec = twin_tools.execute_twin_tool

    def counting_exec(name, args, api):
        nonlocal exec_count
        if name == "twin_get_state":
            exec_count += 1
        return real_exec(name, args, api)

    monkeypatch.setattr(twin_tools, "execute_twin_tool", counting_exec)
    r1 = FakeResp([{"message": {"content": "", "tool_calls": [
        {"function": {"name": "twin_get_state", "arguments": {}}},
    ]}}])
    r2 = FakeResp([{"message": {"content": "", "tool_calls": [
        {"function": {"name": "twin_get_state", "arguments": {}}},
    ]}}])
    r_final = FakeResp([{"message": {"content": "Current twin has devices."}}])
    events, calls = _collect(monkeypatch, [r1, r2, r_final])
    types = [e["type"] for e in events]
    assert exec_count == 1
    assert types.count("tool_call") == 1
    assert types.count("tool_result") == 1
    assert calls[-1]["tools"] is False
    assert "".join(e["token"] for e in events if e["type"] == "token") == "Current twin has devices."


def test_pre_tool_narration_is_not_concatenated(monkeypatch):
    r1 = FakeResp([{"message": {"content": "Let me check the current state first...", "tool_calls": [
        {"function": {"name": "twin_get_state", "arguments": {}}},
    ]}}])
    r2 = FakeResp([{"message": {"content": "To fix the VLAN mismatch, check the trunk."}}])
    events, _ = _collect(monkeypatch, [r1, r2])
    tokens = "".join(e["token"] for e in events if e["type"] == "token")
    assert "Let me check" not in tokens
    assert tokens == "To fix the VLAN mismatch, check the trunk."


# ---------------- REST ----------------
def test_clear_endpoint():
    run("twin_load_preset", {"preset": "campus_healthy"})
    data = client.post("/api/topology/clear").json()
    assert data["topology_title"] == "Blank Canvas" and data["topology_source"] == "custom"
    assert data["react_flow"]["nodes"] == []
    assert data["is_campus"] is False and data["active_packet_walk"] is None and data["active_fault_cone"] is None


def test_snapshot_roundtrip():
    run("twin_build_topology", SMALL)
    snap = client.get("/api/topology/snapshot/export").json()
    assert snap["title"] == "Mini LAN" and len(snap["nodes"]) == 4 and len(snap["links"]) == 3
    for n in snap["nodes"]:
        assert n["x"] is not None and n["y"] is not None
    snap["nodes"][0]["x"], snap["nodes"][0]["y"] = 123, 456
    client.post("/api/topology/clear")
    resp = client.post("/api/topology/snapshot/import", json=snap)
    assert resp.status_code == 200
    data = resp.json()
    assert data["topology_title"] == "Mini LAN"
    g = server._active_topology.graph
    assert g.nodes[snap["nodes"][0]["id"]]["x"] == 123 and g.nodes[snap["nodes"][0]["id"]]["y"] == 456
    assert len(data["react_flow"]["nodes"]) >= 4


def test_snapshot_import_without_xy_computes_layout():
    body = {"nodes": [{"id": "A", "type": "Router"}, {"id": "B", "type": "Switch"}],
            "links": [{"source": "A", "target": "B"}]}
    resp = client.post("/api/topology/snapshot/import", json=body)
    assert resp.status_code == 200
    assert server._active_topology.graph.nodes["A"].get("x") is not None


def test_pre_change_diff_cli_commands_alias():
    server._load_campus_preset_internal("trunk_pruned")
    resp = client.post("/api/topology/pre-change-diff",
                       json={"cli_commands": ["interface Gi0/1", "switchport trunk allowed vlan add 10"],
                             "target_device": "CORE-R1"})
    assert resp.status_code == 200 and "impact_diff" in resp.json()
    assert client.post("/api/topology/pre-change-diff", json={}).status_code == 422


def test_packet_walk_and_slice_endpoints_store_state():
    server._load_campus_preset_internal("trunk_pruned")
    hosts = [n for n, d in server._active_topology.graph.nodes(data=True) if d.get("device_type") == "Host"]
    r = client.post("/api/topology/packet-walk", json={"src": hosts[0], "dst": hosts[-1]})
    assert r.status_code == 200 and server._active_packet_walk is not None
    r = client.post("/api/topology/campus/slice", json={"symptom_device": hosts[0], "symptom_text": "cannot reach"})
    assert r.status_code == 200 and server._active_fault_cone is not None
    assert client.get("/api/topology/current").json()["active_fault_cone"] is not None


def test_campus_load_updates_title_and_get_state_exact_counts():
    assert server._topology_title == "Enterprise Baseline"
    resp = client.post("/api/topology/campus/load", json={"scenario": "healthy"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["topology_title"] == "Campus Network · Healthy"
    assert data["topology_title"] != "Enterprise Baseline"
    state = run("twin_get_state", {})
    assert state["ok"]
    r = state["result"]
    assert r["node_count"] == r["device_count"] == len(r["devices"])
    assert r["link_count"] == len(r["links"])
    assert isinstance(r["device_type_counts"], dict)
    assert sum(r["device_type_counts"].values()) == r["node_count"]
    summary = server._twin_ground_truth_summary()
    assert f"node_count={r['node_count']}" in summary
    assert f"link_count={r['link_count']}" in summary
    assert 'title="Campus Network · Healthy"' in summary
    assert "AUTHORITATIVE LIVE TWIN COUNTS" in summary


def test_chat_stream_uses_twin_tools(monkeypatch):
    monkeypatch.setattr(server, "ensure_ollama_running", lambda *a, **k: True)
    monkeypatch.setattr(server, "_prepare_multimodal_inputs", lambda *a, **k: ([], "", "none"))
    seen = {}

    def fake_stream(**kw):
        seen.update(kw)
        yield {"type": "token", "token": "hi"}

    monkeypatch.setattr(server, "chat_with_twin_tools_stream", fake_stream)
    with client.stream("POST", "/api/chat/stream",
                       json={"message": "build a campus with 3 buildings", "selected_node_id": "R1"}) as r:
        body = "".join(r.iter_text())
    assert '"type": "token"' in body and '"type": "done"' in body
    assert "topology_update" not in body
    assert callable(seen["state_api"]["build_response"]) and seen["max_rounds"] == 4
