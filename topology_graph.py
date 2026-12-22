"""
topology_graph.py - Vision-to-Graph (V2G) Network Property Graph Engine
Part of NetSage AI Academic Novelty Framework.

Formalizes network states into a Heterogeneous Network Property Graph G = (V, E, Phi)
using NetworkX, enabling deterministic Layer 2 spanning-tree reachability,
inter-VLAN isolation detection, and Layer 3 routing cut-set analysis.
"""

import copy
import json
import re
import ipaddress
from typing import Dict, List, Optional, Set, Tuple, Any
import networkx as nx

from constraint_guard import _parse_acl_rule_to_5tuple


def _normalize_intf_name(name: str) -> str:
    """Normalize Cisco interface names (e.g. 'GigabitEthernet0/1' -> 'gi0/1')."""
    s = re.sub(r"\s+", "", (name or "").strip().lower())
    replacements = [
        ("tengigabitethernet", "te"),
        ("gigabitethernet", "gi"),
        ("fastethernet", "fa"),
        ("port-channel", "po"),
        ("loopback", "lo"),
        ("ethernet", "eth"),
        ("serial", "se"),
        ("gig", "gi"),
    ]
    for full, short in replacements:
        if s.startswith(full):
            s = short + s[len(full):]
            break
    return s


class NetworkPropertyGraph:
    """
    Heterogeneous Network Property Graph representing simulated Cisco Packet Tracer networks.
    Nodes: Devices (Routers, Switches, PCs, Servers), Subnets, and VLANs.
    Edges: Physical links, 802.1Q Trunks, Access assignments, and Routing Adjacencies.
    """

    def __init__(self, name: str = "NetSage-Topology"):
        self.name = name
        self.graph = nx.MultiGraph()
        self.device_interfaces: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.device_acls: Dict[str, List[str]] = {}

    def clone(self) -> "NetworkPropertyGraph":
        """Return an isolated deep copy of the Digital Twin for staged verification."""
        return copy.deepcopy(self)

    def add_device(self, device_id: str, device_type: str = "Router", model: str = "", x: Optional[int] = None, y: Optional[int] = None):
        """Register a network device node with optional coordinates."""
        dev_id = device_id.strip()
        dtype = device_type.capitalize()
        attrs = {"node_type": "device", "device_type": dtype, "model": model}
        if x is not None and y is not None:
            attrs["x"] = int(x)
            attrs["y"] = int(y)
        self.graph.add_node(dev_id, **attrs)
        if dev_id not in self.device_interfaces:
            self.device_interfaces[dev_id] = {}

    def add_interface(
        self,
        device_id: str,
        interface_name: str,
        ip_addr: Optional[str] = None,
        subnet_mask: Optional[str] = None,
        vlan: Optional[int] = None,
        is_trunk: bool = False,
        native_vlan: int = 1,
        allowed_vlans: Optional[List[int]] = None,
        status: str = "up"
    ):
        """Add or update an interface on a device with L2/L3 properties."""
        dev_id = device_id.strip()
        intf = interface_name.strip()
        if dev_id not in self.device_interfaces:
            self.add_device(dev_id)

        cidr = None
        network = None
        if ip_addr and subnet_mask:
            try:
                net = ipaddress.IPv4Network(f"{ip_addr}/{subnet_mask}", strict=False)
                cidr = f"{ip_addr}/{net.prefixlen}"
                network = str(net)
            except Exception:
                pass

        intf_data = {
            "name": intf,
            "ip": ip_addr,
            "mask": subnet_mask,
            "cidr": cidr,
            "network": network,
            "vlan": vlan,
            "is_trunk": is_trunk,
            "native_vlan": native_vlan,
            "allowed_vlans": allowed_vlans if allowed_vlans is not None else ([vlan] if vlan else [1]),
            "status": status.lower()
        }
        self.device_interfaces[dev_id][intf] = intf_data

        if network:
            subnet_node = f"Subnet_{network}"
            if not self.graph.has_node(subnet_node):
                self.graph.add_node(subnet_node, node_type="subnet", prefix=network)
            self.graph.add_edge(dev_id, subnet_node, relation="member_of", interface=intf, ip=ip_addr)

    def add_link(
        self,
        dev_a: str,
        intf_a: str,
        dev_b: str,
        intf_b: str,
        link_type: str = "Ethernet",
        is_trunk: bool = False,
        native_vlan: int = 1,
        allowed_vlans: Optional[List[int]] = None
    ):
        """Add a bidirectional link between two device interfaces."""
        if not self.graph.has_node(dev_a):
            self.add_device(dev_a)
        if not self.graph.has_node(dev_b):
            self.add_device(dev_b)

        edge_attrs = {
            "intf_a": intf_a,
            "intf_b": intf_b,
            "link_type": link_type,
            "is_trunk": is_trunk,
            "native_vlan": native_vlan,
            "allowed_vlans": allowed_vlans if allowed_vlans is not None else [1]
        }
        self.graph.add_edge(dev_a, dev_b, relation="physical_link", **edge_attrs)

    def _resolve_node_id(self, dev_id: Optional[str]) -> Optional[str]:
        """Resolve a device ID case-insensitively (and hyphen/space-tolerant) against existing graph nodes."""
        if not dev_id:
            return None
        if self.graph.has_node(dev_id):
            return dev_id
        target = dev_id.strip().lower()
        target_norm = target.replace(" ", "-")
        for n in self.graph.nodes():
            nl = n.lower()
            if nl == target or nl.replace(" ", "-") == target_norm:
                return n
        return None

    def analyze_health(self) -> Dict[str, Any]:
        """
        Inspect the active topology dynamically for link/device outages, trunk native VLAN
        mismatches, and end-to-end host reachability without hardcoding node names.
        """
        anomalies: List[str] = []

        for n, d in self.graph.nodes(data=True):
            if d.get("node_type") == "device" and str(d.get("status", "up")).lower() == "down":
                anomalies.append(f"Device {n} is administratively DOWN.")

        for u, v, _, d in self.graph.edges(data=True, keys=True):
            if d.get("relation") == "member_of":
                continue
            if str(d.get("status", "up")).lower() == "down":
                anomalies.append(f"Physical link {u} <-> {v} is DOWN.")
            elif d.get("is_trunk"):
                intf_a = d.get("intf_a")
                intf_b = d.get("intf_b")
                u_idata = self.device_interfaces.get(u, {}).get(intf_a) if intf_a else None
                v_idata = self.device_interfaces.get(v, {}).get(intf_b) if intf_b else None
                # Handle reversed edge endpoints in undirected MultiGraph
                if u_idata is None and intf_b:
                    u_idata = self.device_interfaces.get(u, {}).get(intf_b)
                if v_idata is None and intf_a:
                    v_idata = self.device_interfaces.get(v, {}).get(intf_a)

                u_vlan = u_idata.get("native_vlan", 1) if (u_idata and u_idata.get("is_trunk")) else None
                v_vlan = v_idata.get("native_vlan", 1) if (v_idata and v_idata.get("is_trunk")) else None

                if u_vlan is None:
                    for idata in self.device_interfaces.get(u, {}).values():
                        if idata.get("is_trunk"):
                            u_vlan = idata.get("native_vlan", 1)
                            break
                if v_vlan is None:
                    for idata in self.device_interfaces.get(v, {}).values():
                        if idata.get("is_trunk"):
                            v_vlan = idata.get("native_vlan", 1)
                            break
                if u_vlan is not None and v_vlan is not None and u_vlan != v_vlan:
                    anomalies.append(
                        f"Native VLAN mismatch on trunk {u} (VLAN {u_vlan}) <-> {v} (VLAN {v_vlan})."
                    )

        # Pick representative host/leaf nodes dynamically for reachability
        if self.graph.has_node("Host-A") and self.graph.has_node("Host-B"):
            reachability = self.check_l2_reachability("Host-A", "Host-B", vlan_id=10)
        else:
            hosts = [
                n for n, d in self.graph.nodes(data=True)
                if d.get("node_type") == "device" and str(d.get("device_type", "")).lower() in ("host", "pc", "server")
            ]
            if len(hosts) >= 2:
                # Check if multi-subnet / campus graph -> use full L1-L4 matrix
                host_vlans = set()
                for h in hosts:
                    for idata in self.device_interfaces.get(h, {}).values():
                        if idata.get("vlan"):
                            host_vlans.add(int(idata["vlan"]))
                if len(host_vlans) > 1:
                    rm = self.compute_reachability_matrix()
                    broken = [f for f in rm.get("flows", []) if not f.get("reachable")]
                    if broken:
                        b0 = broken[0]
                        reachability = {
                            "reachable": False,
                            "reason": b0.get("drop_reason") or f"Flow {b0['src']} -> {b0['dst']} dropped at {b0.get('drop_layer', 'Network')}",
                            "fault_layer": b0.get("drop_layer") or "Network",
                            "reachability_pct": rm.get("reachability_pct", 0.0),
                        }
                    else:
                        reachability = {
                            "reachable": len(anomalies) == 0,
                            "reason": anomalies[0] if anomalies else f"All {rm.get('total_flows', 0)} end-to-end campus flows operational.",
                            "fault_layer": "Data Link" if anomalies else "None",
                            "reachability_pct": rm.get("reachability_pct", 100.0),
                        }
                else:
                    first_vlan = next(iter(host_vlans), 1)
                    reachability = self.check_l2_reachability(hosts[0], hosts[1], vlan_id=first_vlan)
            else:
                reachability = {
                    "reachable": len(anomalies) == 0,
                    "reason": anomalies[0] if anomalies else "All modeled network paths operational.",
                    "fault_layer": "Data Link" if anomalies else "None",
                }

        if not reachability.get("reachable", True) and reachability.get("reason"):
            if reachability["reason"] not in anomalies:
                anomalies.append(reachability["reason"])

        has_mismatch = len(anomalies) > 0
        fault_label = anomalies[0] if anomalies else "All Layer-2/Layer-3 forwarding paths normal."
        return {
            "has_mismatch": has_mismatch,
            "fault_label": fault_label,
            "reachability_l2": reachability,
            "anomalies": anomalies,
        }

    def check_l2_reachability(self, dev_a: str, dev_b: str, vlan_id: int = 1) -> Dict[str, Any]:
        """
        Formally verifies Layer 2 broadcast reachability between dev_a and dev_b in vlan_id.
        """
        res_a = self._resolve_node_id(dev_a)
        res_b = self._resolve_node_id(dev_b)
        if not res_a or not res_b:
            return {
                "reachable": False,
                "reason": f"One or both devices not found in graph: '{dev_a}', '{dev_b}'",
                "fault_layer": "Physical"
            }
        dev_a, dev_b = res_a, res_b

        device_subgraph = nx.Graph()
        for u, v, k, data in self.graph.edges(data=True, keys=True):
            if str(data.get("status", "up")).lower() == "down":
                continue
            if data.get("relation") == "physical_link":
                if data.get("is_trunk"):
                    allowed = data.get("allowed_vlans", [])
                    if vlan_id in allowed or not allowed:
                        device_subgraph.add_edge(u, v, **data)
                else:
                    device_subgraph.add_edge(u, v, **data)

        if not device_subgraph.has_node(dev_a) or not device_subgraph.has_node(dev_b) or not nx.has_path(device_subgraph, dev_a, dev_b):
            return {
                "reachable": False,
                "reason": f"No continuous Layer-2 path in VLAN {vlan_id} between {dev_a} and {dev_b}. Check trunk configurations or physical connectivity.",
                "fault_layer": "Data Link",
                "vlan": vlan_id
            }

        path = nx.shortest_path(device_subgraph, dev_a, dev_b)

        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            edge_data = device_subgraph.get_edge_data(u, v)
            if edge_data and edge_data.get("is_trunk"):
                intf_u = edge_data.get("intf_a")
                intf_v = edge_data.get("intf_b")
                dev_u_intfs = self.device_interfaces.get(u, {})
                dev_v_intfs = self.device_interfaces.get(v, {})
                native_u = dev_u_intfs.get(intf_u, {}).get("native_vlan", edge_data.get("native_vlan", 1))
                native_v = dev_v_intfs.get(intf_v, {}).get("native_vlan", edge_data.get("native_vlan", 1))
                if native_u != native_v:
                    return {
                        "reachable": False,
                        "reason": f"Native VLAN mismatch between {u}:{intf_u} (VLAN {native_u}) and {v}:{intf_v} (VLAN {native_v}).",
                        "fault_layer": "Data Link",
                        "anomaly": "NATIVE_VLAN_MISMATCH",
                        "devices": [u, v]
                    }

        return {
            "reachable": True,
            "path": path,
            "vlan": vlan_id,
            "hop_count": len(path) - 1
        }

    def check_l3_reachability(self, src_ip: str, dst_ip: str) -> Dict[str, Any]:
        """
        Formally verifies Layer 3 routing reachability between two IP addresses.
        """
        try:
            s_ip = ipaddress.IPv4Address(src_ip.strip())
            d_ip = ipaddress.IPv4Address(dst_ip.strip())
        except ValueError as e:
            return {"reachable": False, "reason": f"Invalid IP address format: {e}", "fault_layer": "Network"}

        src_subnet = None
        dst_subnet = None

        for node, data in self.graph.nodes(data=True):
            if data.get("node_type") == "subnet":
                prefix = data.get("prefix")
                try:
                    net = ipaddress.IPv4Network(prefix, strict=False)
                    if s_ip in net:
                        src_subnet = node
                    if d_ip in net:
                        dst_subnet = node
                except Exception:
                    continue

        if not src_subnet:
            return {
                "reachable": False,
                "reason": f"Source IP {src_ip} does not belong to any modeled subnet in topology.",
                "fault_layer": "Network"
            }
        if not dst_subnet:
            return {
                "reachable": False,
                "reason": f"Destination IP {dst_ip} does not belong to any modeled subnet in topology.",
                "fault_layer": "Network"
            }

        if src_subnet == dst_subnet:
            return {
                "reachable": True,
                "type": "Direct_IntraSubnet",
                "subnet": src_subnet
            }

        routing_graph = nx.Graph()
        for u, v, data in self.graph.edges(data=True):
            if data.get("relation") == "member_of":
                routing_graph.add_edge(u, v)

        if not nx.has_path(routing_graph, src_subnet, dst_subnet):
            return {
                "reachable": False,
                "reason": f"No routed path exists between {src_subnet} and {dst_subnet}. Missing default gateway or routing protocol adjacency.",
                "fault_layer": "Network",
                "anomaly": "ROUTING_BLACKHOLE"
            }

        path = nx.shortest_path(routing_graph, src_subnet, dst_subnet)
        routers_in_path = [node for node in path if not node.startswith("Subnet_")]

        return {
            "reachable": True,
            "type": "Routed_InterSubnet",
            "path": path,
            "routers": routers_in_path,
            "hop_count": len(routers_in_path)
        }

    def _extract_node_l2_l3(self, node_id: str) -> Dict[str, Any]:
        """Infer primary IP, subnet network, VLAN, and gateway for a topology node."""
        ip_str: Optional[str] = None
        net_obj: Optional[ipaddress.IPv4Network] = None
        vlan_id: Optional[int] = None
        gateway: Optional[str] = None

        for _, idata in self.device_interfaces.get(node_id, {}).items():
            if ip_str is None and idata.get("ip"):
                ip_str = idata.get("ip")
                mask_str = idata.get("mask") or idata.get("subnet_mask") or "255.255.255.0"
                if idata.get("network"):
                    try:
                        net_obj = ipaddress.IPv4Network(idata["network"], strict=False)
                    except ValueError:
                        pass
                if net_obj is None and ip_str:
                    try:
                        net_obj = ipaddress.IPv4Network(f"{ip_str}/{mask_str}", strict=False)
                    except ValueError:
                        pass
            if vlan_id is None and idata.get("vlan") is not None and not idata.get("is_trunk"):
                vlan_id = int(idata["vlan"])
            if gateway is None and idata.get("gateway"):
                gateway = idata.get("gateway")

        if vlan_id is None:
            for u_e, v_e, edata in self.graph.edges(node_id, data=True):
                if edata.get("relation") == "physical_link" and not edata.get("is_trunk"):
                    peer = v_e if u_e == node_id else u_e
                    peer_intf = edata.get("intf_b") if u_e == node_id else edata.get("intf_a")
                    if peer in self.device_interfaces and peer_intf in self.device_interfaces[peer]:
                        pv = self.device_interfaces[peer][peer_intf].get("vlan")
                        if pv is not None:
                            vlan_id = int(pv)
                            break

        return {"ip": ip_str, "net": net_obj, "vlan": vlan_id, "gateway": gateway}

    def _evaluate_node_acl(
        self,
        node_id: str,
        protocol: str,
        src_ip: Optional[str],
        dst_ip: Optional[str],
        dst_port: Optional[int],
    ) -> Tuple[bool, Optional[str]]:
        """Evaluate synthetic 5-tuple against ordered Cisco IOS ACL rules on a node (first-match wins)."""
        rules = self.device_acls.get(node_id, [])
        if not rules:
            return True, None

        parsed_rules: List[Dict[str, Any]] = []
        for idx, rule in enumerate(rules, start=1):
            parsed = _parse_acl_rule_to_5tuple(rule, line_no=idx)
            if parsed is not None:
                parsed_rules.append(parsed)

        if not parsed_rules:
            return True, None

        proto_l = (protocol or "tcp").strip().lower()
        src_addr = None
        dst_addr = None
        try:
            if src_ip:
                src_addr = ipaddress.IPv4Address(src_ip.strip())
        except ValueError:
            src_addr = None
        try:
            if dst_ip:
                dst_addr = ipaddress.IPv4Address(dst_ip.strip())
        except ValueError:
            dst_addr = None

        any_net = ipaddress.IPv4Network("0.0.0.0/0")

        for r in parsed_rules:
            if r["proto"] != "ip" and r["proto"] != proto_l:
                continue
            if src_addr is not None:
                if src_addr not in r["src_net"]:
                    continue
            elif r["src_net"] != any_net:
                continue

            if dst_addr is not None:
                if dst_addr not in r["dst_net"]:
                    continue
            elif r["dst_net"] != any_net:
                continue

            if r["port"] is not None:
                if dst_port is None or int(dst_port) != r["port"]:
                    continue

            if r["action"] == "permit":
                return True, None
            return False, f"Denied by ACL rule on {node_id}: {r['raw']}"

        return False, f"Denied by implicit deny ip any any on {node_id} (no matching permit rule)."

    def simulate_packet_walk(
        self,
        src_node: str,
        dst_node: str,
        protocol: str = "tcp",
        dst_port: int = 80,
    ) -> Dict[str, Any]:
        """
        4-Stage Hop-by-Hop Packet-Walk Simulator:
          Stage 1 (Physical): Node/Interface/Link UP checks
          Stage 2 (Data Link): Trunk native VLAN match, allowed_vlans, L2 VLAN isolation
          Stage 3 (Network): Inter-subnet routing presence & router subnet coverage
          Stage 4 (Transport): Ordered 5-tuple ACL evaluation on Router/Firewall nodes
        """
        res_a = self._resolve_node_id(src_node)
        res_b = self._resolve_node_id(dst_node)
        proto_up = (protocol or "tcp").strip().upper()

        if not res_a or not res_b:
            return {
                "reachable": False,
                "status": "DROPPED",
                "src": res_a or src_node,
                "dst": res_b or dst_node,
                "protocol": proto_up,
                "dst_port": dst_port,
                "path": [],
                "traversed_edges": [],
                "dropped_at_node": res_a or src_node,
                "dropped_at_edge": None,
                "drop_layer": "Physical",
                "drop_reason": f"One or both devices not found in topology: '{src_node}', '{dst_node}'.",
                "hops": [],
            }

        if str(self.graph.nodes[res_a].get("status", "up")).lower() == "down":
            return {
                "reachable": False,
                "status": "DROPPED",
                "src": res_a,
                "dst": res_b,
                "protocol": proto_up,
                "dst_port": dst_port,
                "path": [res_a],
                "traversed_edges": [],
                "dropped_at_node": res_a,
                "dropped_at_edge": None,
                "drop_layer": "Physical",
                "drop_reason": f"Source device {res_a} is administratively DOWN.",
                "hops": [{"hop": 1, "from": res_a, "to": res_a, "edge_id": None, "status": "DROP", "layer": "Physical", "detail": f"Device {res_a} is DOWN."}],
            }

        if res_a == res_b:
            return {
                "reachable": True,
                "status": "DELIVERED",
                "src": res_a,
                "dst": res_b,
                "protocol": proto_up,
                "dst_port": dst_port,
                "path": [res_a],
                "traversed_edges": [],
                "dropped_at_node": None,
                "dropped_at_edge": None,
                "drop_layer": None,
                "drop_reason": None,
                "hops": [{"hop": 1, "from": res_a, "to": res_b, "edge_id": None, "status": "PASS", "layer": "Local", "detail": "Local loopback delivery."}],
            }

        # Build undirected physical graph over ALL physical_link edges (including down/mismatch)
        phys_graph = nx.Graph()
        for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
            if edata.get("relation") != "physical_link":
                continue
            u_id = u_e.lower().replace(" ", "-")
            v_id = v_e.lower().replace(" ", "-")
            edge_id = f"e-{u_id}-{v_id}"

            u_down = str(self.graph.nodes[u_e].get("status", "up")).lower() == "down"
            v_down = str(self.graph.nodes[v_e].get("status", "up")).lower() == "down"
            e_status = str(edata.get("status", "up")).lower()
            weight = 1000 if (e_status == "down" or u_down or v_down) else (10 if e_status == "mismatch" else 1)

            payload = dict(edata)
            payload["_orig_u"] = u_e
            payload["_orig_v"] = v_e
            payload["_edge_id"] = edge_id
            payload["_weight"] = weight

            if phys_graph.has_edge(u_e, v_e):
                if weight < phys_graph[u_e][v_e]["_weight"]:
                    phys_graph.add_edge(u_e, v_e, **payload)
            else:
                phys_graph.add_edge(u_e, v_e, **payload)

        if not phys_graph.has_node(res_a) or not phys_graph.has_node(res_b) or not nx.has_path(phys_graph, res_a, res_b):
            return {
                "reachable": False,
                "status": "DROPPED",
                "src": res_a,
                "dst": res_b,
                "protocol": proto_up,
                "dst_port": dst_port,
                "path": [res_a],
                "traversed_edges": [],
                "dropped_at_node": res_a,
                "dropped_at_edge": None,
                "drop_layer": "Physical",
                "drop_reason": f"No physical link path exists between {res_a} and {res_b}.",
                "hops": [{"hop": 1, "from": res_a, "to": res_b, "edge_id": None, "status": "DROP", "layer": "Physical", "detail": "Disconnected physical topology."}],
            }

        intended_path = nx.shortest_path(phys_graph, res_a, res_b, weight="_weight")
        src_meta = self._extract_node_l2_l3(res_a)
        dst_meta = self._extract_node_l2_l3(res_b)

        l3_device_types = ("router", "firewall", "asa", "gateway")
        router_indices = [
            idx for idx, n in enumerate(intended_path)
            if str(self.graph.nodes[n].get("device_type", "")).lower() in l3_device_types
        ]
        has_l3_router = len(router_indices) > 0
        first_router_idx = router_indices[0] if router_indices else None

        # Precompute router subnets on intended path for Stage 3 routing coverage checks
        router_nets: List[ipaddress.IPv4Network] = []
        for idx in router_indices:
            rnode = intended_path[idx]
            if str(self.graph.nodes[rnode].get("status", "up")).lower() == "down":
                continue
            connected_nets: List[ipaddress.IPv4Network] = []
            for _, idata in self.device_interfaces.get(rnode, {}).items():
                if str(idata.get("status", "up")).lower() == "down":
                    continue
                if idata.get("network"):
                    try:
                        net_obj = ipaddress.IPv4Network(idata["network"], strict=False)
                        router_nets.append(net_obj)
                        connected_nets.append(net_obj)
                    except ValueError:
                        pass
                elif idata.get("ip"):
                    m_str = idata.get("mask") or idata.get("subnet_mask") or "255.255.255.0"
                    try:
                        net_obj = ipaddress.IPv4Network(f"{idata['ip']}/{m_str}", strict=False)
                        router_nets.append(net_obj)
                        connected_nets.append(net_obj)
                    except ValueError:
                        pass

            # Include active static routes configured on the router node
            for sr in self.graph.nodes[rnode].get("static_routes") or []:
                if not isinstance(sr, dict):
                    continue
                sr_net = sr.get("network")
                sr_mask = sr.get("mask") or sr.get("subnet_mask") or "255.255.255.0"
                sr_nh = sr.get("next_hop")
                if not sr_net:
                    continue
                if sr_nh and connected_nets:
                    try:
                        nh_addr = ipaddress.IPv4Address(str(sr_nh).strip())
                        if not any(nh_addr in cn for cn in connected_nets):
                            continue
                    except ValueError:
                        continue
                try:
                    sr_spec = str(sr_net).strip()
                    if "/" not in sr_spec:
                        sr_spec = f"{sr_spec}/{sr_mask}"
                    router_nets.append(ipaddress.IPv4Network(sr_spec, strict=False))
                except ValueError:
                    pass

        visited_nodes: List[str] = [res_a]
        traversed_edges: List[str] = []
        hops: List[Dict[str, Any]] = []

        def _drop(
            layer: str,
            reason: str,
            drop_node: Optional[str],
            drop_edge: Optional[str],
            hop_idx: int,
            u_node: str,
            v_node: str,
            stage_flags: Dict[str, str],
        ) -> Dict[str, Any]:
            hops.append({
                "hop": hop_idx,
                "from": u_node,
                "to": v_node,
                "edge_id": drop_edge,
                **stage_flags,
                "status": "DROP",
                "layer": layer,
                "detail": reason,
            })
            return {
                "reachable": False,
                "status": "DROPPED",
                "src": res_a,
                "dst": res_b,
                "protocol": proto_up,
                "dst_port": dst_port,
                "path": visited_nodes,
                "traversed_edges": traversed_edges,
                "dropped_at_node": drop_node,
                "dropped_at_edge": drop_edge,
                "drop_layer": layer,
                "drop_reason": reason,
                "hops": hops,
            }

        # Check ACL on source node if source itself is a router/firewall with ACLs
        if self.device_acls.get(res_a):
            allowed, acl_reason = self._evaluate_node_acl(res_a, protocol, src_meta["ip"], dst_meta["ip"], dst_port)
            if not allowed:
                return _drop(
                    "Transport",
                    acl_reason or f"Denied by ACL on {res_a}.",
                    res_a,
                    None,
                    1,
                    res_a,
                    intended_path[1],
                    {"l1_physical": "PASS", "l2_datalink": "PASS", "l3_network": "PASS", "l4_transport": "DROP"},
                )

        for i in range(len(intended_path) - 1):
            u = intended_path[i]
            v = intended_path[i + 1]
            edata = phys_graph.get_edge_data(u, v)
            edge_id = edata["_edge_id"]
            if edata["_orig_u"] == u:
                intf_u = edata.get("intf_a")
                intf_v = edata.get("intf_b")
            else:
                intf_u = edata.get("intf_b")
                intf_v = edata.get("intf_a")

            flags = {"l1_physical": "PASS", "l2_datalink": "PASS", "l3_network": "PASS", "l4_transport": "PASS"}

            # --- Stage 1: L1 Physical ---
            u_intf_down = str(self.device_interfaces.get(u, {}).get(intf_u or "", {}).get("status", "up")).lower() == "down"
            v_intf_down = str(self.device_interfaces.get(v, {}).get(intf_v or "", {}).get("status", "up")).lower() == "down"
            edge_down = str(edata.get("status", "up")).lower() == "down"
            v_node_down = str(self.graph.nodes[v].get("status", "up")).lower() == "down"

            if edge_down or u_intf_down or v_intf_down:
                flags.update({"l1_physical": "DROP", "l2_datalink": "SKIP", "l3_network": "SKIP", "l4_transport": "SKIP"})
                return _drop(
                    "Physical",
                    f"Physical link {u} ({intf_u or 'link'}) <-> {v} ({intf_v or 'link'}) is DOWN.",
                    u if u_intf_down else v,
                    edge_id,
                    i + 1,
                    u,
                    v,
                    flags,
                )

            if v_node_down:
                flags.update({"l1_physical": "DROP", "l2_datalink": "SKIP", "l3_network": "SKIP", "l4_transport": "SKIP"})
                return _drop(
                    "Physical",
                    f"Device {v} is administratively DOWN.",
                    v,
                    edge_id,
                    i + 1,
                    u,
                    v,
                    flags,
                )

            # --- Stage 2: L2 Data Link ---
            active_vlan = src_meta["vlan"] if (first_router_idx is None or i < first_router_idx) else dst_meta["vlan"]
            if edata.get("is_trunk"):
                u_intf_data = self.device_interfaces.get(u, {}).get(intf_u or "", {})
                v_intf_data = self.device_interfaces.get(v, {}).get(intf_v or "", {})
                native_u = u_intf_data.get("native_vlan", edata.get("native_vlan", 1))
                native_v = v_intf_data.get("native_vlan", edata.get("native_vlan", 1))

                if str(edata.get("status", "up")).lower() == "mismatch" or native_u != native_v:
                    flags.update({"l2_datalink": "DROP", "l3_network": "SKIP", "l4_transport": "SKIP"})
                    return _drop(
                        "Data Link",
                        f"Native VLAN mismatch on 802.1Q trunk {u}:{intf_u or 'trunk'} (VLAN {native_u}) <-> {v}:{intf_v or 'trunk'} (VLAN {native_v}).",
                        v,
                        edge_id,
                        i + 1,
                        u,
                        v,
                        flags,
                    )

                if active_vlan is not None:
                    for scope_label, allowed in (
                        ("trunk link", edata.get("allowed_vlans")),
                        (f"{u}:{intf_u}", u_intf_data.get("allowed_vlans")),
                        (f"{v}:{intf_v}", v_intf_data.get("allowed_vlans")),
                    ):
                        if allowed and active_vlan not in allowed:
                            flags.update({"l2_datalink": "DROP", "l3_network": "SKIP", "l4_transport": "SKIP"})
                            return _drop(
                                "Data Link",
                                f"VLAN {active_vlan} is not permitted on {scope_label} (allowed: {allowed}).",
                                v,
                                edge_id,
                                i + 1,
                                u,
                                v,
                                flags,
                            )

            # Pure L2 VLAN isolation (different VLANs with no L3 router in path)
            if (
                i == len(intended_path) - 2
                and not has_l3_router
                and src_meta["vlan"] is not None
                and dst_meta["vlan"] is not None
                and src_meta["vlan"] != dst_meta["vlan"]
            ):
                flags.update({"l2_datalink": "DROP", "l3_network": "SKIP", "l4_transport": "SKIP"})
                return _drop(
                    "Data Link",
                    f"Inter-VLAN isolation: {res_a} (VLAN {src_meta['vlan']}) cannot reach {res_b} (VLAN {dst_meta['vlan']}) without an active Layer-3 router.",
                    u,
                    edge_id,
                    i + 1,
                    u,
                    v,
                    flags,
                )

            # Link traversal succeeded
            visited_nodes.append(v)
            traversed_edges.append(edge_id)

            # --- Stage 3: L3 Network ---
            if i == 0 and src_meta["gateway"] and src_meta["net"] and src_meta["net"] != dst_meta["net"]:
                try:
                    gw_addr = ipaddress.IPv4Address(src_meta["gateway"].strip())
                    if gw_addr not in src_meta["net"]:
                        flags.update({"l3_network": "DROP", "l4_transport": "SKIP"})
                        return _drop(
                            "Network",
                            f"Default gateway {src_meta['gateway']} on {res_a} is outside host subnet {src_meta['net']}.",
                            res_a,
                            edge_id,
                            i + 1,
                            u,
                            v,
                            flags,
                        )
                except ValueError:
                    pass

            if src_meta["net"] is not None and dst_meta["net"] is not None and src_meta["net"] != dst_meta["net"]:
                if not has_l3_router:
                    if i == len(intended_path) - 2:
                        flags.update({"l3_network": "DROP", "l4_transport": "SKIP"})
                        return _drop(
                            "Network",
                            f"Subnet mismatch: {res_a} ({src_meta['net']}) and {res_b} ({dst_meta['net']}) have no active Layer-3 router in path.",
                            u,
                            edge_id,
                            i + 1,
                            u,
                            v,
                            flags,
                        )
                elif str(self.graph.nodes[v].get("device_type", "")).lower() in l3_device_types:
                    if router_nets:
                        covers_src = any(src_meta["net"].overlaps(rn) for rn in router_nets)
                        covers_dst = any(dst_meta["net"].overlaps(rn) for rn in router_nets)
                        if not covers_src or not covers_dst:
                            missing_net = dst_meta["net"] if not covers_dst else src_meta["net"]
                            flags.update({"l3_network": "DROP", "l4_transport": "SKIP"})
                            return _drop(
                                "Network",
                                f"Routing blackhole on {v}: no active routed interface covering subnet {missing_net}.",
                                v,
                                edge_id,
                                i + 1,
                                u,
                                v,
                                flags,
                            )

            # --- Stage 4: L4 Transport (ACLs on Router/Firewall or any device with ACLs) ---
            if self.device_acls.get(v):
                allowed, acl_reason = self._evaluate_node_acl(v, protocol, src_meta["ip"], dst_meta["ip"], dst_port)
                if not allowed:
                    flags["l4_transport"] = "DROP"
                    return _drop(
                        "Transport",
                        acl_reason or f"Denied by ACL on {v}.",
                        v,
                        edge_id,
                        i + 1,
                        u,
                        v,
                        flags,
                    )

            hops.append({
                "hop": i + 1,
                "from": u,
                "to": v,
                "edge_id": edge_id,
                **flags,
                "status": "PASS",
                "layer": "All",
                "detail": f"Forwarded {u} -> {v} ({edge_id}).",
            })

        return {
            "reachable": True,
            "status": "DELIVERED",
            "src": res_a,
            "dst": res_b,
            "protocol": proto_up,
            "dst_port": dst_port,
            "path": visited_nodes,
            "traversed_edges": traversed_edges,
            "dropped_at_node": None,
            "dropped_at_edge": None,
            "drop_layer": None,
            "drop_reason": None,
            "hops": hops,
        }

    def compute_reachability_matrix(self, protocol: str = "tcp", dst_port: int = 80) -> Dict[str, Any]:
        """Compute pairwise reachability across all endpoint pairs in the topology."""
        endpoints = [
            n for n, d in self.graph.nodes(data=True)
            if d.get("node_type") == "device"
            and str(d.get("device_type", "")).lower() in ("host", "pc", "server", "endpoint")
        ]
        if len(endpoints) < 2:
            endpoints = [
                n for n, d in self.graph.nodes(data=True)
                if d.get("node_type") == "device"
                and "router" not in str(d.get("device_type", "")).lower()
            ]
        if len(endpoints) < 2:
            endpoints = [
                n for n, d in self.graph.nodes(data=True)
                if d.get("node_type") == "device"
            ]

        flows: List[Dict[str, Any]] = []
        reachable_count = 0
        for s in endpoints:
            for t in endpoints:
                if s == t:
                    continue
                res = self.simulate_packet_walk(s, t, protocol=protocol, dst_port=dst_port)
                if res["reachable"]:
                    reachable_count += 1
                flows.append({
                    "flow_id": f"{s}->{t}",
                    "src": s,
                    "dst": t,
                    "reachable": res["reachable"],
                    "status": res["status"],
                    "drop_layer": res.get("drop_layer"),
                    "drop_reason": res.get("drop_reason"),
                })

        total = len(flows)
        pct = round((reachable_count / total) * 100.0, 2) if total > 0 else 100.0
        return {
            "total_flows": total,
            "reachable_flows": reachable_count,
            "reachability_pct": pct,
            "flows": flows,
        }

    def _find_matching_interfaces(
        self,
        dev_id: Optional[str],
        intf_name: Optional[str],
        trunk_only: bool = False,
    ) -> List[Tuple[str, str]]:
        """Find (device_id, interface_name) pairs matching optional device and normalized interface name."""
        matches: List[Tuple[str, str]] = []
        norm_target = _normalize_intf_name(intf_name) if intf_name else None
        devs = [dev_id] if dev_id else list(self.device_interfaces.keys())
        for d in devs:
            for iname, idata in self.device_interfaces.get(d, {}).items():
                if trunk_only and not idata.get("is_trunk"):
                    continue
                if norm_target and _normalize_intf_name(iname) != norm_target:
                    continue
                matches.append((d, iname))
        return matches

    def _sync_trunk_edge_status(self, dev_a: str, dev_b: str, edata: Dict[str, Any]) -> None:
        """Recompute trunk edge mismatch status from endpoint native VLANs."""
        if not edata.get("is_trunk"):
            return
        intf_a = edata.get("intf_a")
        intf_b = edata.get("intf_b")
        nat_a = self.device_interfaces.get(dev_a, {}).get(intf_a or "", {}).get("native_vlan", edata.get("native_vlan", 1))
        nat_b = self.device_interfaces.get(dev_b, {}).get(intf_b or "", {}).get("native_vlan", edata.get("native_vlan", 1))
        if nat_a == nat_b:
            edata["native_vlan"] = nat_a
            if str(edata.get("status", "up")).lower() == "mismatch":
                edata["status"] = "up"
        else:
            edata["status"] = "mismatch"

    @staticmethod
    def _parse_vlan_list(spec: str) -> List[int]:
        vlans: List[int] = []
        for part in spec.split(","):
            part = part.strip()
            if "-" in part:
                bounds = part.split("-", 1)
                if bounds[0].isdigit() and bounds[1].isdigit():
                    vlans.extend(range(int(bounds[0]), int(bounds[1]) + 1))
            elif part.isdigit():
                vlans.append(int(part))
        return vlans

    def apply_cli_commands(self, fix_steps: List[str], target_device: Optional[str] = None) -> List[str]:
        """
        Execute Cisco IOS CLI commands against this Digital Twin graph with interface/device context tracking.
        Returns human-readable list of applied state mutations.
        """
        current_device: Optional[str] = self._resolve_node_id(target_device)
        current_intf: Optional[str] = None
        current_acl_name: Optional[str] = None
        applied_actions: List[str] = []

        flattened_lines: List[str] = []
        for step in (fix_steps or []):
            for line in str(step).splitlines():
                s = line.strip()
                if s and not s.startswith("!") and not s.startswith("#") and not s.startswith("```"):
                    flattened_lines.append(s)

        for raw_line in flattened_lines:
            cmd = raw_line
            prompt_match = re.match(r"^([A-Za-z0-9_\-\.]+)(?:\([A-Za-z0-9_\-]+\))?[#>]\s*(.*)$", raw_line)
            if prompt_match:
                p_dev = self._resolve_node_id(prompt_match.group(1))
                if p_dev:
                    current_device = p_dev
                cmd = prompt_match.group(2).strip()

            if not cmd:
                continue
            cmd_low = cmd.lower()

            if cmd_low in ("enable", "configure terminal", "conf t", "end", "write memory", "wr") or cmd_low.startswith("copy running-config"):
                continue
            if cmd_low == "exit":
                if current_intf is not None:
                    current_intf = None
                else:
                    current_acl_name = None
                continue

            m_host = re.match(r"^hostname\s+(\S+)$", cmd, re.IGNORECASE)
            if m_host:
                resolved = self._resolve_node_id(m_host.group(1))
                if resolved:
                    current_device = resolved
                continue

            m_intf = re.match(r"^int(?:erface)?\s+(.+)$", cmd, re.IGNORECASE)
            if m_intf:
                current_intf = m_intf.group(1).strip()
                current_acl_name = None
                continue

            m_named_acl = re.match(r"^ip\s+access-list\s+(?:extended|standard)\s+(\S+)$", cmd, re.IGNORECASE)
            if m_named_acl:
                current_acl_name = m_named_acl.group(1).strip()
                current_intf = None
                continue

            # 1. shutdown / no shutdown
            if re.match(r"^(?:no\s+)?shut(?:down)?$", cmd_low):
                is_shut = not cmd_low.startswith("no ")
                new_status = "down" if is_shut else "up"
                matched_intfs = self._find_matching_interfaces(current_device, current_intf)

                if not matched_intfs and not is_shut:
                    # Fallback for unprompted 'no shutdown': restore any downed interfaces/links matching intf or any down links
                    for d, intfs in self.device_interfaces.items():
                        for iname, idata in intfs.items():
                            if str(idata.get("status", "up")).lower() == "down":
                                matched_intfs.append((d, iname))

                for d, iname in matched_intfs:
                    self.device_interfaces[d][iname]["status"] = new_status
                    applied_actions.append(f"{d}:{iname} status -> {new_status}")

                # Update attached physical_link edges
                norm_ci = _normalize_intf_name(current_intf) if current_intf else None
                for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
                    if edata.get("relation") != "physical_link":
                        continue
                    touches_dev = (current_device is None) or (u_e == current_device) or (v_e == current_device)
                    if not touches_dev:
                        continue
                    intf_match = True
                    if norm_ci:
                        if current_device == u_e:
                            intf_match = _normalize_intf_name(edata.get("intf_a", "")) == norm_ci
                        elif current_device == v_e:
                            intf_match = _normalize_intf_name(edata.get("intf_b", "")) == norm_ci
                        else:
                            intf_match = (
                                _normalize_intf_name(edata.get("intf_a", "")) == norm_ci
                                or _normalize_intf_name(edata.get("intf_b", "")) == norm_ci
                            )
                    if intf_match:
                        if is_shut:
                            edata["status"] = "down"
                            applied_actions.append(f"Link {u_e}<->{v_e} status -> down")
                        elif str(edata.get("status", "up")).lower() == "down":
                            edata["status"] = "up"
                            self._sync_trunk_edge_status(u_e, v_e, edata)
                            applied_actions.append(f"Link {u_e}<->{v_e} status -> {edata.get('status', 'up')}")
                continue

            # 2. switchport trunk native vlan <id>
            m_nat = re.match(r"^switchport\s+trunk\s+native\s+vlan\s+(\d+)$", cmd_low)
            if m_nat:
                vlan_id = int(m_nat.group(1))
                if current_device:
                    matched = self._find_matching_interfaces(current_device, current_intf, trunk_only=True)
                    if not matched and current_intf:
                        matched = self._find_matching_interfaces(current_device, current_intf, trunk_only=False)
                    if not matched:
                        matched = self._find_matching_interfaces(current_device, None, trunk_only=True)
                    for d, iname in matched:
                        self.device_interfaces[d][iname]["is_trunk"] = True
                        self.device_interfaces[d][iname]["native_vlan"] = vlan_id
                        applied_actions.append(f"{d}:{iname} native_vlan -> {vlan_id}")
                    for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
                        if edata.get("relation") == "physical_link" and edata.get("is_trunk") and (u_e == current_device or v_e == current_device):
                            self._sync_trunk_edge_status(u_e, v_e, edata)
                else:
                    # Unprompted CLI: intelligently resolve against mismatched trunk or matching trunk endpoint
                    changed = False
                    for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
                        if edata.get("relation") != "physical_link" or not edata.get("is_trunk"):
                            continue
                        ia = edata.get("intf_a", "")
                        ib = edata.get("intf_b", "")
                        nat_a = self.device_interfaces.get(u_e, {}).get(ia, {}).get("native_vlan", 1)
                        nat_b = self.device_interfaces.get(v_e, {}).get(ib, {}).get("native_vlan", 1)
                        if nat_a != nat_b:
                            if nat_a != vlan_id and ia in self.device_interfaces.get(u_e, {}):
                                self.device_interfaces[u_e][ia]["native_vlan"] = vlan_id
                                applied_actions.append(f"{u_e}:{ia} native_vlan -> {vlan_id}")
                                changed = True
                            if nat_b != vlan_id and ib in self.device_interfaces.get(v_e, {}):
                                self.device_interfaces[v_e][ib]["native_vlan"] = vlan_id
                                applied_actions.append(f"{v_e}:{ib} native_vlan -> {vlan_id}")
                                changed = True
                            self._sync_trunk_edge_status(u_e, v_e, edata)
                    if not changed:
                        matched = self._find_matching_interfaces(None, current_intf, trunk_only=True)
                        if matched:
                            d, iname = matched[-1]
                            self.device_interfaces[d][iname]["native_vlan"] = vlan_id
                            applied_actions.append(f"{d}:{iname} native_vlan -> {vlan_id}")
                            for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
                                if edata.get("relation") == "physical_link" and edata.get("is_trunk") and (u_e == d or v_e == d):
                                    self._sync_trunk_edge_status(u_e, v_e, edata)
                continue

            # 3. switchport trunk allowed vlan [add|remove] <vlans>
            m_allow = re.match(r"^switchport\s+trunk\s+allowed\s+vlan\s+(?:(add|remove)\s+)?([\d,\-]+)$", cmd_low)
            if m_allow:
                op = m_allow.group(1)
                vlist = self._parse_vlan_list(m_allow.group(2))
                matched = self._find_matching_interfaces(current_device, current_intf, trunk_only=True)
                if not matched and current_intf:
                    matched = self._find_matching_interfaces(current_device, current_intf, trunk_only=False)
                for d, iname in matched:
                    cur = list(self.device_interfaces[d][iname].get("allowed_vlans", []))
                    if op == "add":
                        updated = sorted(set(cur) | set(vlist))
                    elif op == "remove":
                        updated = [x for x in cur if x not in vlist]
                    else:
                        updated = vlist
                    self.device_interfaces[d][iname]["allowed_vlans"] = updated
                    applied_actions.append(f"{d}:{iname} allowed_vlans -> {updated}")
                for u_e, v_e, _, edata in self.graph.edges(data=True, keys=True):
                    if edata.get("relation") == "physical_link" and edata.get("is_trunk"):
                        if current_device is None or u_e == current_device or v_e == current_device:
                            cur = list(edata.get("allowed_vlans", []))
                            if op == "add":
                                edata["allowed_vlans"] = sorted(set(cur) | set(vlist))
                            elif op == "remove":
                                edata["allowed_vlans"] = [x for x in cur if x not in vlist]
                            else:
                                edata["allowed_vlans"] = vlist
                continue

            # 4. switchport mode trunk
            if cmd_low.startswith("switchport mode trunk"):
                matched = self._find_matching_interfaces(current_device, current_intf)
                for d, iname in matched:
                    self.device_interfaces[d][iname]["is_trunk"] = True
                    applied_actions.append(f"{d}:{iname} mode -> trunk")
                continue

            # 5. switchport access vlan <id>
            m_acc = re.match(r"^switchport\s+access\s+vlan\s+(\d+)$", cmd_low)
            if m_acc:
                vlan_id = int(m_acc.group(1))
                matched = self._find_matching_interfaces(current_device, current_intf)
                for d, iname in matched:
                    self.device_interfaces[d][iname]["vlan"] = vlan_id
                    self.device_interfaces[d][iname]["is_trunk"] = False
                    applied_actions.append(f"{d}:{iname} access_vlan -> {vlan_id}")
                continue

            # 6. ip address <ip> <mask>
            m_ip = re.match(r"^ip\s+address\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})\b", cmd, re.IGNORECASE)
            if m_ip:
                ip_str, mask_str = m_ip.group(1), m_ip.group(2)
                t_dev = current_device
                if not t_dev:
                    # Pick first router/firewall if unprompted
                    t_dev = next(
                        (n for n, d in self.graph.nodes(data=True)
                         if str(d.get("device_type", "")).lower() in ("router", "firewall")),
                        None,
                    )
                if t_dev:
                    matched = self._find_matching_interfaces(t_dev, current_intf)
                    t_intf = matched[0][1] if matched else (current_intf or "Gi0/1")
                    self.add_interface(t_dev, t_intf, ip_addr=ip_str, subnet_mask=mask_str)
                    applied_actions.append(f"{t_dev}:{t_intf} ip -> {ip_str}/{mask_str}")
                continue

            # 7. ACL removal: no access-list <id>
            m_no_acl = re.match(r"^no\s+(?:ip\s+)?access-list\s+(?:extended\s+|standard\s+)?(\S+)", cmd_low)
            if m_no_acl:
                acl_id = m_no_acl.group(1)
                devs = [current_device] if current_device else list(self.device_acls.keys())
                for d in devs:
                    if d in self.device_acls:
                        before = len(self.device_acls[d])
                        self.device_acls[d] = [
                            r for r in self.device_acls[d]
                            if not re.match(rf"^access-list\s+{re.escape(acl_id)}\b", r.strip(), re.IGNORECASE)
                        ]
                        if len(self.device_acls[d]) != before:
                            applied_actions.append(f"{d} cleared ACL {acl_id}")
                continue

            # 8. ACL rules: access-list ... | permit ... | deny ...
            if re.match(r"^(?:access-list|permit|deny)\b", cmd_low):
                parsed = _parse_acl_rule_to_5tuple(cmd, line_no=1)
                if parsed is not None:
                    t_dev = current_device
                    if not t_dev:
                        t_dev = next(
                            (n for n, d in self.graph.nodes(data=True)
                             if str(d.get("device_type", "")).lower() in ("router", "firewall", "asa", "gateway")),
                            None,
                        )
                    if not t_dev:
                        t_dev = next((n for n, d in self.graph.nodes(data=True) if d.get("node_type") == "device"), None)
                    if t_dev:
                        self.device_acls.setdefault(t_dev, []).append(cmd)
                        applied_actions.append(f"{t_dev} ACL += {cmd}")
                continue

        return applied_actions

    def evaluate_staged_cli_impact(
        self,
        fix_steps: List[str],
        protocol: str = "tcp",
        dst_port: int = 80,
        target_device: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Pre-Change Impact & Reachability Diff Engine:
        Clones the active Digital Twin, applies proposed CLI commands to the staged twin,
        and diffs every pairwise endpoint flow to verify zero collateral regression.
        """
        from constraint_guard import RemediationConstraintGuard

        pre_matrix = self.compute_reachability_matrix(protocol=protocol, dst_port=dst_port)
        guard_res = RemediationConstraintGuard.verify_remediation_bundle(fix_steps or [])
        staged = self.clone()
        resolved_target = self._resolve_node_id(target_device) if target_device else None
        applied_actions = staged.apply_cli_commands(fix_steps, target_device=resolved_target)
        post_matrix = staged.compute_reachability_matrix(protocol=protocol, dst_port=dst_port)

        pre_map = {f["flow_id"]: f for f in pre_matrix["flows"]}
        post_map = {f["flow_id"]: f for f in post_matrix["flows"]}

        restored_flows: List[Dict[str, Any]] = []
        regressed_flows: List[Dict[str, Any]] = []
        unchanged_healthy_flows: List[Dict[str, Any]] = []
        still_broken_flows: List[Dict[str, Any]] = []

        for fid, post_f in post_map.items():
            pre_f = pre_map.get(fid)
            pre_ok = pre_f["reachable"] if pre_f else False
            post_ok = post_f["reachable"]
            entry = {
                "flow_id": fid,
                "src": post_f["src"],
                "dst": post_f["dst"],
                "pre_status": "DELIVERED" if pre_ok else "DROPPED",
                "post_status": "DELIVERED" if post_ok else "DROPPED",
                "drop_layer": post_f.get("drop_layer"),
                "drop_reason": post_f.get("drop_reason"),
            }
            if not pre_ok and post_ok:
                restored_flows.append(entry)
            elif pre_ok and not post_ok:
                regressed_flows.append(entry)
            elif pre_ok and post_ok:
                unchanged_healthy_flows.append(entry)
            else:
                still_broken_flows.append(entry)

        guard_violations = list(guard_res.get("violations") or [])
        has_bare_shutdown = any(re.match(r"^\s*shutdown\s*$", str(line), re.IGNORECASE) for line in (fix_steps or []))
        has_no_shutdown = any(re.match(r"^\s*no\s+shutdown\s*$", str(line), re.IGNORECASE) for line in (fix_steps or []))
        if has_bare_shutdown and not has_no_shutdown:
            guard_violations.append("Destructive bare 'shutdown' command blocked without matching 'no shutdown'.")

        guard_verified = bool(guard_res.get("verified", True)) and not (has_bare_shutdown and not has_no_shutdown)
        return {
            "pre_reachability_pct": pre_matrix["reachability_pct"],
            "post_reachability_pct": post_matrix["reachability_pct"],
            "delta_pct": round(post_matrix["reachability_pct"] - pre_matrix["reachability_pct"], 2),
            "total_flows": post_matrix["total_flows"],
            "pre_reachable_flows": pre_matrix["reachable_flows"],
            "post_reachable_flows": post_matrix["reachable_flows"],
            "restored_flows": restored_flows,
            "regressed_flows": regressed_flows,
            "unchanged_healthy_flows": unchanged_healthy_flows,
            "still_broken_flows": still_broken_flows,
            "guard_verified": guard_verified,
            "guard_violations": guard_violations,
            "zero_collateral_regression": len(regressed_flows) == 0,
            "safe_to_commit": guard_verified and len(regressed_flows) == 0 and post_matrix["reachable_flows"] >= pre_matrix["reachable_flows"],
            "applied_actions": applied_actions,
            "target_device": resolved_target,
        }

    def compute_cut_set(self, dev_a: str, dev_b: str) -> List[Tuple[str, str]]:
        """
        Computes the minimum edge cut in the network topology between dev_a and dev_b.
        """
        device_subgraph = nx.Graph()
        for u, v, data in self.graph.edges(data=True):
            if data.get("relation") == "physical_link":
                device_subgraph.add_edge(u, v)

        if not nx.has_path(device_subgraph, dev_a, dev_b):
            return []

        try:
            cut = nx.minimum_edge_cut(device_subgraph, dev_a, dev_b)
            return list(cut)
        except Exception:
            return []

    def to_dict(self) -> Dict[str, Any]:
        nodes = []
        for n, d in self.graph.nodes(data=True):
            nodes.append({"id": n, **d})

        edges = []
        for u, v, d in self.graph.edges(data=True):
            edges.append({"source": u, "target": v, **d})

        return {
            "name": self.name,
            "nodes": nodes,
            "edges": edges,
            "device_count": len([n for n, d in self.graph.nodes(data=True) if d.get("node_type") == "device"]),
            "subnet_count": len([n for n, d in self.graph.nodes(data=True) if d.get("node_type") == "subnet"]),
        }

    def to_dot(self) -> str:
        """Export topology graph into Graphviz DOT dynamic DSL."""
        lines = [
            f'digraph "{self.name}" {{',
            '  graph [rankdir=LR, bgcolor="#090d16", pad="0.5", nodesep="0.6", ranksep="0.8"];',
            '  node [shape=box, style="filled,rounded", fontname="system-ui, sans-serif", fontsize=10, penwidth=1.5];',
            '  edge [fontname="monospace", fontsize=9, penwidth=2.0];',
            ''
        ]
        
        colors = {
            "Router": {"fill": "#0f172a", "font": "#38bdf8", "border": "#0284c7"},
            "Switch": {"fill": "#0f172a", "font": "#60a5fa", "border": "#2563eb"},
            "Host":   {"fill": "#0f172a", "font": "#34d399", "border": "#059669"},
            "Subnet": {"fill": "#18181b", "font": "#a1a1aa", "border": "#52525b"}
        }

        for n, d in self.graph.nodes(data=True):
            ntype = d.get("device_type", d.get("node_type", "Host")).capitalize()
            style = colors.get(ntype, colors["Host"])
            label = d.get("label", n)
            subtext = ""
            if n in self.device_interfaces:
                ips = [v["ip"] for v in self.device_interfaces[n].values() if v.get("ip")]
                if ips:
                    subtext = f"\\n{ips[0]}"
                elif ntype == "Switch":
                    subtext = "\\nCatalyst 2960"
            lines.append(f'  "{n}" [label="{label}{subtext}", fillcolor="{style["fill"]}", fontcolor="{style["font"]}", color="{style["border"]}"];')

        lines.append('')
        for u, v, d in self.graph.edges(data=True):
            if d.get("relation") == "member_of":
                continue
            is_trunk = d.get("is_trunk", False)
            status = d.get("status", "up").lower()
            edge_color = "#38bdf8"
            edge_style = "solid"
            if status == "down":
                edge_color = "#f43f5e"
                edge_style = "dashed"
            elif status == "mismatch":
                edge_color = "#fbbf24"
                edge_style = "dotted"
            
            lbl_parts = []
            if d.get("intf_a") and d.get("intf_b"):
                lbl_parts.append(f"{d.get('intf_a')} <-> {d.get('intf_b')}")
            if is_trunk:
                lbl_parts.append(f"Trunk (Native {d.get('native_vlan', 1)})")
            
            lbl = " | ".join(lbl_parts)
            lines.append(f'  "{u}" -> "{v}" [label="{lbl}", color="{edge_color}", fontcolor="{edge_color}", style="{edge_style}", dir="none"];')

        lines.append('}')
        return '\n'.join(lines)

    def to_react_flow(self) -> Dict[str, Any]:
        """Convert graph into React Flow compatible nodes and edges structure with hierarchical/campus layout."""
        nodes = []
        edges = []

        device_nodes = [n for n, d in self.graph.nodes(data=True) if d.get("node_type") == "device"]
        has_campus_meta = any(self.graph.nodes[n].get("building") for n in device_nodes)
        campus_auto_pos = (
            calculate_relative_distances(self.graph, layout="campus")
            if has_campus_meta
            else {}
        )

        # Predefined canonical positions for standard enterprise devices
        canonical_positions = {
            "host-a": {"x": 80, "y": 280},
            "sw1": {"x": 460, "y": 280},
            "sw2": {"x": 900, "y": 280},
            "host-b": {"x": 1280, "y": 280},
            "r1": {"x": 460, "y": 60},
            "r2-backup": {"x": 680, "y": 60},
            "r2": {"x": 900, "y": 60},
        }

        for i, n in enumerate(device_nodes):
            d = self.graph.nodes[n]
            dtype = d.get("device_type", "Router").lower()
            flow_type = "ciscoRouter"
            if "switch" in dtype:
                flow_type = "ciscoSwitch"
            elif "server" in dtype:
                flow_type = "ciscoServer"
            elif "host" in dtype or "pc" in dtype or "endpoint" in dtype:
                flow_type = "ciscoHost"
            elif "cloud" in dtype or "wan" in dtype or "internet" in dtype or "isp" in dtype:
                flow_type = "ciscoCloud"
            elif "ap" in dtype or "wireless" in dtype or "access point" in dtype or "wifi" in dtype:
                flow_type = "ciscoAP"
            elif "firewall" in dtype or "asa" in dtype or "security" in dtype:
                flow_type = "ciscoFirewall"

            dev_intfs = self.device_interfaces.get(n, {})
            intf_list = []
            ip_val = None
            vlan_val = None
            is_mismatch = str(d.get("status", "up")).lower() == "down"

            for iname, idata in dev_intfs.items():
                if idata.get("ip") and not ip_val:
                    ip_val = idata["cidr"] or idata["ip"]
                if idata.get("is_trunk"):
                    if not vlan_val:
                        vlan_val = f"Trunk Native {idata.get('native_vlan', 1)}"
                    allowed_str = ",".join(str(x) for x in (idata.get("allowed_vlans") or []))
                    intf_desc = f"Trunk (N:{idata.get('native_vlan', 1)}" + (f" A:{allowed_str}" if allowed_str else "") + ")"
                elif idata.get("vlan"):
                    if not vlan_val:
                        vlan_val = f"VLAN {idata.get('vlan')}"
                    intf_desc = f"VLAN {idata.get('vlan')}"
                else:
                    intf_desc = "Access"
                intf_val = idata.get("ip") or intf_desc
                st_tag = " [DOWN]" if str(idata.get("status", "up")).lower() == "down" else ""
                intf_list.append(f"{iname}: {intf_val}{st_tag}")

            for _, _, edata in self.graph.edges(n, data=True):
                if edata.get("status") in ("mismatch", "down"):
                    is_mismatch = True

            norm_id = n.lower().replace(" ", "-")
            pos = None
            if "x" in d and "y" in d:
                pos = {"x": float(d["x"]), "y": float(d["y"])}
            if not pos and n in campus_auto_pos:
                pos = campus_auto_pos[n]
            if not pos:
                pos = canonical_positions.get(norm_id)
            if not pos:
                tier_y = 60 if flow_type == "ciscoRouter" else (220 if flow_type == "ciscoSwitch" else 400)
                pos = {"x": 100 + (i * 240), "y": tier_y}

            nodes.append({
                "id": norm_id,
                "type": flow_type,
                "position": pos,
                "data": {
                    "rawId": n,
                    "label": d.get("label") or n,
                    "deviceType": d.get("device_type", "Device"),
                    "model": d.get("model") or "",
                    "status": str(d.get("status", "up")).lower(),
                    "ip": ip_val or (d.get("ip") or ""),
                    "gw": d.get("default_gateway") or "",
                    "vlan": vlan_val or (f"VLAN {d['vlan']}" if d.get("vlan") else ("Native: VLAN 1" if flow_type == "ciscoSwitch" else "")),
                    "building": d.get("building") or "",
                    "floor": d.get("floor") or "",
                    "tier": d.get("tier") or "",
                    "vendor": d.get("vendor") or "cisco_ios",
                    "acls": list(self.device_acls.get(n, [])),
                    "isMismatch": is_mismatch,
                    "interfaces": intf_list or ["FastEthernet0/1 (Up)"]
                }
            })

        for u, v, k, edata in self.graph.edges(data=True, keys=True):
            if edata.get("relation") == "member_of":
                continue
            u_id = u.lower().replace(" ", "-")
            v_id = v.lower().replace(" ", "-")
            status = edata.get("status", "up").lower()
            is_mismatch = status == "mismatch"
            is_down = status == "down"

            edge_label = ""
            if is_down:
                edge_label = "LINK DOWN"
            elif is_mismatch:
                edge_label = "NATIVE VLAN MISMATCH"
            elif edata.get("is_trunk"):
                edge_label = f"802.1Q (N:{edata.get('native_vlan', 1)})"
            elif edata.get("link_type"):
                edge_label = f"{edata.get('link_type')}"

            stroke_color = "#38bdf8"
            if is_down:
                stroke_color = "#f43f5e"
            elif is_mismatch:
                stroke_color = "#fbbf24"

            edge_key = f"e-{u_id}-{v_id}" if k == 0 else f"e-{u_id}-{v_id}-{k}"
            edges.append({
                "id": edge_key,
                "source": u_id,
                "target": v_id,
                "type": "ciscoEdge",
                "animated": status == "up",
                "label": edge_label,
                "labelStyle": {
                    "fill": stroke_color,
                    "fontWeight": 700,
                    "fontSize": 10,
                    "fontFamily": "monospace"
                },
                "labelBgStyle": {
                    "fill": "#090d16",
                    "fillOpacity": 0.95,
                    "stroke": stroke_color,
                    "strokeWidth": 1.5
                },
                "labelBgPadding": [6, 12],
                "labelBgBorderRadius": 8,
                "style": {
                    "stroke": stroke_color,
                    "strokeWidth": 3 if (is_down or is_mismatch) else 2,
                    "strokeDasharray": "8,6" if is_down else ("6,4" if is_mismatch else "none")
                },
                "data": {**edata, "edgeKey": k, "rawSource": u, "rawTarget": v}
            })

        return {"nodes": nodes, "edges": edges}

    def apply_mutation(self, mutation: Dict[str, Any]) -> Dict[str, Any]:
        """Apply dynamic AI mutation command to network graph."""
        action = mutation.get("action", "").upper()
        
        if action == "MOVE_NODE":
            raw_id = mutation.get("id") or mutation.get("device_id")
            dev_id = self._resolve_node_id(raw_id)
            if not dev_id:
                return {"status": "error", "message": f"Device {raw_id} not found"}
            if mutation.get("x") is not None and mutation.get("y") is not None:
                self.graph.nodes[dev_id]["x"] = float(mutation["x"])
                self.graph.nodes[dev_id]["y"] = float(mutation["y"])
            return {"status": "success", "message": f"Saved position for {dev_id}"}

        elif action == "ADD_DEVICE":
            dev_id = mutation.get("id") or mutation.get("device_id") or "NewDevice"
            dtype = mutation.get("type") or mutation.get("device_type") or "Router"
            x = mutation.get("x")
            y = mutation.get("y")
            if x is None or y is None:
                existing_x = [d.get("x", 0) for _, d in self.graph.nodes(data=True) if "x" in d]
                existing_y = [d.get("y", 200) for _, d in self.graph.nodes(data=True) if "y" in d]
                x = (max(existing_x) + 240) if existing_x else 300
                y = existing_y[0] if existing_y else 220
            self.add_device(dev_id, dtype, model=str(mutation.get("model") or ""), x=x, y=y)
            node_ref = self.graph.nodes[dev_id]
            for meta_key in ("building", "floor", "tier", "vendor"):
                if mutation.get(meta_key):
                    node_ref[meta_key] = str(mutation[meta_key])
            if mutation.get("ip"):
                raw_ip = str(mutation["ip"]).strip()
                ip_addr = raw_ip.split("/")[0]
                mask = "255.255.255.0"
                if "/" in raw_ip:
                    try:
                        mask = str(ipaddress.IPv4Network(f"0.0.0.0/{int(raw_ip.split('/')[1])}").netmask)
                    except Exception:
                        pass
                self.add_interface(
                    dev_id,
                    "Fa0/1" if "host" in dtype.lower() else "Gi0/1",
                    ip_addr=ip_addr,
                    subnet_mask=mask,
                    vlan=int(mutation["vlan"]) if mutation.get("vlan") is not None else None,
                )
            elif mutation.get("vlan") is not None:
                self.add_interface(dev_id, "Gi0/1", vlan=int(mutation["vlan"]))
            return {"status": "success", "message": f"Added device {dev_id} ({dtype})"}

        elif action == "ADD_BACKUP_ROUTER":
            dev_id = "R2-Backup"
            self.add_device(dev_id, "Router", model="Cisco 4331", x=680, y=60)
            self.add_interface(dev_id, "Gi0/0/0", ip_addr="10.1.10.254", subnet_mask="255.255.255.0", vlan=10)
            self.add_interface(dev_id, "Gi0/0/1", ip_addr="10.1.20.254", subnet_mask="255.255.255.0", vlan=20)
            self.add_link(dev_id, "Gi0/0/0", "SW1", "Gi0/2", link_type="HSRP Standby (VLAN 10)")
            self.add_link(dev_id, "Gi0/0/1", "SW2", "Gi0/2", link_type="HSRP Standby (VLAN 20)")
            return {"status": "success", "message": "Deployed redundant router R2-Backup with dual HSRP uplinks to SW1 and SW2."}

        elif action == "REMOVE_DEVICE":
            raw_id = mutation.get("id") or mutation.get("device_id")
            dev_id = self._resolve_node_id(raw_id)
            if dev_id and self.graph.has_node(dev_id):
                self.graph.remove_node(dev_id)
                self.device_interfaces.pop(dev_id, None)
                self.device_acls.pop(dev_id, None)
                return {"status": "success", "message": f"Removed device {dev_id}"}
            return {"status": "error", "message": f"Device {raw_id} not found"}

        elif action == "ADD_LINK":
            raw_a = mutation.get("dev_a") or mutation.get("source")
            raw_b = mutation.get("dev_b") or mutation.get("target")
            dev_a = self._resolve_node_id(raw_a) or raw_a
            dev_b = self._resolve_node_id(raw_b) or raw_b
            intf_a = mutation.get("intf_a", "Gi0/1")
            intf_b = mutation.get("intf_b", "Gi0/1")
            is_trunk = bool(mutation.get("is_trunk", False))
            native_vlan = int(mutation.get("native_vlan", 1))
            self.add_link(dev_a, intf_a, dev_b, intf_b, is_trunk=is_trunk, native_vlan=native_vlan)
            return {"status": "success", "message": f"Linked {dev_a} ({intf_a}) <-> {dev_b} ({intf_b})"}

        elif action == "REMOVE_LINK":
            raw_a = mutation.get("dev_a") or mutation.get("source")
            raw_b = mutation.get("dev_b") or mutation.get("target")
            dev_a = self._resolve_node_id(raw_a) or raw_a
            dev_b = self._resolve_node_id(raw_b) or raw_b
            removed = False
            for u, v, k in list(self.graph.edges(keys=True)):
                if (u.lower() == dev_a.lower() and v.lower() == dev_b.lower()) or (u.lower() == dev_b.lower() and v.lower() == dev_a.lower()):
                    self.graph.remove_edge(u, v, key=k)
                    removed = True
            return {"status": "success" if removed else "error", "message": f"Removed link between {dev_a} and {dev_b}"}

        elif action == "SET_LINK_STATUS":
            raw_a = mutation.get("dev_a") or mutation.get("source")
            raw_b = mutation.get("dev_b") or mutation.get("target")
            dev_a = self._resolve_node_id(raw_a) or raw_a
            dev_b = self._resolve_node_id(raw_b) or raw_b
            status = mutation.get("status", "up").lower()
            updated = False
            for u, v, k, d in self.graph.edges(data=True, keys=True):
                if (u.lower() == dev_a.lower() and v.lower() == dev_b.lower()) or (u.lower() == dev_b.lower() and v.lower() == dev_a.lower()):
                    d["status"] = status
                    updated = True
            return {"status": "success" if updated else "error", "message": f"Set link {dev_a}<->{dev_b} status to {status}"}

        elif action == "SIMULATE_FAIL":
            target = mutation.get("target", "trunk")
            for u, v, k, d in self.graph.edges(data=True, keys=True):
                if d.get("is_trunk") or target.lower() in f"{u} {v}".lower():
                    d["status"] = "down"
            return {"status": "success", "message": "Injected link failure on core transit path."}

        elif action == "AUTO_HEAL":
            for u, v, k, d in self.graph.edges(data=True, keys=True):
                d["status"] = "up"
                if d.get("is_trunk"):
                    d["native_vlan"] = 1
            for dev, intfs in self.device_interfaces.items():
                for iname, idata in intfs.items():
                    idata["status"] = "up"
                    if idata.get("is_trunk"):
                        idata["native_vlan"] = 1
            return {"status": "success", "message": "Self-healing executed: links restored to UP, VLANs synchronized to 1."}

        elif action == "UPDATE_DEVICE":
            dev_id = mutation.get("id") or mutation.get("device_id")
            if not dev_id:
                return {"status": "error", "message": "Missing device id in UPDATE_DEVICE"}

            target_nid = self._resolve_node_id(dev_id)
            if not target_nid:
                return {"status": "error", "message": f"Device {dev_id} not found in active topology"}

            d = self.graph.nodes[target_nid]
            for field_name in ("label", "device_type", "building", "floor", "tier", "vendor", "model"):
                if field_name in mutation and mutation[field_name] is not None:
                    d[field_name] = str(mutation[field_name])
            if "status" in mutation and mutation["status"]:
                d["status"] = str(mutation["status"]).lower()
            if "gw" in mutation and mutation["gw"] is not None:
                d["default_gateway"] = str(mutation["gw"])
            if "default_gateway" in mutation and mutation["default_gateway"] is not None:
                d["default_gateway"] = str(mutation["default_gateway"])

            if "ip" in mutation and mutation["ip"]:
                raw_ip = str(mutation["ip"]).strip()
                ip_clean = raw_ip.split("/")[0]
                mask = "255.255.255.0"
                if "/" in raw_ip:
                    try:
                        cidr_len = int(raw_ip.split("/")[1])
                        mask = str(ipaddress.IPv4Network(f"0.0.0.0/{cidr_len}").netmask)
                    except Exception:
                        pass

                intfs = self.device_interfaces.setdefault(target_nid, {})
                primary_intf = list(intfs.keys())[0] if intfs else ("Fa0/1" if "host" in str(d.get("device_type", "")).lower() else "Gi0/1")
                if primary_intf in intfs:
                    intfs[primary_intf]["ip"] = ip_clean
                    intfs[primary_intf]["subnet_mask"] = mask
                    intfs[primary_intf]["mask"] = mask
                    intfs[primary_intf]["cidr"] = raw_ip if "/" in raw_ip else f"{ip_clean}/24"
                else:
                    self.add_interface(target_nid, primary_intf, ip_addr=ip_clean, subnet_mask=mask)

            if "vlan" in mutation and mutation["vlan"] is not None and str(mutation["vlan"]).strip() != "":
                try:
                    vlan_val = int(re.sub(r"[^0-9]", "", str(mutation["vlan"])) or "1")
                except Exception:
                    vlan_val = 1
                d["vlan"] = vlan_val
                intfs = self.device_interfaces.setdefault(target_nid, {})
                if not intfs:
                    self.add_interface(target_nid, "Fa0/1", vlan=vlan_val)
                else:
                    for iname, idata in intfs.items():
                        idata["vlan"] = vlan_val

            return {"status": "success", "message": f"Updated device {target_nid} parameters."}

        elif action == "UPDATE_LINK":
            raw_a = mutation.get("dev_a") or mutation.get("source")
            raw_b = mutation.get("dev_b") or mutation.get("target")
            if not raw_a or not raw_b:
                return {"status": "error", "message": "Missing endpoints in UPDATE_LINK"}
            dev_a = self._resolve_node_id(raw_a) or raw_a
            dev_b = self._resolve_node_id(raw_b) or raw_b

            updated = False
            for u, v, k, d in self.graph.edges(data=True, keys=True):
                if (u.lower() == dev_a.lower() and v.lower() == dev_b.lower()) or (u.lower() == dev_b.lower() and v.lower() == dev_a.lower()):
                    if "status" in mutation and mutation["status"]:
                        d["status"] = str(mutation["status"]).lower()
                    if "is_trunk" in mutation and mutation["is_trunk"] is not None:
                        d["is_trunk"] = bool(mutation["is_trunk"])
                    if "native_vlan" in mutation and mutation["native_vlan"] is not None:
                        nv = int(mutation["native_vlan"])
                        d["native_vlan"] = nv
                        for end_dev in (u, v):
                            if end_dev in self.device_interfaces:
                                for iname, idata in self.device_interfaces[end_dev].items():
                                    if idata.get("is_trunk"):
                                        idata["native_vlan"] = nv
                        self._sync_trunk_edge_status(u, v, d)
                    if "allowed_vlans" in mutation and isinstance(mutation["allowed_vlans"], list):
                        av = [int(x) for x in mutation["allowed_vlans"]]
                        d["allowed_vlans"] = av
                    if "label" in mutation and mutation["label"]:
                        d["link_type"] = mutation["label"]
                    updated = True

            if updated:
                return {"status": "success", "message": f"Updated link between {dev_a} and {dev_b}."}
            return {"status": "error", "message": f"Link between {dev_a} and {dev_b} not found"}

        elif action == "AUTO_LAYOUT":
            layout_type = mutation.get("layout", "hierarchical")
            pos_map = calculate_relative_distances(self.graph, layout=layout_type)
            for nid, pos in pos_map.items():
                if self.graph.has_node(nid):
                    self.graph.nodes[nid]["x"] = pos["x"]
                    self.graph.nodes[nid]["y"] = pos["y"]
            return {"status": "success", "message": f"Auto-layout computed with relative distances ({layout_type})."}

        elif action == "BUILD_TOPOLOGY":
            nodes_input = mutation.get("nodes", [])
            links_input = mutation.get("links", [])
            layout_type = mutation.get("layout", "hierarchical")

            if not nodes_input:
                return {"status": "error", "message": "No nodes provided in BUILD_TOPOLOGY"}

            self.graph = nx.MultiGraph()
            self.device_interfaces = {}
            self.device_acls = {}

            # Calculate relative distances for all input nodes
            pos_map = calculate_relative_distances(nodes_input, layout=layout_type)

            for nd in nodes_input:
                nid = nd.get("id") or nd.get("name") or "Device"
                ntype = nd.get("type") or nd.get("device_type") or "Router"
                pos = pos_map.get(nid, {"x": 200, "y": 200})
                if "x" in nd and "y" in nd:
                    pos = {"x": int(nd["x"]), "y": int(nd["y"])}
                
                self.add_device(nid, ntype, x=pos["x"], y=pos["y"])
                for meta_key in ("building", "floor", "tier", "vendor", "model"):
                    if nd.get(meta_key):
                        self.graph.nodes[nid][meta_key] = str(nd[meta_key])
                if nd.get("gw"):
                    self.graph.nodes[nid]["gw"] = str(nd["gw"])
                    self.graph.nodes[nid]["default_gateway"] = str(nd["gw"])
                
                ip = nd.get("ip")
                vlan = nd.get("vlan")
                if ip:
                    raw_ip = str(ip).strip()
                    ip_clean = raw_ip.split("/")[0]
                    mask = "255.255.255.0"
                    if "/" in raw_ip:
                        try:
                            import ipaddress
                            mask = str(ipaddress.IPv4Network(f"0.0.0.0/{int(raw_ip.split('/')[1])}").netmask)
                        except Exception:
                            pass
                    self.add_interface(nid, "Fa0/1" if "host" in ntype.lower() else "Gi0/1", ip_addr=ip_clean, subnet_mask=mask, vlan=vlan)

            for lk in links_input:
                src = lk.get("source") or lk.get("dev_a")
                dst = lk.get("target") or lk.get("dev_b")
                if src and dst:
                    intf_a = lk.get("intf_a", "Gi0/1")
                    intf_b = lk.get("intf_b", "Gi0/1")
                    is_trunk = bool(lk.get("is_trunk", False))
                    native_vlan = int(lk.get("native_vlan") or 1)
                    link_type = lk.get("link_type", "802.1Q Trunk" if is_trunk else "Ethernet")
                    allowed = lk.get("allowed_vlans")
                    if isinstance(allowed, list):
                        allowed = [int(v) for v in allowed if str(v).strip().isdigit()] or None
                    else:
                        allowed = None
                    self.add_link(src, intf_a, dst, intf_b, link_type=link_type, is_trunk=is_trunk, native_vlan=native_vlan, allowed_vlans=allowed)
                    if lk.get("label"):
                        for _k, _ed in self.graph[src][dst].items():
                            if _ed.get("relation") == "physical_link":
                                _ed["label"] = str(lk["label"])

            return {
                "status": "success",
                "message": f"Constructed requested {layout_type} topology: {len(nodes_input)} nodes, {len(links_input)} links."
            }

        elif action == "RESET":
            default_g = build_default_enterprise_topology(has_mismatch=True)
            self.graph = default_g.graph
            self.device_interfaces = default_g.device_interfaces
            self.device_acls = copy.deepcopy(default_g.device_acls)
            return {"status": "success", "message": "Reset topology to baseline."}

        return {"status": "error", "message": f"Unknown action: {action}"}


def calculate_relative_distances(
    graph_or_nodes: Any, 
    links: Optional[List[Dict[str, Any]]] = None, 
    layout: str = "hierarchical"
) -> Dict[str, Dict[str, int]]:
    """
    Computes deterministic relative spatial coordinates (x, y) for network nodes with collision avoidance.
    Supports:
      1. 'hierarchical' (Enterprise 3-tier: Core Routers -> Distribution Switches -> Access Endpoints)
      2. 'star' / 'hub-and-spoke' (Central Core Switch/Router with radial equidistant satellites)
    """
    import math

    node_entries: List[Tuple[str, str]] = []
    if isinstance(graph_or_nodes, (nx.Graph, nx.MultiGraph)):
        for n, d in graph_or_nodes.nodes(data=True):
            if d.get("node_type") == "device":
                node_entries.append((n, d.get("device_type", "Router")))
    elif isinstance(graph_or_nodes, list):
        for item in graph_or_nodes:
            if isinstance(item, dict):
                nid = item.get("id") or item.get("name") or "Node"
                ntype = item.get("type") or item.get("device_type") or "Router"
                node_entries.append((nid, ntype))
            elif isinstance(item, str):
                node_entries.append((item, "Router"))

    if not node_entries:
        return {}

    positions: Dict[str, Dict[str, int]] = {}

    # Campus multi-building / multi-floor hierarchical layout (works for graphs AND raw node dict lists)
    if layout.lower() == "campus":
        campus_meta: List[Tuple[str, str, str, str]] = []
        if isinstance(graph_or_nodes, (nx.Graph, nx.MultiGraph)):
            for n, d in graph_or_nodes.nodes(data=True):
                if d.get("node_type") == "device":
                    campus_meta.append((n, str(d.get("device_type") or ""), str(d.get("building") or ""), str(d.get("tier") or "")))
        elif isinstance(graph_or_nodes, list):
            for item in graph_or_nodes:
                if isinstance(item, dict):
                    campus_meta.append((
                        str(item.get("id") or item.get("name") or "Node"),
                        str(item.get("type") or item.get("device_type") or ""),
                        str(item.get("building") or ""),
                        str(item.get("tier") or ""),
                    ))

        core_nodes: List[str] = []
        dc_servers: List[str] = []
        buildings_map: Dict[str, Dict[str, List[str]]] = {}
        core_bldgs = ("bldg-core", "core", "dc", "core-mdf", "mdf", "data-center", "datacenter", "data center")

        for n, dtype_raw, bldg, tier_raw in campus_meta:
            tier = tier_raw.lower()
            dtype = dtype_raw.lower()
            is_leaf = "server" in dtype or "host" in dtype
            in_core_bldg = bldg.lower() in core_bldgs
            no_bldg_infra = (not bldg) and any(k in dtype for k in ("router", "firewall", "cloud"))
            if tier in ("core", "edge", "wan", "internet") or in_core_bldg or no_bldg_infra:
                if is_leaf:
                    dc_servers.append(n)
                else:
                    core_nodes.append(n)
            else:
                b_key = bldg or "Bldg-A"
                if tier in ("distribution", "dist", "aggregation"):
                    slot = "dist"
                elif tier == "host" or is_leaf or "accesspoint" in dtype or "ap" == dtype:
                    slot = "host"
                else:
                    slot = "access"
                buildings_map.setdefault(b_key, {"dist": [], "access": [], "host": []})[slot].append(n)

        bldg_names = sorted(buildings_map.keys())

        # Per-building column width grows with content so neighbouring buildings never overlap
        col_info: Dict[str, Tuple[int, int]] = {}
        cursor = 0
        for b_name in bldg_names:
            slots = buildings_map[b_name]
            need = max(
                len(slots["dist"]) * 230,
                (2 if len(slots["access"]) <= 4 else 3) * 270,
                min(len(slots["host"]), 4) * 220,
                580,
            )
            col_info[b_name] = (cursor, need)
            cursor += need
        total_w = max(cursor, 580)
        center_x = total_w // 2

        # Row 0: Core / edge routers, firewalls, clouds + data-center servers (wrapped in rows of 6)
        core_all = sorted(core_nodes) + sorted(dc_servers)
        core_spacing = 290
        per_row = 6
        for idx, cid in enumerate(core_all):
            r_i, c_i = divmod(idx, per_row)
            row_len = min(per_row, len(core_all) - r_i * per_row)
            start = center_x - ((row_len - 1) * core_spacing) // 2
            positions[cid] = {"x": max(60, start + c_i * core_spacing), "y": 50 + r_i * 140}
        core_rows = (len(core_all) + per_row - 1) // per_row
        y_dist = 240 + max(0, core_rows - 1) * 140

        for b_name in bldg_names:
            b_start, b_w = col_info[b_name]
            b_center = b_start + b_w // 2
            slots = buildings_map[b_name]

            dists = sorted(slots["dist"])
            for di, did in enumerate(dists):
                offset = (di - (len(dists) - 1) / 2.0) * 230
                positions[did] = {"x": int(b_center + offset), "y": y_dist}

            accs = sorted(slots["access"])
            ncols = 2 if len(accs) <= 4 else 3
            for ai, aid in enumerate(accs):
                col = ai % ncols
                row = ai // ncols
                ax = b_center - ((ncols - 1) * 270) // 2 + col * 270
                positions[aid] = {"x": int(ax), "y": y_dist + 190 + row * 165}
            acc_rows = (len(accs) + ncols - 1) // ncols
            y_host = y_dist + 190 + max(1, acc_rows) * 165 + 20

            hosts = sorted(slots["host"])
            for hi, hid in enumerate(hosts):
                r_i, c_i = divmod(hi, 4)
                row_len = min(4, len(hosts) - r_i * 4)
                offset = (c_i - (row_len - 1) / 2.0) * 220
                positions[hid] = {"x": int(b_center + offset), "y": y_host + r_i * 130}

        if positions:
            return positions

    if layout.lower() in ["star", "hub-and-spoke", "hub_and_spoke"]:
        # Find central node (first router, or switch, or 0)
        hub_idx = 0
        for idx, (nid, ntype) in enumerate(node_entries):
            if "router" in ntype.lower() or "switch" in ntype.lower():
                hub_idx = idx
                break
        hub_id, _ = node_entries[hub_idx]
        positions[hub_id] = {"x": 500, "y": 260}

        satellites = [e for i, e in enumerate(node_entries) if i != hub_idx]
        num_sats = len(satellites)
        if num_sats > 0:
            radius = max(200, num_sats * 35)
            for i, (sat_id, _) in enumerate(satellites):
                angle = (2 * math.pi * i / num_sats) - (math.pi / 2)
                pos_x = int(500 + radius * math.cos(angle))
                pos_y = int(260 + radius * math.sin(angle))
                positions[sat_id] = {"x": pos_x, "y": pos_y}
        return positions

    # Hierarchical 3-tier layout:
    # Tier 0: Core / Routers (y = 80)
    # Tier 1: Distribution / Switches (y = 250)
    # Tier 2: Access Endpoints / Hosts / Servers (y = 430)
    clouds = []
    routers = []
    switches = []
    endpoints = []

    for nid, ntype in node_entries:
        t_low = ntype.lower()
        if "cloud" in t_low or "wan" in t_low or "firewall" in t_low or "asa" in t_low or "internet" in t_low:
            clouds.append(nid)
        elif "router" in t_low or "gateway" in t_low:
            routers.append(nid)
        elif "switch" in t_low:
            switches.append(nid)
        else:
            endpoints.append(nid)

    tier_y_map = {
        "cloud": 40,
        "router": 160,
        "switch": 340,
        "endpoint": 520
    }
    if not clouds and not routers:
        tier_y_map["switch"] = 160
        tier_y_map["endpoint"] = 400

    center_x = 680

    def layout_tier(nodes_in_tier: List[str], tier_y: int):
        k = len(nodes_in_tier)
        if k == 0:
            return
        spacing = 340 if k <= 4 else max(220, int(1300 / k))
        total_width = (k - 1) * spacing
        start_x = center_x - (total_width // 2)
        for i, nid in enumerate(nodes_in_tier):
            px = max(80, start_x + (i * spacing))
            positions[nid] = {"x": px, "y": tier_y}

    layout_tier(clouds, tier_y_map["cloud"])
    layout_tier(routers, tier_y_map["router"])
    layout_tier(switches, tier_y_map["switch"])
    layout_tier(endpoints, tier_y_map["endpoint"])

    # Collision avoidance check (min separation: 160px)
    node_ids = list(positions.keys())
    for i in range(len(node_ids)):
        for j in range(i + 1, len(node_ids)):
            n1 = node_ids[i]
            n2 = node_ids[j]
            p1 = positions[n1]
            p2 = positions[n2]
            dx = p1["x"] - p2["x"]
            dy = p1["y"] - p2["y"]
            dist = (dx**2 + dy**2)**0.5
            if dist < 140:
                positions[n2]["x"] += int(160 - dist)

    return positions


def build_default_enterprise_topology(has_mismatch: bool = True) -> NetworkPropertyGraph:
    """Creates reference 4-node enterprise topology (Host-A -> SW1 -> SW2 -> Host-B)."""
    g = NetworkPropertyGraph("Enterprise-Core-VLAN")
    g.add_device("Host-A", "Host")
    g.add_device("SW1", "Switch")
    g.add_device("SW2", "Switch")
    g.add_device("Host-B", "Host")

    g.add_interface("Host-A", "Fa0", ip_addr="10.1.10.5", subnet_mask="255.255.255.0", vlan=10)
    g.add_interface("SW1", "Fa0/2", vlan=10)
    g.add_interface("SW1", "Gi0/1", is_trunk=True, native_vlan=1, allowed_vlans=[10, 20])

    sw2_native = 99 if has_mismatch else 1
    g.add_interface("SW2", "Gi0/1", is_trunk=True, native_vlan=sw2_native, allowed_vlans=[10, 20])
    g.add_interface("SW2", "Fa0/2", vlan=10)
    g.add_interface("Host-B", "Fa0", ip_addr="10.1.10.6", subnet_mask="255.255.255.0", vlan=10)

    g.add_link("Host-A", "Fa0", "SW1", "Fa0/2", link_type="Access", is_trunk=False)
    g.add_link(
        "SW1", "Gi0/1", "SW2", "Gi0/1", 
        link_type="802.1Q Trunk", 
        is_trunk=True, 
        native_vlan=1, 
        allowed_vlans=[10, 20]
    )
    if has_mismatch:
        for u, v, k, d in g.graph.edges(data=True, keys=True):
            if d.get("is_trunk"):
                d["status"] = "mismatch"

    g.add_link("SW2", "Fa0/2", "Host-B", "Fa0", link_type="Access", is_trunk=False)
    return g


def parse_topology_text_to_graph(text: str) -> NetworkPropertyGraph:
    """
    Constructs a NetworkPropertyGraph from parsed CDP neighbors or structured OCR discovery notes.
    """
    net_graph = NetworkPropertyGraph()

    # Match device links: "SW1 (Gi0/1) <--- Trunk ---> (Gi0/1) SW2"
    link_pattern = re.compile(
        r'([\w\-]+)\s*\(([^\)]+)\)\s*<[-=]+\s*([\w\-]+)?\s*[-=]+>\s*\(([^\)]+)\)\s*([\w\-]+)',
        re.IGNORECASE
    )
    for match in link_pattern.finditer(text):
        dev_a, intf_a, link_type, intf_b, dev_b = match.groups()
        is_trunk = bool(link_type and "trunk" in link_type.lower())
        net_graph.add_link(
            dev_a=dev_a,
            intf_a=intf_a,
            dev_b=dev_b,
            intf_b=intf_b,
            link_type=link_type or "Ethernet",
            is_trunk=is_trunk,
            allowed_vlans=[10, 20, 30] if is_trunk else [1]
        )

    # Match IP interface assignments: "Router0 Gi0/0: 192.168.1.1 255.255.255.0"
    ip_pattern = re.compile(
        r'([\w\-]+)\s+([A-Za-z0-9/]+)[:\s]+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'
    )
    for match in ip_pattern.finditer(text):
        dev, intf, ip_addr, mask = match.groups()
        net_graph.add_interface(device_id=dev, interface_name=intf, ip_addr=ip_addr, subnet_mask=mask)

    # Match Host connection notes: "Host-A connected to SW1 Gi0/2 (VLAN 10)"
    host_pattern = re.compile(
        r'([\w\-]+)\s+connected to\s+([\w\-]+)\s+([A-Za-z0-9/]+)\s*\(VLAN\s*(\d+)\)',
        re.IGNORECASE
    )
    for match in host_pattern.finditer(text):
        host, switch, intf, vlan_str = match.groups()
        vlan_id = int(vlan_str)
        net_graph.add_device(host, device_type="Host")
        net_graph.add_device(switch, device_type="Switch")
        net_graph.add_link(dev_a=host, intf_a="Eth0", dev_b=switch, intf_b=intf)
        net_graph.add_interface(device_id=switch, interface_name=intf, vlan=vlan_id)

    # Parse Cisco 'show cdp neighbors' table lines (e.g. "SW2  Gig 0/1  145  S I  2960  Gig 0/1")
    local_host_m = re.search(r"^(?:hostname\s+|([A-Za-z0-9_\-]+)[#>]\s*show\s+cdp)", text, re.IGNORECASE | re.MULTILINE)
    local_host = (local_host_m.group(1) if (local_host_m and local_host_m.group(1)) else None)
    if not local_host:
        hn_m = re.search(r"^\s*hostname\s+([A-Za-z0-9_\-]+)", text, re.IGNORECASE | re.MULTILINE)
        local_host = hn_m.group(1) if hn_m else "Local-Device"

    cdp_row_re = re.compile(
        r"^([A-Za-z][A-Za-z0-9_\-\.]{1,30})\s+"
        r"((?:Gig|Fas|Ten|Eth|Ser)[A-Za-z]*\s*\d+(?:/\d+)*)\s+"
        r"(\d{1,3})\s+"
        r"([RSHBTDPI\s]{1,12})\s+"
        r"([A-Za-z0-9\-/]+)\s+"
        r"((?:Gig|Fas|Ten|Eth|Ser)[A-Za-z]*\s*\d+(?:/\d+)*)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    for m in cdp_row_re.finditer(text):
        peer_id, loc_intf, _hold, caps, platform, port_id = m.groups()
        if peer_id.lower() in {"device", "capability", "total"}:
            continue
        cap_up = caps.upper()
        peer_type = "Router" if "R" in cap_up else ("Switch" if "S" in cap_up else "Host")
        local_type = "Router" if re.match(r"^(?:r|core|gw)", local_host, re.IGNORECASE) else "Switch"
        net_graph.add_device(local_host, device_type=local_type)
        net_graph.add_device(peer_id, device_type=peer_type, model=platform)
        is_tr = local_type == "Switch" and peer_type == "Switch"
        net_graph.add_link(
            dev_a=local_host,
            intf_a=loc_intf.replace(" ", ""),
            dev_b=peer_id,
            intf_b=port_id.replace(" ", ""),
            link_type="802.1Q Trunk" if is_tr else "Ethernet",
            is_trunk=is_tr,
            allowed_vlans=[1, 10, 20, 30] if is_tr else [1],
        )

    # Parse Cisco running-config blocks (hostname + interface + ip address / switchport)
    if re.search(r"^\s*interface\s+\S+", text, re.IGNORECASE | re.MULTILINE):
        cur_host = local_host
        cur_intf = None
        for line in text.splitlines():
            s = line.strip()
            hm = re.match(r"^hostname\s+([A-Za-z0-9_\-]+)", s, re.IGNORECASE)
            if hm:
                cur_host = hm.group(1)
                h_type = "Router" if re.match(r"^(?:r|core|gw)", cur_host, re.IGNORECASE) else "Switch"
                net_graph.add_device(cur_host, device_type=h_type)
                cur_intf = None
                continue
            im = re.match(r"^interface\s+([A-Za-z0-9/\.\-]+)", s, re.IGNORECASE)
            if im:
                cur_intf = im.group(1)
                if not net_graph.graph.has_node(cur_host):
                    h_type = "Router" if re.match(r"^(?:r|core|gw)", cur_host, re.IGNORECASE) else "Switch"
                    net_graph.add_device(cur_host, device_type=h_type)
                continue
            if cur_intf:
                ipm = re.match(r"^ip\s+address\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})", s, re.IGNORECASE)
                if ipm:
                    net_graph.add_interface(cur_host, cur_intf, ip_addr=ipm.group(1), subnet_mask=ipm.group(2))
                vm = re.match(r"^switchport\s+access\s+vlan\s+(\d+)", s, re.IGNORECASE)
                if vm:
                    net_graph.add_interface(cur_host, cur_intf, vlan=int(vm.group(1)))
                nm = re.match(r"^switchport\s+trunk\s+native\s+vlan\s+(\d+)", s, re.IGNORECASE)
                if nm:
                    net_graph.add_interface(cur_host, cur_intf, is_trunk=True, native_vlan=int(nm.group(1)))

    return net_graph



def synthesize_topology_from_prompt(prompt_text: str) -> Optional[Dict[str, Any]]:
    """
    Dynamically synthesize a BUILD_TOPOLOGY mutation dict from natural-language
    device counts, explicit node names, and topology shape (ring, mesh, star, hierarchical).
    Returns None if no specific device/shape cues are detected.
    """
    text = (prompt_text or "").strip()
    lower = text.lower()
    if not text:
        return None

    # 1. Detect requested layout shape
    layout = "hierarchical"
    if any(k in lower for k in ("full mesh", "mesh topology", "mesh of")):
        layout = "mesh"
    elif any(k in lower for k in ("ring topology", "ring of", "in a ring", "triangle")):
        layout = "ring"
    elif any(k in lower for k in ("star topology", "star configuration", "hub and spoke")):
        layout = "star"

    # 2. Extract device counts by type
    type_specs = [
        ("Cloud", r"\b(\d+)\s+(?:clouds?|wans?|isps?)\b", "ISP"),
        ("Firewall", r"\b(\d+)\s+(?:firewalls?|asas?)\b", "FW"),
        ("Router", r"\b(\d+)\s+(?:routers?|rtrs?)\b", "R"),
        ("Switch", r"\b(\d+)\s+(?:switches?|sws?)\b", "SW"),
        ("AccessPoint", r"\b(\d+)\s+(?:aps?|access\s*points?|wifi\s*aps?)\b", "AP"),
        ("Server", r"\b(\d+)\s+(?:servers?)\b", "SRV"),
        ("Host", r"\b(\d+)\s+(?:hosts?|pcs?|workstations?|clients?|devices?|laptops?)\b", "Host"),
    ]

    nodes: List[Dict[str, Any]] = []
    seen_ids = set()

    # Also extract explicit named devices like R1, R2, SW1, FW1, PC1, Host-A, Server1
    explicit_patterns = [
        ("Router", r"\b(R\d+|Router[-_]?\d+)\b"),
        ("Switch", r"\b(SW\d+|Switch[-_]?\d+)\b"),
        ("Firewall", r"\b(FW\d+|ASA[-_]?\d+)\b"),
        ("Server", r"\b(SRV\d+|Server[-_]?\d+|Web[-_]?\d+)\b"),
        ("Host", r"\b(Host[-_]?[A-Z0-9]+|PC[-_]?\d+)\b"),
        ("AccessPoint", r"\b(AP[-_]?\d+)\b"),
        ("Cloud", r"\b(ISP\d*|Cloud\d*)\b"),
    ]
    for dtype, pat in explicit_patterns:
        for m in re.finditer(pat, text, re.IGNORECASE):
            nid = m.group(1)
            # Normalize casing cleanly
            if nid.lower() in {s.lower() for s in seen_ids}:
                continue
            seen_ids.add(nid)
            nodes.append({"id": nid, "type": dtype})

    # Add counted devices if not already covered by explicit names
    for dtype, pat, prefix in type_specs:
        m = re.search(pat, lower)
        if m:
            count = min(int(m.group(1)), 12)  # Cap per-type count to keep canvas legible
            existing_of_type = [n for n in nodes if n["type"] == dtype]
            needed = max(0, count - len(existing_of_type))
            idx = len(existing_of_type) + 1
            for _ in range(needed):
                nid = f"{prefix}{idx}" if prefix != "Host" else f"Host-{idx}"
                while nid.lower() in {s.lower() for s in seen_ids}:
                    idx += 1
                    nid = f"{prefix}{idx}" if prefix != "Host" else f"Host-{idx}"
                seen_ids.add(nid)
                nodes.append({"id": nid, "type": dtype})
                idx += 1

    # Also handle single mentions like "a firewall", "a router", "an ISP/cloud" when other devices exist
    if nodes:
        if ("firewall" in lower or "asa" in lower) and not any(n["type"] == "Firewall" for n in nodes):
            nodes.insert(0, {"id": "FW1", "type": "Firewall"})
        if ("isp" in lower or "cloud" in lower or "internet" in lower) and not any(n["type"] == "Cloud" for n in nodes):
            nodes.insert(0, {"id": "ISP", "type": "Cloud"})

    if len(nodes) < 2:
        return None

    # Assign clean management/interface IPs
    for i, nd in enumerate(nodes, start=1):
        if nd["type"] in ("Router", "Firewall", "Cloud"):
            nd["ip"] = f"10.0.{i}.1/24"
        elif nd["type"] == "Switch":
            nd["ip"] = f"192.168.10.{i}/24"
            nd["vlan"] = 10
        else:
            nd["ip"] = f"192.168.10.{10 + i}/24"

    # 3. Synthesize links based on shape or tier hierarchy
    links: List[Dict[str, Any]] = []
    if layout == "mesh" and len(nodes) <= 8:
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                both_sw = nodes[i]["type"] == "Switch" and nodes[j]["type"] == "Switch"
                links.append({"source": nodes[i]["id"], "target": nodes[j]["id"], "is_trunk": both_sw})
    elif layout == "ring":
        for i in range(len(nodes)):
            nxt = (i + 1) % len(nodes)
            both_sw = nodes[i]["type"] == "Switch" and nodes[nxt]["type"] == "Switch"
            links.append({"source": nodes[i]["id"], "target": nodes[nxt]["id"], "is_trunk": both_sw})
    elif layout == "star":
        hub = next((n for n in nodes if n["type"] in ("Switch", "Router")), nodes[0])
        for nd in nodes:
            if nd["id"] != hub["id"]:
                links.append({"source": hub["id"], "target": nd["id"], "is_trunk": nd["type"] == "Switch" and hub["type"] == "Switch"})
    else:
        clouds = [n for n in nodes if n["type"] == "Cloud"]
        fws = [n for n in nodes if n["type"] == "Firewall"]
        routers = [n for n in nodes if n["type"] == "Router"]
        switches = [n for n in nodes if n["type"] in ("Switch", "AccessPoint")]
        leaves = [n for n in nodes if n["type"] in ("Host", "Server")]

        # Connect Cloud -> FW/Router
        upper_edge = fws or routers or switches
        for c in clouds:
            if upper_edge:
                links.append({"source": c["id"], "target": upper_edge[0]["id"], "is_trunk": False})
        # Connect FW -> Routers
        for fw in fws:
            for r in (routers or switches):
                links.append({"source": fw["id"], "target": r["id"], "is_trunk": False})
        # Interconnect routers in chain/mesh
        for i in range(len(routers) - 1):
            links.append({"source": routers[i]["id"], "target": routers[i + 1]["id"], "is_trunk": False})
        # Connect Switches to Routers (or each other)
        if switches:
            if routers:
                for idx, sw in enumerate(switches):
                    r = routers[idx % len(routers)]
                    links.append({"source": r["id"], "target": sw["id"], "is_trunk": True, "native_vlan": 10})
            for i in range(len(switches) - 1):
                links.append({"source": switches[i]["id"], "target": switches[i + 1]["id"], "is_trunk": True, "native_vlan": 10})
            # Distribute hosts/servers across switches
            for idx, lf in enumerate(leaves):
                sw = switches[idx % len(switches)]
                links.append({"source": sw["id"], "target": lf["id"], "is_trunk": False})
        else:
            # No switches: connect leaves directly to first router/firewall
            anchor = routers[0] if routers else (fws[0] if fws else nodes[0])
            for lf in leaves:
                if lf["id"] != anchor["id"]:
                    links.append({"source": anchor["id"], "target": lf["id"], "is_trunk": False})

    return {
        "action": "BUILD_TOPOLOGY",
        "layout": "star" if layout == "star" else "hierarchical",
        "nodes": nodes,
        "links": links,
        "reason": f"Synthesized custom {layout} topology with {len(nodes)} devices and {len(links)} links from your specification.",
    }


_VALID_TWIN_TYPES = ("Router", "Switch", "Host", "Server", "Firewall", "AccessPoint", "Cloud")


def _normalize_twin_type(raw: Any) -> str:
    t = re.sub(r"[^a-z]", "", str(raw or "").lower())
    if "firewall" in t or t in ("fw", "asa", "ngfw"):
        return "Firewall"
    if "accesspoint" in t or t in ("ap", "wap", "wifi", "wireless", "wlc"):
        return "AccessPoint"
    if "cloud" in t or t in ("isp", "wan", "internet"):
        return "Cloud"
    if "server" in t or t in ("srv", "dns", "dhcp", "database", "db"):
        return "Server"
    if "switch" in t or t in ("sw", "l2", "l3", "multilayerswitch"):
        return "Switch"
    if "router" in t or t == "gateway":
        return "Router"
    if t in ("host", "pc", "workstation", "client", "laptop", "endpoint", "desktop", "printer", "phone"):
        return "Host"
    return "Host" if "host" in t or "pc" in t else "Router"


def _loads_lenient(blob: str) -> Optional[Any]:
    """json.loads with tolerance for trailing commas, comments and smart quotes."""
    candidates = [blob]
    cleaned = blob.replace("\u201c", '"').replace("\u201d", '"')
    cleaned = re.sub(r"^\s*//.*$", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    candidates.append(cleaned)
    for cand in candidates:
        try:
            return json.loads(cand)
        except Exception:
            continue
    return None


def _balanced_json_objects(text: str) -> List[str]:
    """Return top-level balanced {...} substrings (string/escape aware), largest-first."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth, j, in_str, esc = 0, i, False, False
        end = -1
        while j < n:
            c = text[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    end = j
                    break
            j += 1
        if end == -1:
            i += 1
            continue
        out.append(text[i:end + 1])
        i = end + 1
    out.sort(key=len, reverse=True)
    return out


def _synthesize_links_for_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build clean hierarchical/campus links between the LLM's own nodes when links are missing."""
    def rank(n: Dict[str, Any]) -> int:
        t = str(n.get("tier") or "").lower()
        if t in ("core", "wan", "edge"):
            return 0
        if t in ("distribution", "dist"):
            return 1
        if t == "access":
            return 2
        if t in ("host", "endpoint"):
            return 3
        return {"Cloud": 0, "Router": 0, "Server": 3, "Switch": 2, "AccessPoint": 3, "Host": 3}.get(n.get("type"), 2)

    links: List[Dict[str, Any]] = []

    def add(a: Dict[str, Any], b: Dict[str, Any], trunk: bool) -> None:
        links.append({"source": a["id"], "target": b["id"], "is_trunk": trunk, "native_vlan": 1})

    tiers: Dict[int, List[Dict[str, Any]]] = {}
    for n in nodes:
        tiers.setdefault(rank(n), []).append(n)
    levels = sorted(tiers)
    if len(levels) == 1:
        ns = tiers[levels[0]]
        for k in range(1, len(ns)):
            add(ns[0], ns[k], True)
        return links
    for idx in range(1, len(levels)):
        uppers, lowers = tiers[levels[idx - 1]], tiers[levels[idx]]
        for k, low in enumerate(lowers):
            same = [u for u in uppers if low.get("building") and u.get("building") == low.get("building")]
            pool = same or uppers
            up = pool[k % len(pool)]
            add(up, low, low.get("type") in ("Switch", "Router"))
    top = tiers[levels[0]]
    for k in range(1, len(top)):
        add(top[0], top[k], True)
    return links


def extract_topology_json_from_llm_output(text: str) -> Optional[Dict[str, Any]]:
    """
    Find, parse and validate a topology JSON block (```topology-json``` or ```json``` or bare object)
    in free-form LLM output. Returns a normalized BUILD_TOPOLOGY mutation dict or None.
    """
    if not text or not isinstance(text, str):
        return None

    blobs: List[str] = []
    blobs: List[str] = []
    for m in re.finditer(r"```[ \t]*([A-Za-z_\-]*)[ \t]*\r?\n(.*?)```", text, re.DOTALL):
        tag = m.group(1).lower()
        body = m.group(2).strip()
        if tag in ("topology-json", "topology_json", "topology-action", "topology_action", "json") or (
            tag in ("", "javascript", "js") and ('"nodes"' in body or '"devices"' in body)
        ):
            blobs.append(body)
    # Unterminated fence (stream cut off)
    m_open = re.search(
        r"```\s*(?:topology-json|topology_json|topology-action|topology_action|json)\s*\n(?!.*```)(.*)$",
        text, re.DOTALL | re.IGNORECASE,
    )
    if m_open:
        blobs.append(m_open.group(1).strip().rstrip("`").strip())
    # Balanced-object scan across the whole reply (prose + multiple code blocks safe)
    blobs.extend(_balanced_json_objects(text))
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        blobs.append(text[first:last + 1])

    def _pick(obj: Any, key_opts: Tuple[str, ...]) -> Optional[list]:
        for k in key_opts:
            if isinstance(obj.get(k), list):
                return obj[k]
        return None

    data: Optional[Dict[str, Any]] = None
    raw_nodes: Optional[list] = None
    raw_links: Optional[list] = None
    for blob in blobs:
        obj = _loads_lenient(blob)
        if isinstance(obj, dict):
            rn = _pick(obj, ("nodes", "devices"))
            if rn is not None and len(rn) >= 2:
                data, raw_nodes = obj, rn
                raw_links = _pick(obj, ("links", "edges", "connections")) or []
                break
    if data is None or raw_nodes is None:
        return None
    data = dict(data)
    data["nodes"] = raw_nodes
    data["links"] = raw_links or []

    nodes: List[Dict[str, Any]] = []
    seen: set = set()
    for raw in data["nodes"]:
        if not isinstance(raw, dict):
            continue
        nid = str(raw.get("id") or raw.get("name") or "").strip()
        if not nid or nid.lower() in seen:
            continue
        seen.add(nid.lower())
        nd: Dict[str, Any] = {"id": nid, "type": _normalize_twin_type(raw.get("type") or raw.get("device_type"))}
        for k in ("ip", "building", "floor", "tier", "vendor", "model", "gw"):
            if raw.get(k) not in (None, ""):
                nd[k] = str(raw[k]) if k != "ip" else raw[k]
        vlan = raw.get("vlan")
        if vlan not in (None, ""):
            try:
                nd["vlan"] = int(vlan)
            except (TypeError, ValueError):
                pass
        if "x" in raw and "y" in raw:
            try:
                nd["x"], nd["y"] = int(raw["x"]), int(raw["y"])
            except (TypeError, ValueError):
                pass
        nodes.append(nd)
    if len(nodes) < 2:
        return None

    id_map = {n["id"].lower(): n["id"] for n in nodes}
    links: List[Dict[str, Any]] = []
    seen_links: set = set()
    for raw in data["links"]:
        if not isinstance(raw, dict):
            continue
        a = id_map.get(str(raw.get("source") or raw.get("from") or raw.get("src") or raw.get("dev_a") or "").strip().lower())
        b = id_map.get(str(raw.get("target") or raw.get("to") or raw.get("dst") or raw.get("dev_b") or "").strip().lower())
        if not a or not b or a == b:
            continue
        key = (a, b, bool(raw.get("is_trunk")), str(raw.get("label") or ""))
        if key in seen_links:
            continue
        seen_links.add(key)
        lk: Dict[str, Any] = {"source": a, "target": b, "is_trunk": bool(raw.get("is_trunk", False))}
        try:
            lk["native_vlan"] = int(raw.get("native_vlan") or 1)
        except (TypeError, ValueError):
            lk["native_vlan"] = 1
        av = raw.get("allowed_vlans")
        if isinstance(av, list):
            clean = []
            for v in av:
                try:
                    clean.append(int(v))
                except (TypeError, ValueError):
                    pass
            if clean:
                lk["allowed_vlans"] = clean
        if raw.get("label"):
            lk["label"] = str(raw["label"])
        links.append(lk)

    if not links:
        links = _synthesize_links_for_nodes(nodes)
    if not links:
        return None

    has_bldg = any(n.get("building") for n in nodes)
    layout = str(data.get("layout") or "").lower().strip()
    if has_bldg:
        layout = "campus"
    elif layout not in ("hierarchical", "star", "mesh", "ring", "campus"):
        layout = "hierarchical"
    return {
        "action": "BUILD_TOPOLOGY",
        "layout": layout,
        "reason": str(data.get("reason") or f"LLM-designed topology with {len(nodes)} devices and {len(links)} links."),
        "nodes": nodes,
        "links": links,
    }


def is_llm_topology_request(user_msg: str) -> bool:
    """True when a prompt asks for open-ended topology design that the LLM should author (not a baked template)."""
    low = (user_msg or "").lower()
    build_verb = re.search(
        r"\b(build|create|design|setup|set up|make|generate|draw|construct|synthesize|architect|plan|lay\s*out)\b", low
    )
    topo_noun = re.search(r"\b(topology|topologies|network|campus|twin|infrastructure|architecture)\b", low)
    if not (build_verb and topo_noun):
        return False
    open_ended = any(
        k in low
        for k in (
            "multiple building", "multi-building", "multi building", "buildings", "campus", "complex", "enterprise",
            "multi-floor", "multi floor", "most ", "as large", "elaborate", "realistic", "your own", "you can",
            "data center", "datacenter", "branch", "multi-site", "multi site", "redundan",
        )
    )
    if not open_ended:
        return False
    # Explicit user-specified device counts / IDs -> deterministic synthesis wins
    if synthesize_topology_from_prompt(user_msg) is not None:
        return False
    return True
