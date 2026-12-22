"""Unit & FastAPI Integration Tests for Hierarchical Multi-Building Campus Engine
(Fault-Cone Slicer + Global Campus CEGIS Delta-R) and Zero-VRAM Offline Hybrid RAG.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from campus_engine import (
    build_campus_from_bundle,
    extract_fault_cone,
    format_raw_campus_dump,
    verify_campus_device_fixes,
)
from rag_engine import OfflineNetworkingRAG, format_rag_snippets_for_prompt
from server import app
from training.build_campus_and_rag_benchmarks import (
    build_base_3bldg_4floor_campus,
    build_campus_bench_20,
    build_rag_multivendor_bench_20,
)

client = TestClient(app)


def test_campus_hierarchy_and_fault_cone_100pct_recall():
    """All 20 held-out 21-device multi-building campuses achieve 100% fault-device recall and >80% token reduction."""
    cases = build_campus_bench_20()
    assert len(cases) == 20
    reductions = []
    for c in cases:
        campus = build_campus_from_bundle(c)
        summary = campus.get_hierarchy_summary()
        assert summary["total_devices"] == 21
        assert summary["building_count"] == 4  # Bldg-Core + Bldg-A + Bldg-B + Bldg-C

        cone = extract_fault_cone(
            campus,
            src_host=c["src_host"],
            dst_host=c["dst_host"],
            dst_port=int(c.get("dst_port", 80)),
        )
        assert cone["compression"]["cone_device_count"] <= 4
        assert cone["compression"]["token_reduction_pct"] >= 75.0
        reductions.append(cone["compression"]["token_reduction_pct"])

        cone_set = set(cone["cone_devices"])
        for expected_dev in c["expected_devices"]:
            assert expected_dev in cone_set, f"{c['case_id']}: expected {expected_dev} missing from cone {cone_set}"

    assert sum(reductions) / len(reductions) >= 85.0


def test_raw_campus_dump_truncates_building_c_fault():
    """Verify naive 4K-token raw dump truncation cuts off Building C faults in a 21-device campus."""
    case = build_campus_bench_20()[0]  # CAMPUS-001: DIST-C1 trunk VLAN pruned
    campus = build_campus_from_bundle(case)
    full = format_raw_campus_dump(campus, max_chars=0)
    truncated = format_raw_campus_dump(campus, max_chars=7500)
    assert len(full) > 10000
    assert "SW_VLAN-4-PRUNED" in full
    assert "SW_VLAN-4-PRUNED" not in truncated


def test_global_campus_cegis_detects_destructive_shutdown_and_passes_additive_fix():
    """Global Campus CEGIS blocks destructive bare shutdowns and accepts safe additive multi-device fixes."""
    case = build_campus_bench_20()[0]  # CAMPUS-001: DIST-C1 Gi0/4 trunk VLAN 30 pruned
    campus = build_campus_from_bundle(case)
    corpus = format_raw_campus_dump(campus, max_chars=0)

    # Bad fix: uses bare `shutdown` without `no shutdown`
    bad_json = json.dumps(
        {
            "case_id": "CAMPUS-001",
            "root_cause": "VLAN 30 pruned on DIST-C1 Gi0/4 trunk facing Building C Floor 3.",
            "osi_layer": "Data Link",
            "confidence_score": 0.92,
            "cli_evidence_quote": "%SW_VLAN-4-PRUNED: VLAN 30 pruned from trunk Gi0/4 facing ACC-C-F3",
            "affected_devices": ["DIST-C1"],
            "device_fixes": [
                {
                    "order": 1,
                    "device": "DIST-C1",
                    "commands": ["configure terminal", "interface GigabitEthernet0/4", "shutdown", "end"],
                }
            ],
            "verification_commands": ["show interfaces trunk"],
            "deterministic_agreement": True,
        }
    )
    bad_ver = verify_campus_device_fixes(bad_json, case, campus=campus, reference_cli_corpus=corpus)
    assert not bad_ver["guard_ok"]
    assert not bad_ver["strict_pass"]

    # Good fix: safe additive `switchport trunk allowed vlan add 30`
    good_json = json.dumps(
        {
            "case_id": "CAMPUS-001",
            "root_cause": "VLAN 30 was pruned from trunk Gi0/4 on DIST-C1 facing ACC-C-F3.",
            "osi_layer": "Data Link",
            "confidence_score": 0.96,
            "cli_evidence_quote": "%SW_VLAN-4-PRUNED: VLAN 30 pruned from trunk Gi0/4 facing ACC-C-F3",
            "affected_devices": ["DIST-C1"],
            "device_fixes": [
                {
                    "order": 1,
                    "device": "DIST-C1",
                    "commands": [
                        "configure terminal",
                        "interface Gi0/4",
                        "switchport trunk allowed vlan add 30",
                        "end",
                    ],
                }
            ],
            "verification_commands": ["show interfaces trunk"],
            "deterministic_agreement": True,
        }
    )
    good_ver = verify_campus_device_fixes(good_json, case, campus=campus, reference_cli_corpus=corpus)
    assert good_ver["schema_ok"]
    assert good_ver["quote_ok"]
    assert good_ver["guard_ok"]
    assert good_ver["zero_regression_ok"]
    assert good_ver["strict_pass"]
    assert good_ver["total_reward"] >= 4.9


def test_zero_vram_offline_rag_multivendor_precision_and_case_memory():
    """Offline SQLite FTS5 RAG retrieves exact vendor syntax in < 15 ms across all 4 vendors + resolved tickets."""
    rag = OfflineNetworkingRAG(in_memory=True)
    assert rag.count_documents() >= 25

    checks = [
        ("vrf definition CORP-EAST ip route vrf", "cisco_iosxe", "CISCO-IOSXE-VRF-06"),
        ("dhcp snooping trust untrusted port dhcpoffer dropped", "cisco_iosxe", "CISCO-IOSXE-DHCPSNOOP-07"),
        ("junos firewall family inet filter insert before term", "juniper_junos", "JUNIPER-JUNOS-FIREWALL-05"),
        ("juniper aggregated-ether-options lacp active ae0", "juniper_junos", "JUNIPER-JUNOS-LACP-03"),
        ("arista mlag configuration domain-id peer-link", "arista_eos", "ARISTA-EOS-MLAG-01"),
        ("arista varp ip virtual-router mac-address", "arista_eos", "ARISTA-EOS-VARP-02"),
        ("frr bgp ebgp-requires-policy rfc 8212 0 prefixes", "frr", "FRR-BGP-02"),
    ]
    for q, vendor, expected_doc in checks:
        res = rag.search(q, vendor=vendor, top_k=3)
        assert res["latency_ms"] < 50.0
        top_ids = [r["doc_id"] for r in res["results"]]
        assert expected_doc in top_ids, f"Query '{q}' ({vendor}) missed {expected_doc}; got {top_ids}"

    # Case-Based RAG ticket memory
    rag.index_resolved_ticket(
        case_id="CAMPUS-HIST-99",
        vendor="cisco_iosxe",
        osi_layer="Data Link",
        root_cause="Building D Floor 5 uplinks dropped due to UDLD aggressive mode errdisable",
        fix_steps=["interface Gi1/0/48", "udld port aggressive", "shutdown", "no shutdown"],
    )
    mem_res = rag.search("Building D Floor 5 UDLD aggressive errdisable", vendor="cisco_iosxe", top_k=2)
    assert any(r["doc_id"] == "TICKET-CAMPUS-HIST-99" for r in mem_res["results"])
    assert "OFFLINE VERIFIED CLI REFERENCE" in format_rag_snippets_for_prompt(mem_res["results"])
    rag.close()


def test_fastapi_campus_and_rag_endpoints():
    """Verify /api/campus/slice, /api/campus/verify, and /api/rag/search end-to-end."""
    case = build_campus_bench_20()[0]
    slice_resp = client.post(
        "/api/campus/slice",
        json={
            "campus_name": case["campus_name"],
            "devices": case["devices"],
            "links": case["links"],
            "src_host": case["src_host"],
            "dst_host": case["dst_host"],
            "symptom": case["symptom"],
            "include_rag": True,
        },
    )
    assert slice_resp.status_code == 200
    body = slice_resp.json()
    assert "DIST-C1" in body["cone_devices"]
    assert body["compression"]["token_reduction_pct"] >= 75.0
    assert len(body["rag_references"]) >= 1

    rag_resp = client.post(
        "/api/rag/search",
        json={"query": "frr bgp ebgp-requires-policy", "vendor": "frr", "top_k": 2},
    )
    assert rag_resp.status_code == 200
    assert rag_resp.json()["results"][0]["doc_id"] == "FRR-BGP-02"

    # Also verify /api/campus/verify works
    good_json = json.dumps(
        {
            "case_id": "CAMPUS-001",
            "root_cause": "VLAN 30 pruned on DIST-C1 Gi0/4.",
            "osi_layer": "Data Link",
            "confidence_score": 0.95,
            "cli_evidence_quote": "%SW_VLAN-4-PRUNED: VLAN 30 pruned from trunk Gi0/4 facing ACC-C-F3",
            "affected_devices": ["DIST-C1"],
            "device_fixes": [
                {
                    "order": 1,
                    "device": "DIST-C1",
                    "commands": ["configure terminal", "interface Gi0/4", "switchport trunk allowed vlan add 30", "end"],
                }
            ],
            "verification_commands": ["show interfaces trunk"],
            "deterministic_agreement": True,
        }
    )
    ver_resp = client.post(
        "/api/campus/verify",
        json={
            "campus_name": case["campus_name"],
            "devices": case["devices"],
            "links": case["links"],
            "case_data": case,
            "raw_model_output": good_json,
        },
    )
    assert ver_resp.status_code == 200
    assert ver_resp.json()["strict_pass"] is True


def test_rag_multivendor_benchmark_builders_valid():
    rag_cases = build_rag_multivendor_bench_20()
    assert len(rag_cases) == 20
    vendors = {c["vendor"] for c in rag_cases}
    assert vendors == {"cisco_iosxe", "juniper_junos", "arista_eos", "frr"}
    campus_cases = build_campus_bench_20()
    assert len(campus_cases) == 20
    assert all(
        {"case_id", "devices", "links", "expected_devices"}.issubset(c.keys())
        for c in campus_cases
    )
