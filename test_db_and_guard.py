import os
import sqlite3
import tempfile
import unittest

import db
from constraint_guard import RemediationConstraintGuard


class TestResearchUpgrades(unittest.TestCase):
    def test_db_schema_logging_and_cascade(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test_netsage.db")
            db.init_db(db_path=db_path)

            db.upsert_device_interface(
                hostname="R1",
                device_type="router",
                interface_name="GigabitEthernet0/0",
                ip_addr="10.0.1.1",
                subnet_mask="255.255.255.0",
                status="up",
                db_path=db_path,
            )

            run_id = db.log_diagnostic_run(
                case_id="CASE-TEST-01",
                osi_layer="Network",
                severity="HIGH",
                model_used="qwen2.5-coder:3b",
                latency_ms=1.75,
                verified_pass=True,
                findings=[
                    {
                        "rule_id": "OSPF_AREA_MISMATCH",
                        "layer": "Network",
                        "severity": "HIGH",
                        "description": "Area mismatch on Gi0/0",
                        "evidence_snippet": "router ospf 1",
                    }
                ],
                suggested_commands="router ospf 1\n network 10.0.1.0 0.0.0.255 area 0",
                db_path=db_path,
            )
            self.assertIsInstance(run_id, int)
            self.assertGreater(run_id, 0)

            db.log_remediation_review(
                case_id="CASE-TEST-01",
                decision="Approved",
                suggested_commands="router ospf 1\n network 10.0.1.0 0.0.0.255 area 0",
                engineer_notes="Verified",
                db_path=db_path,
            )

            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA foreign_keys = ON;")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table';"
                ).fetchall()
            }
            for expected_table in (
                "Devices",
                "SubnetCatalog",
                "Interfaces",
                "IPConfigs",
                "DiagnosticRuns",
                "DetectedAnomalies",
                "RemediationLogs",
            ):
                self.assertIn(expected_table, tables)

            anomaly_count = conn.execute(
                "SELECT COUNT(*) FROM DetectedAnomalies WHERE run_id = ?;", (run_id,)
            ).fetchone()[0]
            self.assertEqual(anomaly_count, 1)

            conn.execute("DELETE FROM DiagnosticRuns WHERE run_id = ?;", (run_id,))
            conn.commit()
            remaining_anomalies = conn.execute(
                "SELECT COUNT(*) FROM DetectedAnomalies WHERE run_id = ?;", (run_id,)
            ).fetchone()[0]
            self.assertEqual(remaining_anomalies, 0)
            conn.close()

    def test_bcnf_footprint_reduction(self):
        stats = db.measure_bcnf_footprint_reduction(num_snapshots=50, ports_per_switch=24)
        self.assertGreater(stats["flat_bytes"], stats["bcnf_bytes"])
        self.assertGreater(stats["reduction_pct"], 0.0)

    def test_constraint_guard_valid_bundle(self):
        cmds = [
            "interface GigabitEthernet0/1",
            "ip address 10.0.3.1 255.255.255.0",
            "no shutdown",
        ]
        res = RemediationConstraintGuard.verify_remediation_bundle(
            cmds, existing_subnets=["10.0.1.0/24", "10.0.2.0/24"]
        )
        self.assertTrue(res["verified"])
        self.assertTrue(res["rfc1812_disjoint"])
        self.assertTrue(res["cidr_valid"])
        self.assertTrue(res["ios_syntax_valid"])
        self.assertTrue(res["acl_clean"])
        self.assertEqual(res["hallucination_rate"], 0.0)
        self.assertEqual(res["violations"], [])

    def test_constraint_guard_rejects_overlapping_subnet(self):
        cmds = [
            "interface GigabitEthernet0/1",
            "ip address 10.0.1.5 255.255.255.0",
            "no shutdown",
        ]
        res = RemediationConstraintGuard.verify_remediation_bundle(
            cmds, existing_subnets=["10.0.1.0/24"]
        )
        self.assertFalse(res["verified"])
        self.assertFalse(res["rfc1812_disjoint"])
        self.assertTrue(len(res["violations"]) >= 1)

    def test_constraint_guard_rejects_invalid_ios_syntax(self):
        cmds = [
            "interface GigabitEthernet0/1",
            "activate magic-routing-turbo 99",
        ]
        res = RemediationConstraintGuard.verify_remediation_bundle(cmds)
        self.assertFalse(res["verified"])
        self.assertFalse(res["ios_syntax_valid"])
        self.assertGreater(res["hallucination_rate"], 0.0)

    def test_constraint_guard_rejects_acl_shadowing(self):
        cmds = [
            "access-list 101 deny ip any any",
            "access-list 101 permit tcp 10.0.1.0 0.0.0.255 any eq 80",
        ]
        res = RemediationConstraintGuard.verify_remediation_bundle(cmds)
        self.assertFalse(res["verified"])
        self.assertFalse(res["acl_clean"])
        self.assertTrue(len(res["violations"]) >= 1)


class TestDigitalTwinUpgrades(unittest.TestCase):
    def test_analyze_health_custom_topology_and_down_link(self):
        from topology_graph import NetworkPropertyGraph

        g = NetworkPropertyGraph("Custom-Twin")
        g.add_device("R1", "Router", x=200, y=100)
        g.add_device("SW1", "Switch", x=200, y=220)
        g.add_device("PC1", "Host", x=100, y=340)
        g.add_device("PC2", "Host", x=300, y=340)
        g.add_link("R1", "Gi0/1", "SW1", "Gi0/1", is_trunk=True, native_vlan=10)
        g.add_link("SW1", "Fa0/1", "PC1", "Eth0")
        g.add_link("SW1", "Fa0/2", "PC2", "Eth0")

        health = g.analyze_health()
        self.assertFalse(health["has_mismatch"])
        self.assertTrue(health["reachability_l2"]["reachable"])

        # Simulate link down between SW1 and PC2
        g.apply_mutation({"action": "SET_LINK_STATUS", "source": "sw1", "target": "pc2", "status": "down"})
        health_down = g.analyze_health()
        self.assertTrue(health_down["has_mismatch"])
        self.assertFalse(health_down["reachability_l2"]["reachable"])

    def test_case_insensitive_remove_and_cidr_mask(self):
        from topology_graph import NetworkPropertyGraph

        g = NetworkPropertyGraph("Case-Test")
        g.apply_mutation({
            "action": "BUILD_TOPOLOGY",
            "nodes": [
                {"id": "R1", "type": "Router", "ip": "10.0.0.1/30"},
                {"id": "Host-A", "type": "Host", "ip": "10.0.0.2/30"},
            ],
            "links": [{"source": "R1", "target": "Host-A"}],
        })
        self.assertEqual(g.device_interfaces["R1"]["Gi0/1"]["cidr"], "10.0.0.1/30")
        res = g.apply_mutation({"action": "REMOVE_DEVICE", "id": "host-a"})
        self.assertEqual(res["status"], "success")
        self.assertFalse(g.graph.has_node("Host-A"))

    def test_synthesize_topology_from_prompt(self):
        from topology_graph import synthesize_topology_from_prompt

        spec = synthesize_topology_from_prompt(
            "Build a ring topology with 3 routers R1, R2, R3 and 2 switches"
        )
        self.assertIsNotNone(spec)
        self.assertEqual(spec["action"], "BUILD_TOPOLOGY")
        ids = {n["id"] for n in spec["nodes"]}
        self.assertTrue({"R1", "R2", "R3"}.issubset(ids))
        self.assertEqual(len(spec["nodes"]), 5)
        self.assertEqual(len(spec["links"]), 5)


class TestACL5TupleSubsumption(unittest.TestCase):
    def test_acl_broad_wildcard_shadows_narrow_subnet_tcp80(self):
        cmds = [
            "access-list 101 permit tcp 10.0.0.0 0.0.255.255 any eq 80",
            "access-list 101 deny tcp 10.0.1.0 0.0.0.255 any eq 80",
        ]
        res = RemediationConstraintGuard.verify_acl_rule_ordering(cmds)
        self.assertFalse(res["valid"])
        self.assertTrue(res["has_shadowing"])
        self.assertEqual(len(res["shadowed_rules"]), 1)
        self.assertEqual(res["shadowed_rules"][0]["line"], 2)

    def test_acl_protocol_ip_shadows_specific_tcp(self):
        cmds = [
            "access-list 102 permit ip 192.168.10.0 0.0.0.255 any",
            "access-list 102 deny tcp 192.168.10.0 0.0.0.255 any eq 443",
        ]
        res = RemediationConstraintGuard.verify_acl_rule_ordering(cmds)
        self.assertFalse(res["valid"])
        self.assertTrue(res["has_shadowing"])
        self.assertEqual(len(res["shadowed_rules"]), 1)
        self.assertEqual(res["shadowed_rules"][0]["line"], 2)

    def test_acl_disjoint_subnets_and_different_ports_pass(self):
        cmds = [
            "access-list 103 deny tcp 10.0.1.0 0.0.0.255 any eq 80",
            "access-list 103 permit tcp 10.0.1.0 0.0.0.255 any eq 443",
            "access-list 103 permit tcp 10.0.2.0 0.0.0.255 any eq 80",
        ]
        res = RemediationConstraintGuard.verify_acl_rule_ordering(cmds)
        self.assertTrue(res["valid"])
        self.assertFalse(res["has_shadowing"])
        self.assertEqual(res["shadowed_rules"], [])


class TestPacketWalk4Stage(unittest.TestCase):
    def test_stage1_physical_drop_set_link_down(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=False)
        g.apply_mutation({
            "action": "SET_LINK_STATUS",
            "source": "SW1",
            "target": "SW2",
            "status": "down",
        })
        res = g.simulate_packet_walk("Host-A", "Host-B", protocol="tcp", dst_port=80)
        self.assertFalse(res["reachable"])
        self.assertEqual(res["status"], "DROPPED")
        self.assertEqual(res["drop_layer"], "Physical")
        self.assertTrue(bool(res["dropped_at_edge"]))

    def test_stage2_datalink_drop_native_vlan_mismatch(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=True)
        res = g.simulate_packet_walk("Host-A", "Host-B", protocol="tcp", dst_port=80)
        self.assertFalse(res["reachable"])
        self.assertEqual(res["status"], "DROPPED")
        self.assertEqual(res["drop_layer"], "Data Link")

    def test_stage3_network_drop_disjoint_subnets_no_router(self):
        from topology_graph import NetworkPropertyGraph

        g = NetworkPropertyGraph("L3-Disjoint-Test")
        g.add_device("PC1", "Host")
        g.add_device("SW1", "Switch")
        g.add_device("PC2", "Host")
        g.add_interface("PC1", "Fa0", ip_addr="192.168.1.10", subnet_mask="255.255.255.0", vlan=10)
        g.add_interface("SW1", "Fa0/1", vlan=10)
        g.add_interface("SW1", "Fa0/2", vlan=10)
        g.add_interface("PC2", "Fa0", ip_addr="192.168.2.10", subnet_mask="255.255.255.0", vlan=10)
        g.add_link("PC1", "Fa0", "SW1", "Fa0/1")
        g.add_link("SW1", "Fa0/2", "PC2", "Fa0")

        res = g.simulate_packet_walk("PC1", "PC2", protocol="tcp", dst_port=80)
        self.assertFalse(res["reachable"])
        self.assertEqual(res["status"], "DROPPED")
        self.assertEqual(res["drop_layer"], "Network")

    def test_stage4_transport_drop_router_acl_and_permit_other_port(self):
        from topology_graph import NetworkPropertyGraph

        g = NetworkPropertyGraph("L4-ACL-Test")
        g.add_device("PC1", "Host")
        g.add_device("R1", "Router")
        g.add_device("SRV1", "Host")
        g.add_interface("PC1", "Fa0", ip_addr="10.0.1.10", subnet_mask="255.255.255.0", vlan=10)
        g.add_interface("R1", "Gi0/0", ip_addr="10.0.1.1", subnet_mask="255.255.255.0")
        g.add_interface("R1", "Gi0/1", ip_addr="10.0.2.1", subnet_mask="255.255.255.0")
        g.add_interface("SRV1", "Fa0", ip_addr="10.0.2.10", subnet_mask="255.255.255.0", vlan=20)
        g.add_link("PC1", "Fa0", "R1", "Gi0/0")
        g.add_link("R1", "Gi0/1", "SRV1", "Fa0")
        g.device_acls["R1"] = [
            "access-list 101 deny tcp 10.0.1.0 0.0.0.255 10.0.2.0 0.0.0.255 eq 80",
            "access-list 101 permit ip any any",
        ]

        blocked = g.simulate_packet_walk("PC1", "SRV1", protocol="tcp", dst_port=80)
        self.assertFalse(blocked["reachable"])
        self.assertEqual(blocked["status"], "DROPPED")
        self.assertEqual(blocked["drop_layer"], "Transport")

        allowed = g.simulate_packet_walk("PC1", "SRV1", protocol="tcp", dst_port=443)
        self.assertTrue(allowed["reachable"])
        self.assertEqual(allowed["status"], "DELIVERED")

    def test_clean_delivered_path(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=False)
        res = g.simulate_packet_walk("Host-A", "Host-B", protocol="tcp", dst_port=80)
        self.assertTrue(res["reachable"])
        self.assertEqual(res["status"], "DELIVERED")
        self.assertIsNone(res["drop_layer"])
        self.assertEqual(res["path"], ["Host-A", "SW1", "SW2", "Host-B"])
        self.assertGreaterEqual(len(res["hops"]), 3)


class TestPreChangeImpactDiff(unittest.TestCase):
    def test_valid_native_vlan_fix_restores_flows_zero_regression(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=True)
        impact = g.evaluate_staged_cli_impact(
            ["interface Gi0/1", "switchport trunk native vlan 1"]
        )
        self.assertGreater(len(impact["restored_flows"]), 0)
        self.assertEqual(impact["regressed_flows"], [])
        self.assertTrue(impact["zero_collateral_regression"])
        self.assertTrue(impact["safe_to_commit"])
        # Staged evaluation must not mutate original graph
        self.assertTrue(g.analyze_health()["has_mismatch"])

    def test_valid_no_shutdown_fix_restores_flows_zero_regression(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=False)
        g.apply_mutation({
            "action": "SET_LINK_STATUS",
            "source": "SW1",
            "target": "SW2",
            "status": "down",
        })
        impact = g.evaluate_staged_cli_impact(["interface Gi0/1", "no shutdown"])
        self.assertGreater(len(impact["restored_flows"]), 0)
        self.assertEqual(impact["regressed_flows"], [])
        self.assertTrue(impact["zero_collateral_regression"])
        self.assertTrue(impact["safe_to_commit"])

    def test_destructive_shutdown_causes_collateral_regression(self):
        from topology_graph import build_default_enterprise_topology

        g = build_default_enterprise_topology(has_mismatch=False)
        impact = g.evaluate_staged_cli_impact(["interface Gi0/1", "shutdown"])
        self.assertGreater(len(impact["regressed_flows"]), 0)
        self.assertFalse(impact["zero_collateral_regression"])
        self.assertFalse(impact["safe_to_commit"])

    def test_destructive_broad_deny_acl_causes_collateral_regression(self):
        from topology_graph import NetworkPropertyGraph

        g = NetworkPropertyGraph("ACL-Regression-Test")
        g.add_device("PC1", "Host")
        g.add_device("R1", "Router")
        g.add_device("SRV1", "Host")
        g.add_interface("PC1", "Fa0", ip_addr="10.0.1.10", subnet_mask="255.255.255.0", vlan=10)
        g.add_interface("R1", "Gi0/0", ip_addr="10.0.1.1", subnet_mask="255.255.255.0")
        g.add_interface("R1", "Gi0/1", ip_addr="10.0.2.1", subnet_mask="255.255.255.0")
        g.add_interface("SRV1", "Fa0", ip_addr="10.0.2.10", subnet_mask="255.255.255.0", vlan=20)
        g.add_link("PC1", "Fa0", "R1", "Gi0/0")
        g.add_link("R1", "Gi0/1", "SRV1", "Fa0")

        impact = g.evaluate_staged_cli_impact(["access-list 101 deny ip any any"])
        self.assertGreater(len(impact["regressed_flows"]), 0)
        self.assertFalse(impact["zero_collateral_regression"])
        self.assertFalse(impact["safe_to_commit"])


class TestDNSFalsePositiveRegression(unittest.TestCase):
    def test_healthy_control_hc04_returns_no_findings(self):
        import checker

        hc04_cfg = (
            "ip dhcp pool LAN_POOL\n"
            " network 192.168.10.0 255.255.255.0\n"
            " default-router 192.168.10.1\n"
            " dns-server 8.8.8.8"
        )
        findings = checker.run_all_checks(hc04_cfg)
        self.assertEqual(findings, [])

    def test_case_027_from_cases_csv_detects_dns_rule(self):
        import csv
        import checker

        cases_path = os.path.join(os.path.dirname(__file__), "cases.csv")
        case_027_outputs = None
        with open(cases_path, mode="r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("case_id") == "CASE-027":
                    case_027_outputs = row.get("show_outputs", "")
                    break

        self.assertIsNotNone(case_027_outputs)
        findings = checker.run_all_checks(case_027_outputs)
        rule_ids = [item.get("rule_id") for item in findings]
        self.assertIn("RULE-DNS-SERVER-CHECK", rule_ids)


class TestFastAPITopologyEndpoints(unittest.TestCase):
    def setUp(self):
        import copy
        from fastapi.testclient import TestClient
        import server

        self.server = server
        self._saved_topology = copy.deepcopy(server._active_topology)
        self.client = TestClient(server.app)
        self.client.post("/api/topology/mutate", json={"action": "RESET"})

    def tearDown(self):
        self.server._active_topology = self._saved_topology

    def test_packet_walk_endpoint_dropped_and_delivered(self):
        resp_drop = self.client.post(
            "/api/topology/packet-walk",
            json={"src": "Host-A", "dst": "Host-B", "protocol": "tcp", "dst_port": 80},
        )
        self.assertEqual(resp_drop.status_code, 200)
        data_drop = resp_drop.json()
        self.assertEqual(data_drop["status"], "DROPPED")
        self.assertFalse(data_drop["reachable"])
        self.assertEqual(data_drop["drop_layer"], "Data Link")
        self.assertIn("reachability_matrix", data_drop)

        self.client.post("/api/topology/mutate", json={"action": "AUTO_HEAL"})
        resp_ok = self.client.post(
            "/api/topology/packet-walk",
            json={"src": "Host-A", "dst": "Host-B", "protocol": "tcp", "dst_port": 80},
        )
        self.assertEqual(resp_ok.status_code, 200)
        data_ok = resp_ok.json()
        self.assertEqual(data_ok["status"], "DELIVERED")
        self.assertTrue(data_ok["reachable"])
        self.assertGreaterEqual(len(data_ok["hops"]), 3)

    def test_pre_change_diff_staged_commit_and_blocked_regression(self):
        # 1. Staged dry-run (commit=False) on broken trunk topology
        resp_dry = self.client.post(
            "/api/topology/pre-change-diff",
            json={
                "fix_steps": ["interface Gi0/1", "switchport trunk native vlan 1"],
                "commit": False,
                "protocol": "tcp",
                "dst_port": 80,
            },
        )
        self.assertEqual(resp_dry.status_code, 200)
        dry = resp_dry.json()
        self.assertEqual(dry["status"], "success")
        self.assertFalse(dry["committed"])
        self.assertTrue(dry["has_mismatch"])
        self.assertGreater(len(dry["impact_diff"]["restored_flows"]), 0)
        self.assertTrue(dry["impact_diff"]["zero_collateral_regression"])

        # 2. Commit valid fix (commit=True)
        resp_commit = self.client.post(
            "/api/topology/pre-change-diff",
            json={
                "fix_steps": ["interface Gi0/1", "switchport trunk native vlan 1"],
                "commit": True,
                "protocol": "tcp",
                "dst_port": 80,
            },
        )
        self.assertEqual(resp_commit.status_code, 200)
        committed = resp_commit.json()
        self.assertEqual(committed["status"], "success")
        self.assertTrue(committed["committed"])
        self.assertFalse(committed["has_mismatch"])

        # 3. Collateral regression blocked (commit=True on destructive command)
        resp_blocked = self.client.post(
            "/api/topology/pre-change-diff",
            json={
                "fix_steps": ["interface Gi0/1", "shutdown"],
                "commit": True,
                "protocol": "tcp",
                "dst_port": 80,
            },
        )
        self.assertEqual(resp_blocked.status_code, 200)
        blocked = resp_blocked.json()
        self.assertEqual(blocked["status"], "blocked")
        self.assertFalse(blocked["committed"])
        self.assertGreater(len(blocked["impact_diff"]["regressed_flows"]), 0)
        self.assertFalse(blocked["impact_diff"]["zero_collateral_regression"])
        # Active topology remains healthy because destructive commit was blocked
        self.assertFalse(blocked["has_mismatch"])


class TestOllamaAutoStart(unittest.TestCase):
    def setUp(self):
        import server

        self.server = server
        self._saved_proc = server._ollama_proc

    def tearDown(self):
        self.server._ollama_proc = self._saved_proc

    def test_normalize_ollama_url_variants(self):
        self.assertEqual(self.server._normalize_ollama_url("127.0.0.1:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(self.server._normalize_ollama_url("http://0.0.0.0:11434"), "http://127.0.0.1:11434")
        self.assertEqual(self.server._normalize_ollama_url("http://localhost:11434/"), "http://localhost:11434")

    def test_ensure_ollama_skips_spawn_when_already_reachable(self):
        from unittest.mock import patch

        with patch.object(self.server, "_is_ollama_reachable", return_value=True), patch.object(
            self.server.subprocess, "Popen"
        ) as mock_popen:
            ok = self.server.ensure_ollama_running("http://127.0.0.1:11434", wait=True, timeout=1.0)
            self.assertTrue(ok)
            mock_popen.assert_not_called()

    def test_ensure_ollama_spawns_local_server_with_gpu_env_and_waits(self):
        from unittest.mock import MagicMock, patch

        self.server._ollama_proc = None
        fake_proc = MagicMock()
        fake_proc.pid = 42424
        fake_proc.poll.return_value = None

        # Unreachable initially (fast-path + double-check under lock), then reachable on first readiness poll
        reach_sequence = [False, False, True]
        with patch.object(self.server, "_is_ollama_reachable", side_effect=reach_sequence), patch.object(
            self.server, "_find_ollama_executable", return_value=r"D:\ollama\ollama.exe"
        ), patch.object(self.server.subprocess, "Popen", return_value=fake_proc) as mock_popen, patch.object(
            self.server.time, "sleep", return_value=None
        ):
            ok = self.server.ensure_ollama_running("http://127.0.0.1:11434", wait=True, timeout=2.0)
            self.assertTrue(ok)
            mock_popen.assert_called_once()
            args, kwargs = mock_popen.call_args
            self.assertEqual(args[0], [r"D:\ollama\ollama.exe", "serve"])
            self.assertEqual(kwargs["env"].get("CUDA_VISIBLE_DEVICES"), "0")
            self.assertEqual(kwargs["env"].get("OLLAMA_FLASH_ATTENTION"), "1")
            self.assertEqual(kwargs["env"].get("OLLAMA_KEEP_ALIVE"), "24h")
            self.assertEqual(kwargs["env"].get("OLLAMA_HOST"), "127.0.0.1:11434")

    def test_ensure_ollama_ignores_remote_host_and_opt_out(self):
        import os
        from unittest.mock import patch

        with patch.object(self.server, "_is_ollama_reachable", return_value=False), patch.object(
            self.server.subprocess, "Popen"
        ) as mock_popen:
            self.assertFalse(self.server.ensure_ollama_running("http://192.168.10.50:11434", wait=False))
            mock_popen.assert_not_called()

            with patch.dict(os.environ, {"NETSAGE_AUTO_START_OLLAMA": "0"}):
                self.assertFalse(self.server.ensure_ollama_running("http://127.0.0.1:11434", wait=False))
                mock_popen.assert_not_called()

    def test_api_models_triggers_nonblocking_autostart_when_offline(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient

        client = TestClient(self.server.app)
        with patch.object(self.server.requests, "get", side_effect=ConnectionError("refused")), patch.object(
            self.server, "ensure_ollama_running", return_value=False
        ) as mock_ensure:
            resp = client.get("/api/models")
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertFalse(body["online"])
            mock_ensure.assert_called_once_with("http://127.0.0.1:11434", wait=False, skip_initial_probe=True)

    def test_prewarm_and_llm_engine_share_num_ctx_4096_and_checks_status(self):
        from unittest.mock import patch, MagicMock
        import requests
        import llm_engine

        self.assertEqual(llm_engine.DEFAULT_OLLAMA_NUM_CTX, 4096)
        self.assertEqual(llm_engine.DEFAULT_OLLAMA_KEEP_ALIVE, "30m")

        # 1. Test _prewarm_ollama_model posts correct payload and checks raise_for_status
        fake_resp = MagicMock()
        with patch.object(self.server.requests, "post", return_value=fake_resp) as mock_post:
            self.server._prewarm_ollama_model("http://127.0.0.1:11434")
            mock_post.assert_called_once()
            args, kwargs = mock_post.call_args
            self.assertEqual(args[0], "http://127.0.0.1:11434/api/generate")
            self.assertEqual(kwargs["json"]["model"], llm_engine.DEFAULT_OLLAMA_MODEL)
            self.assertEqual(kwargs["json"]["prompt"], "")
            self.assertEqual(kwargs["json"]["stream"], False)
            self.assertEqual(kwargs["json"]["options"]["num_ctx"], 4096)
            self.assertEqual(kwargs["json"]["options"]["num_thread"], llm_engine.get_optimal_threads())
            self.assertEqual(kwargs["json"]["keep_alive"], "30m")
            fake_resp.raise_for_status.assert_called_once()

        # 2. Test HTTPError does not print "pre-warmed into RAM"
        err_resp = MagicMock()
        err_resp.raise_for_status.side_effect = requests.exceptions.HTTPError("404")
        with patch.object(self.server.requests, "post", return_value=err_resp), patch("builtins.print") as mock_print:
            self.server._prewarm_ollama_model("http://127.0.0.1:11434")
            for call_args in mock_print.call_args_list:
                self.assertNotIn("pre-warmed into RAM", str(call_args))

        # 3. Test llm_engine.query_local_slm passes num_ctx, num_thread, keep_alive
        with patch.object(llm_engine.requests, "post") as mock_query_post:
            mock_query_resp = MagicMock()
            mock_query_resp.status_code = 200
            mock_query_resp.json.return_value = {"response": '{"osi_layer": "Data Link", "failure_category": "Trunk", "root_cause": "Mismatch", "fix_steps": []}'}
            mock_query_post.return_value = mock_query_resp

            llm_engine.query_local_slm("Diagnose {{case_id}} {{show_outputs}}", {"case_id": "T1", "symptom": "down", "show_outputs": "err"}, model_name="llama3", allow_simulation_fallback=False)
            mock_query_post.assert_called_once()
            _, q_kwargs = mock_query_post.call_args
            self.assertEqual(q_kwargs["json"]["options"]["num_ctx"], 4096)
            self.assertEqual(q_kwargs["json"]["options"]["num_thread"], llm_engine.get_optimal_threads())
            self.assertEqual(q_kwargs["json"]["keep_alive"], "30m")
            self.assertNotIn("think", q_kwargs["json"])

        # 4. Test netsage-ai:4b disables thinking and uses strict JSON schema
        with patch.object(llm_engine.requests, "post") as mock_ns_post:
            mock_ns_resp = MagicMock()
            mock_ns_resp.status_code = 200
            mock_ns_resp.json.return_value = {"response": '{"case_id": "T1", "root_cause": "Mismatch", "osi_layer": "Data Link", "confidence_score": 0.95, "cli_evidence_quote": "err", "fix_steps": [], "verification_commands": [], "deterministic_agreement": true}'}
            mock_ns_post.return_value = mock_ns_resp

            llm_engine.query_local_slm("Diagnose {{case_id}} {{show_outputs}}", {"case_id": "T1", "symptom": "down", "show_outputs": "err"}, model_name="netsage-ai:4b", allow_simulation_fallback=False)
            _, ns_kwargs = mock_ns_post.call_args
            self.assertIs(ns_kwargs["json"]["think"], False)
            self.assertIsInstance(ns_kwargs["json"]["format"], dict)

    def test_ensure_ollama_nonblocking_skip_initial_probe_minimizes_probes(self):
        from unittest.mock import MagicMock, patch

        self.server._ollama_proc = None
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.pid = 12345

        with patch.object(self.server, "_is_ollama_reachable", return_value=False) as mock_reachable, patch.object(
            self.server, "_find_ollama_executable", return_value=r"D:\ollama\ollama.exe"
        ), patch.object(self.server.subprocess, "Popen", return_value=fake_proc) as mock_popen:
            ok = self.server.ensure_ollama_running("http://127.0.0.1:11434", wait=False, skip_initial_probe=True)
            self.assertFalse(ok)
            mock_popen.assert_called_once()
            # With skip_initial_probe=True and wait=False, _is_ollama_reachable is called exactly ONCE (inside the lock)
            self.assertEqual(mock_reachable.call_count, 1)

    def test_health_endpoint_does_not_trigger_ollama_autostart(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient

        client = TestClient(self.server.app)
        with patch.object(self.server, "ensure_ollama_running") as mock_ensure:
            resp = client.get("/api/health")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"status": "ok"})
            mock_ensure.assert_not_called()

    def test_export_topology_sanitizes_path_traversal(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from fastapi.testclient import TestClient

        client = TestClient(self.server.app)
        real_path = Path
        tmp_dir = tempfile.TemporaryDirectory()
        tmp_path = Path(tmp_dir.name)

        def fake_path_factory(p="."):
            if str(p).replace("\\", "/") == "D:/downloads":
                return tmp_path
            return real_path(p)

        try:
            with patch.object(self.server, "Path", side_effect=fake_path_factory):
                resp = client.post(
                    "/api/topology/export",
                    json={"filename": "../../evil_test.dot", "dot": "graph G {}"}
                )
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertEqual(data["status"], "success")
                self.assertEqual(data["filename"], "evil_test.dot")
                # Verify file was written inside tmp_path and NEVER escaped
                target_file = tmp_path / "evil_test.dot"
                self.assertTrue(target_file.exists())
                self.assertEqual(target_file.read_text(), "graph G {}")
        finally:
            tmp_dir.cleanup()

    def test_listener_uses_sys_executable_and_absolute_path(self):
        import sys
        from unittest.mock import MagicMock, patch
        from fastapi.testclient import TestClient

        self.server._listener_proc = None
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.pid = 54321

        client = TestClient(self.server.app)
        with patch.object(self.server.subprocess, "Popen", return_value=fake_proc) as mock_popen:
            # Start listener
            resp_start = client.post("/api/listener/toggle")
            self.assertEqual(resp_start.status_code, 200)

            # Stop listener
            resp_stop = client.post("/api/listener/toggle")
            self.assertEqual(resp_stop.status_code, 200)

            mock_popen.assert_called_once()
            args, kwargs = mock_popen.call_args
            expected_cmd = [sys.executable, str(self.server.BASE_DIR / "pt_listener.py")]
            self.assertEqual(args[0], expected_cmd)
            self.assertEqual(kwargs["cwd"], str(self.server.BASE_DIR))


class TestConstraintGuardIpconfigAndMultimodal(unittest.TestCase):
    def test_constraint_guard_allows_valid_pt_ipconfig_and_rejects_bad_variants(self):
        # Valid Packet Tracer PC commands (EVAL-010 & EVAL-038 false-positive regression)
        valid_cmds = [
            "ipconfig",
            "ipconfig /all",
            "ipconfig /release",
            "ipconfig /renew",
            "ipconfig /flushdns",
            r"C:\> ipconfig /all",
            "WS-9> ipconfig 10.77.20.15 255.255.255.0 10.77.20.1",
        ]
        res = RemediationConstraintGuard.verify_remediation_bundle(
            valid_cmds, existing_subnets=["10.77.20.0/24"]
        )
        self.assertTrue(res["verified"], f"Valid ipconfig rejected: {res['violations']}")
        self.assertTrue(res["ios_syntax_valid"])
        self.assertTrue(res["cidr_valid"])
        self.assertEqual(res["hallucination_rate"], 0.0)

        # Hallucinated ipconfig flags or spaced typo must still be rejected
        for bad_cmd in (
            "ipconfig magic-turbo",
            "ipconfig /hack",
            "ip config default-gateway 10.77.20.1",
            "ipconfig 10.77.20.15 24 10.77.20.1",
        ):
            bad_res = RemediationConstraintGuard.verify_remediation_bundle([bad_cmd])
            self.assertFalse(bad_res["verified"], f"Bad command unexpectedly passed: {bad_cmd}")
            self.assertFalse(bad_res["ios_syntax_valid"], f"Bad syntax passed: {bad_cmd}")

        # Out-of-subnet gateway in static ipconfig must fail formal gateway alignment
        misaligned_gw = RemediationConstraintGuard.verify_remediation_bundle(
            ["WS-9> ipconfig 10.77.20.15 255.255.255.0 10.77.30.1"]
        )
        self.assertFalse(misaligned_gw["verified"])
        self.assertFalse(misaligned_gw["cidr_valid"])
        self.assertTrue(any("Host Gateway" in v for v in misaligned_gw["violations"]))

        # Subnet network ID as host IP must fail formal CIDR check
        net_id_host = RemediationConstraintGuard.verify_remediation_bundle(
            ["ipconfig 10.77.20.0 255.255.255.0 10.77.20.1"]
        )
        self.assertFalse(net_id_host["verified"])
        self.assertFalse(net_id_host["cidr_valid"])

    def test_llm_engine_vision_detection_normalization_and_chat_payload(self):
        from unittest.mock import MagicMock, patch
        import llm_engine

        self.assertTrue(llm_engine.is_vision_capable_model("netsage-gemma4:e4b"))
        self.assertTrue(llm_engine.is_vision_capable_model("gemma4:e4b"))
        self.assertFalse(llm_engine.is_vision_capable_model("netsage-ai:4b"))
        self.assertFalse(llm_engine.is_vision_capable_model("qwen2.5-coder:3b"))

        # Ollama /api/show dynamic capability probe
        llm_engine._VISION_CAPABILITY_CACHE.clear()
        fake_show = MagicMock(status_code=200)
        fake_show.json.return_value = {"capabilities": ["completion", "vision"]}
        with patch.object(llm_engine.requests, "post", return_value=fake_show) as mock_show:
            self.assertTrue(
                llm_engine.is_vision_capable_model(
                    "custom-local:latest", ollama_host="http://127.0.0.1:11434", probe_ollama=True
                )
            )
            # Second call hits cache without another HTTP probe
            self.assertTrue(
                llm_engine.is_vision_capable_model(
                    "custom-local:latest", ollama_host="http://127.0.0.1:11434", probe_ollama=True
                )
            )
            self.assertEqual(mock_show.call_count, 1)

        # Data URI stripping
        cleaned = llm_engine.normalize_base64_images(["data:image/png;base64,QUJDRA==", "  ", "WVlZ"])
        self.assertEqual(cleaned, ["QUJDRA==", "WVlZ"])

        # Multimodal query_local_slm routes to /api/chat with images array & parses message.content
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "message": {
                "content": (
                    '{"case_id": "VIS-1", "root_cause": "Red link down on Gi0/1", '
                    '"osi_layer": "Physical", "confidence_score": 0.94, '
                    '"cli_evidence_quote": "Gi0/1 down", "fix_steps": ["interface GigabitEthernet0/1", "no shutdown"], '
                    '"verification_commands": ["show ip interface brief"], "deterministic_agreement": true}'
                )
            },
            "eval_count": 64,
            "eval_duration": 1_000_000_000,
        }
        with patch.object(llm_engine.requests, "post", return_value=fake_resp) as mock_post:
            out = llm_engine.query_local_slm(
                "Diagnose {{case_id}} {{show_outputs}}",
                {"case_id": "VIS-1", "symptom": "Link down", "show_outputs": ""},
                model_name="netsage-gemma4:e4b",
                allow_simulation_fallback=False,
                images=["data:image/png;base64,QUJDRA=="],
            )
            mock_post.assert_called_once()
            url, kwargs = mock_post.call_args[0][0], mock_post.call_args[1]
            self.assertTrue(url.endswith("/api/chat"))
            self.assertEqual(kwargs["json"]["messages"][0]["images"], ["QUJDRA=="])
            self.assertIs(kwargs["json"]["think"], False)
            self.assertTrue(out["_multimodal_used"])
            self.assertEqual(out["osi_layer"], "Physical")

        # Multimodal chat_slm_stream attaches images to final user turn
        fake_stream = MagicMock()
        fake_stream.status_code = 200
        fake_stream.iter_lines.return_value = [b'{"message": {"content": "Hello vision"}}']
        with patch.object(llm_engine.requests, "post", return_value=fake_stream) as mock_chat:
            tokens = list(
                llm_engine.chat_slm_stream(
                    message="Inspect this topology",
                    model_name="netsage-gemma4:e4b",
                    images=["data:image/png;base64,QUJDRA=="],
                )
            )
            self.assertEqual(tokens, ["Hello vision"])
            sent_messages = mock_chat.call_args[1]["json"]["messages"]
            self.assertEqual(sent_messages[-1]["images"], ["QUJDRA=="])

    def test_server_multimodal_diagnose_image_native_vision_and_ocr_fallback(self):
        import base64
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import server

        client = TestClient(server.app)
        png_bytes = b"\x89PNG\r\n\x1a\nfake-packet-tracer-screenshot"
        png_b64 = base64.b64encode(png_bytes).decode("ascii")

        fake_diag = {
            "case_id": "VISION-1",
            "root_cause": "Interface Gi0/1 administratively down",
            "osi_layer": "Physical",
            "confidence_score": 0.96,
            "cli_evidence_quote": "GigabitEthernet0/1 administratively down",
            "fix_steps": ["interface GigabitEthernet0/1", "no shutdown"],
            "verification_commands": ["show ip interface brief"],
            "deterministic_agreement": True,
            "_is_simulated": False,
        }

        # 1. Native vision model: passes images directly to query_local_slm, skips OCR
        with patch.object(server, "ensure_ollama_running", return_value=True), patch.object(
            server, "extract_text_from_image"
        ) as mock_ocr, patch.object(server, "query_local_slm", return_value=dict(fake_diag)) as mock_slm:
            resp = client.post(
                "/api/diagnose/image",
                files={"file": ("pt_screen.png", png_bytes, "image/png")},
                data={"case_id": "VISION-1", "model_name": "netsage-gemma4:e4b"},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["vision_mode"], "native_vision")
            mock_ocr.assert_not_called()
            self.assertEqual(mock_slm.call_args.kwargs["images"], [png_b64])

        # 2. Text-only model: gracefully falls back to OCR, runs deterministic rules, sends images=None
        with patch.object(server, "ensure_ollama_running", return_value=True), patch.object(
            server,
            "extract_text_from_image",
            return_value="GigabitEthernet0/1 10.0.1.1 YES manual administratively down down",
        ) as mock_ocr, patch.object(server, "query_local_slm", return_value=dict(fake_diag)) as mock_slm, patch.object(
            server, "is_vision_capable_model", return_value=False
        ):
            resp = client.post(
                "/api/diagnose/image",
                files={"file": ("pt_screen.png", png_bytes, "image/png")},
                data={"case_id": "VISION-2", "model_name": "netsage-ai:4b"},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["vision_mode"], "ocr_fallback")
            mock_ocr.assert_called_once()
            self.assertIsNone(mock_slm.call_args.kwargs["images"])
            self.assertIn("SCREENSHOT OCR TRANSCRIPT", mock_slm.call_args.kwargs["case_data"]["show_outputs"])

        # 3. Invalid MIME & empty file return 400
        bad_mime = client.post(
            "/api/diagnose/image",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(bad_mime.status_code, 400)

        empty_img = client.post(
            "/api/diagnose/image",
            files={"file": ("empty.png", b"", "image/png")},
        )
        self.assertEqual(empty_img.status_code, 400)

        # 4. /api/ocr preserves text + returns image_base64 and mime_type
        with patch.object(server, "extract_text_from_image", return_value="Router0 192.168.1.1"):
            ocr_resp = client.post(
                "/api/ocr",
                files={"file": ("topo.png", png_bytes, "image/png")},
            )
            self.assertEqual(ocr_resp.status_code, 200)
            ocr_body = ocr_resp.json()
            self.assertTrue(ocr_body["success"])
            self.assertEqual(ocr_body["text"], "Router0 192.168.1.1")
            self.assertEqual(ocr_body["image_base64"], png_b64)
            self.assertEqual(ocr_body["mime_type"], "image/png")

        # 5. /api/chat/stream routes images natively for Gemma-4 and via OCR fallback for text-only model
        with patch.object(server, "ensure_ollama_running", return_value=True), patch.object(
            server, "chat_slm_stream", return_value=iter(["Vision ok"])
        ) as mock_chat_stream:
            chat_resp = client.post(
                "/api/chat/stream",
                json={
                    "enable_twin_tools": False,
                    "message": "What link is red in this screenshot?",
                    "model_name": "netsage-gemma4:e4b",
                    "images": [f"data:image/png;base64,{png_b64}"],
                },
            )
            self.assertEqual(chat_resp.status_code, 200)
            self.assertIn("Vision ok", chat_resp.text)
            self.assertEqual(mock_chat_stream.call_args.kwargs["images"], [png_b64])


if __name__ == "__main__":
    unittest.main()
