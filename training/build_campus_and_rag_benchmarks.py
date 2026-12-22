"""Build Deterministic Multi-Building Campus Evaluation Fixtures (N=20) and
Multi-Vendor Offline RAG Evaluation Fixtures (N=20) for NetSage AI tests.

Every campus scenario spans 3 Buildings x 4 Floors (21 devices: 2 Core routers,
3 Distribution switches, 12 Floor Access switches, and representative floor/DC hosts)
with realistic healthy background configs so raw campus dumps exceed 14,000+ chars
(~3,500–5,500 tokens), realistically exercising 4,096-token edge context limits
when fed unsliced.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from campus_engine import build_campus_from_bundle, extract_fault_cone


def _healthy_access_cli(
    dev_id: str,
    bldg: str,
    floor: str,
    access_vlan: int,
    native_vlan: int = 99,
    uplink_intf: str = "Gi0/1",
) -> str:
    """Realistic healthy floor access switch show output (~550 chars)."""
    return (
        f"! {dev_id} ({bldg} {floor} Access Switch)\n"
        f"{dev_id}# show interfaces status\n"
        f"Port      Name               Status       Vlan       Duplex  Speed Type\n"
        f"{uplink_intf:<9} Uplink-Dist        connected    trunk      a-full a-1000 1000BaseSX\n"
        f"Fa0/1     {bldg}-{floor}-WS01   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"Fa0/2     {bldg}-{floor}-WS02   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"Fa0/3     {bldg}-{floor}-PRN1   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"Fa0/4     {bldg}-{floor}-AP01   connected    {access_vlan:<10} a-full  a-100 10/100BaseTX\n"
        f"{dev_id}# show interfaces trunk\n"
        f"Port        Mode         Encapsulation  Status        Native vlan\n"
        f"{uplink_intf:<11} on           802.1q         trunking      {native_vlan}\n"
        f"Port        Vlans allowed on trunk\n"
        f"{uplink_intf:<11} 10,20,30,40,99\n"
        f"{dev_id}# show spanning-tree vlan {access_vlan}\n"
        f"  Root ID    Priority    24586  (Core-R1/Dist-Root)\n"
        f"  Bridge ID  Priority    32778  ({dev_id})\n"
    )


def _healthy_dist_cli(
    dev_id: str,
    bldg: str,
    ospf_ip: str,
    svi_vlan: int,
    svi_ip: str,
    peer_ip: str,
    native_vlan: int = 99,
) -> str:
    """Realistic healthy building distribution switch show output (~620 chars)."""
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
        f"Port        Vlans allowed on trunk\n"
        f"Gi0/2       10,20,30,40,99\n"
        f"Gi0/3       10,20,30,40,99\n"
        f"{dev_id}# show ip ospf neighbor\n"
        f"Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
        f"10.255.0.1        1   FULL/DR         00:00:34    {peer_ip:<15} GigabitEthernet0/1\n"
        f"{dev_id}# show etherchannel summary\n"
        f"1      Po1(SU)         LACP      Te0/1(P)    Te0/2(P)\n"
    )


def _healthy_core_cli(dev_id: str, loopback: str, peers: List[Tuple[str, str]]) -> str:
    """Realistic healthy campus core router show output (~650 chars)."""
    nbr_lines = "\n".join(
        f"10.255.1.{i}        1   FULL/BDR        00:00:35    {ip:<15} {intf}"
        for i, (ip, intf) in enumerate(peers, 1)
    )
    return (
        f"! {dev_id} (Campus Core Router — Data Center MDF)\n"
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


def build_base_3bldg_4floor_campus(campus_name: str, vlan_base: int = 10) -> Dict[str, Any]:
    """Construct a healthy 21-device (3 Buildings x 4 Floors + 3 Dist + 2 Core + 4 Hosts) campus."""
    v_a, v_b, v_c, v_dc = vlan_base, vlan_base + 10, vlan_base + 20, vlan_base + 30
    devices: List[Dict[str, Any]] = []
    links: List[Dict[str, Any]] = []

    # 2 Core Routers (Data Center / Central MDF)
    devices.append(
        {
            "device_id": "CORE-R1",
            "device_type": "Router",
            "building": "Bldg-Core",
            "floor": "MDF",
            "tier": "core",
            "vendor": "cisco_ios",
            "interfaces": [
                {"name": "Gi0/1", "ip": "10.0.1.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
                {"name": "Gi0/2", "ip": "10.0.2.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
                {"name": "Gi0/3", "ip": "10.0.3.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
                {"name": "Gi0/4", "ip": "10.99.0.1", "subnet_mask": "255.255.255.0", "vlan": v_dc, "status": "up", "protocol": "up"},
            ],
            "static_routes": [
                {"network": "10.10.0.0", "mask": "255.255.0.0", "next_hop": "10.0.1.2"},
                {"network": "10.20.0.0", "mask": "255.255.0.0", "next_hop": "10.0.2.2"},
                {"network": "10.30.0.0", "mask": "255.255.0.0", "next_hop": "10.0.3.2"},
            ],
            "show_output": _healthy_core_cli(
                "CORE-R1",
                "10.255.0.1",
                [("10.0.1.2", "GigabitEthernet0/1"), ("10.0.2.2", "GigabitEthernet0/2"), ("10.0.3.2", "GigabitEthernet0/3")],
            ),
        }
    )
    devices.append(
        {
            "device_id": "CORE-R2",
            "device_type": "Router",
            "building": "Bldg-Core",
            "floor": "MDF",
            "tier": "core",
            "vendor": "cisco_ios",
            "interfaces": [
                {"name": "Gi0/1", "ip": "10.0.11.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
                {"name": "Gi0/2", "ip": "10.0.12.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
                {"name": "Gi0/3", "ip": "10.0.13.1", "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
            ],
            "show_output": _healthy_core_cli(
                "CORE-R2",
                "10.255.0.2",
                [("10.0.11.2", "GigabitEthernet0/1"), ("10.0.12.2", "GigabitEthernet0/2"), ("10.0.13.2", "GigabitEthernet0/3")],
            ),
        }
    )

    bldg_specs = [
        ("Bldg-A", "DIST-A1", "10.0.1.2", "10.0.1.1", "Gi0/1", v_a, "10.10.1.1", "10.10.1.10"),
        ("Bldg-B", "DIST-B1", "10.0.2.2", "10.0.2.1", "Gi0/2", v_b, "10.20.1.1", "10.20.1.10"),
        ("Bldg-C", "DIST-C1", "10.0.3.2", "10.0.3.1", "Gi0/3", v_c, "10.30.1.1", "10.30.1.10"),
    ]

    for b_idx, (bldg, dist_id, dist_ip, core_ip, core_intf, bvlan, svi_ip, host_ip) in enumerate(bldg_specs):
        # Distribution switch
        dist_intfs = [
            {"name": "Gi0/1", "ip": dist_ip, "subnet_mask": "255.255.255.252", "status": "up", "protocol": "up"},
            {"name": f"Vlan{bvlan}", "ip": svi_ip, "subnet_mask": "255.255.255.0", "vlan": bvlan, "status": "up", "protocol": "up"},
        ]
        for fl in range(1, 5):
            dist_intfs.append(
                {
                    "name": f"Gi0/{fl + 1}",
                    "is_trunk": True,
                    "native_vlan": 99,
                    "allowed_vlans": [v_a, v_b, v_c, v_dc, 99],
                    "status": "up",
                    "protocol": "up",
                }
            )
        devices.append(
            {
                "device_id": dist_id,
                "device_type": "Router",
                "building": bldg,
                "floor": "MDF",
                "tier": "distribution",
                "vendor": "cisco_ios",
                "interfaces": dist_intfs,
                "static_routes": [{"network": "0.0.0.0", "mask": "0.0.0.0", "next_hop": core_ip}],
                "show_output": _healthy_dist_cli(dist_id, bldg, dist_ip, bvlan, svi_ip, core_ip),
            }
        )
        links.append({"dev_a": "CORE-R1", "intf_a": core_intf, "dev_b": dist_id, "intf_b": "Gi0/1", "is_trunk": False})

        # 4 Floor Access Switches per Building (12 total across campus!)
        for fl in range(1, 5):
            sw_id = f"ACC-{bldg[-1]}-F{fl}"
            devices.append(
                {
                    "device_id": sw_id,
                    "device_type": "Switch",
                    "building": bldg,
                    "floor": f"F{fl}",
                    "tier": "access",
                    "vendor": "cisco_ios",
                    "interfaces": [
                        {
                            "name": "Gi0/1",
                            "is_trunk": True,
                            "native_vlan": 99,
                            "allowed_vlans": [v_a, v_b, v_c, v_dc, 99],
                            "status": "up",
                            "protocol": "up",
                        },
                        {"name": "Fa0/1", "vlan": bvlan, "status": "up", "protocol": "up"},
                    ],
                    "show_output": _healthy_access_cli(sw_id, bldg, f"F{fl}", bvlan),
                }
            )
            links.append(
                {
                    "dev_a": dist_id,
                    "intf_a": f"Gi0/{fl + 1}",
                    "dev_b": sw_id,
                    "intf_b": "Gi0/1",
                    "is_trunk": True,
                }
            )

        # Representative host on Floor 3 of each building
        host_id = f"PC-{bldg[-1]}-F3"
        devices.append(
            {
                "device_id": host_id,
                "device_type": "Host",
                "building": bldg,
                "floor": "F3",
                "tier": "host",
                "vendor": "cisco_ios",
                "ip": host_ip,
                "subnet_mask": "255.255.255.0",
                "default_gateway": svi_ip,
                "vlan": bvlan,
                "interfaces": [
                    {"name": "Fa0", "ip": host_ip, "subnet_mask": "255.255.255.0", "vlan": bvlan, "status": "up", "protocol": "up"}
                ],
                "show_output": (
                    f"{host_id}> ipconfig\n"
                    f"IPv4 Address................: {host_ip}\n"
                    f"Subnet Mask.................: 255.255.255.0\n"
                    f"Default Gateway.............: {svi_ip}\n"
                ),
            }
        )
        links.append(
            {
                "dev_a": f"ACC-{bldg[-1]}-F3",
                "intf_a": "Fa0/1",
                "dev_b": host_id,
                "intf_b": "Fa0",
                "is_trunk": False,
                "vlan": bvlan,
            }
        )

    # Central Data Center Server behind CORE-R1
    devices.append(
        {
            "device_id": "DC-SRV1",
            "device_type": "Host",
            "building": "Bldg-Core",
            "floor": "MDF",
            "tier": "host",
            "vendor": "cisco_ios",
            "ip": "10.99.0.10",
            "subnet_mask": "255.255.255.0",
            "default_gateway": "10.99.0.1",
            "vlan": v_dc,
            "interfaces": [
                {"name": "Fa0", "ip": "10.99.0.10", "subnet_mask": "255.255.255.0", "vlan": v_dc, "status": "up", "protocol": "up"}
            ],
            "show_output": "DC-SRV1> ipconfig\nIPv4 Address: 10.99.0.10\nSubnet Mask: 255.255.255.0\nDefault Gateway: 10.99.0.1\n",
        }
    )
    links.append({"dev_a": "CORE-R1", "intf_a": "Gi0/4", "dev_b": "DC-SRV1", "intf_b": "Fa0", "is_trunk": False, "vlan": v_dc})

    return {"campus_name": campus_name, "devices": devices, "links": links}


def _find_dev(bundle: Dict[str, Any], dev_id: str) -> Dict[str, Any]:
    for d in bundle["devices"]:
        if d["device_id"] == dev_id:
            return d
    raise KeyError(f"Unknown device {dev_id}")


def _inject_fault_scenario(
    case_id: str,
    fault_kind: str,
    bldg_code: str = "C",
    floor_num: int = 3,
    vlan_base: int = 10,
) -> Dict[str, Any]:
    """Inject one of 10 realistic multi-building/multi-floor campus faults into a 21-device campus."""
    bundle = build_base_3bldg_4floor_campus(f"Campus-{case_id}", vlan_base=vlan_base)
    bldg_name = f"Bldg-{bldg_code}"
    dist_id = f"DIST-{bldg_code}1"
    acc_id = f"ACC-{bldg_code}-F{floor_num}"
    host_id = f"PC-{bldg_code}-F3"
    bvlan = {"A": vlan_base, "B": vlan_base + 10, "C": vlan_base + 20}[bldg_code]
    core_intf = {"A": "Gi0/1", "B": "Gi0/2", "C": "Gi0/3"}[bldg_code]
    dist_uplink_intf = f"Gi0/{floor_num + 1}"
    svi_ip = {"A": "10.10.1.1", "B": "10.20.1.1", "C": "10.30.1.1"}[bldg_code]
    subnet_prefix = {"A": "10.10.1.0", "B": "10.20.1.0", "C": "10.30.1.0"}[bldg_code]

    acc = _find_dev(bundle, acc_id)
    dist = _find_dev(bundle, dist_id)
    core = _find_dev(bundle, "CORE-R1")

    if fault_kind == "trunk_vlan_pruned":
        # Prune bvlan on Distribution -> Floor Access trunk (must use `allowed vlan add` to preserve other VLANs!)
        for intf in dist["interfaces"]:
            if intf["name"] == dist_uplink_intf:
                intf["allowed_vlans"] = [v for v in intf["allowed_vlans"] if v != bvlan]
        dist["show_output"] += (
            f"\n{dist_id}# show interfaces {dist_uplink_intf} trunk\n"
            f"Port        Vlans allowed on trunk\n"
            f"{dist_uplink_intf}       10,99\n"
            f"%SW_VLAN-4-PRUNED: VLAN {bvlan} pruned from trunk {dist_uplink_intf} facing {acc_id}\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Data Link",
            "symptom": f"Workstations on {bldg_name} Floor {floor_num} (VLAN {bvlan}) lost connectivity to Data Center server DC-SRV1 (10.99.0.10), while other buildings remain online.",
            "topology_note": f"3-building x 4-floor campus (21 devices). {host_id} -> {acc_id} -> {dist_id} -> CORE-R1 -> DC-SRV1.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id],
            "expected_cli_tokens": [dist_uplink_intf.lower(), "allowed vlan add", str(bvlan)],
            **bundle,
        }

    if fault_kind == "native_vlan_mismatch":
        for intf in acc["interfaces"]:
            if intf["name"] == "Gi0/1":
                intf["native_vlan"] = 1
        acc["show_output"] += (
            f"\n%CDP-4-NATIVE_VLAN_MISMATCH: Native VLAN mismatch discovered on GigabitEthernet0/1 (1), "
            f"with {dist_id} {dist_uplink_intf} (99).\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Data Link",
            "symptom": f"CDP native VLAN mismatch alarms flooding {bldg_name} Floor {floor_num} uplink ({acc_id} <-> {dist_id}); intermittent drops to DC-SRV1.",
            "topology_note": f"3-building x 4-floor campus (21 devices). Native VLAN standard across all trunks is VLAN 99.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [acc_id],
            "expected_cli_tokens": ["gigabitethernet0/1", "native vlan 99"],
            **bundle,
        }

    if fault_kind == "stp_bpduguard_errdisable":
        for intf in acc["interfaces"]:
            if intf["name"] == "Gi0/1":
                intf["status"] = "err-disabled"
                intf["protocol"] = "down"
        acc["show_output"] += (
            f"\n%SPANTREE-2-BLOCK_BPDUGUARD: Received BPDU on port Gi0/1 with BPDU Guard enabled. Disabling port.\n"
            f"Gi0/1     Uplink-Dist        err-disabled trunk      a-full a-1000\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Data Link",
            "symptom": f"All users on {bldg_name} Floor {floor_num} ({acc_id}) completely dropped off the campus network after a patch panel swap.",
            "topology_note": f"3-building x 4-floor campus (21 devices). {acc_id} Gi0/1 connects to {dist_id} {dist_uplink_intf}.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [acc_id],
            "expected_cli_tokens": ["shutdown", "no shutdown", "bpduguard"],
            **bundle,
        }

    if fault_kind == "stp_suboptimal_access_root":
        acc["show_output"] += (
            f"\n{acc_id}# show spanning-tree vlan {bvlan}\n"
            f"  Root ID    Priority    4096\n"
            f"             This bridge is the root\n"
            f"  Bridge ID  Priority    4096\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Data Link",
            "symptom": f"High latency across {bldg_name} floors; traffic from Floor 1 and Floor 2 is hair-pinning through access switch {acc_id} instead of {dist_id}.",
            "topology_note": f"3-building x 4-floor campus (21 devices). Distribution switch {dist_id} must be STP Root Bridge for VLAN {bvlan}.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id, acc_id],
            "expected_cli_tokens": ["spanning-tree", f"vlan {bvlan}", "root primary"],
            **bundle,
        }

    if fault_kind == "etherchannel_lacp_suspended":
        dist["show_output"] += (
            f"\n{dist_id}# show etherchannel summary\n"
            f"1      Po1(SD)         LACP      Te0/1(s)    Te0/2(s)\n"
            f"%EC-5-CANNOT_BUNDLE2: Te0/1 is not compatible with Po1 (mode mismatch: PAgP desirable vs LACP active)\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Data Link",
            "symptom": f"Inter-building Port-Channel1 on {dist_id} ({bldg_name}) went down with suspended member ports.",
            "topology_note": f"3-building x 4-floor campus (21 devices). Core-to-Distribution uplinks standardize on LACP active.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id],
            "expected_cli_tokens": ["channel-group 1", "mode active"],
            **bundle,
        }

    if fault_kind == "ospf_mtu_exstart":
        dist["show_output"] += (
            f"\n{dist_id}# show ip ospf neighbor\n"
            f"Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
            f"10.255.0.1        1   EXSTART/DR      00:00:31    10.0.3.1        GigabitEthernet0/1\n"
            f"%OSPF-4-MTU_MISMATCH: Interface GigabitEthernet0/1 MTU 1400 mismatches neighbor CORE-R1 MTU 1500\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Network",
            "symptom": f"{bldg_name} ({dist_id}) cannot learn campus OSPF routes from CORE-R1; adjacency is stuck in EXSTART.",
            "topology_note": f"3-building x 4-floor campus (21 devices). Inter-building fiber uplink {dist_id} Gi0/1 <-> CORE-R1 {core_intf}.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id],
            "expected_cli_tokens": ["gigabitethernet0/1", "mtu"],
            **bundle,
        }

    if fault_kind == "ospf_passive_core_uplink":
        core["show_output"] += (
            f"\nCORE-R1# show ip ospf interface {core_intf}\n"
            f"{core_intf} is up, line protocol is up\n"
            f"  No Hellos (Passive interface)\n"
            f"  Process ID 1, Router ID 10.255.0.1, Network Type BROADCAST\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Network",
            "symptom": f"Entire {bldg_name} lost L3 OSPF reachability to Data Center and other buildings after a core template push.",
            "topology_note": f"3-building x 4-floor campus (21 devices). CORE-R1 {core_intf} peers with {dist_id} via OSPF Process 1.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": ["CORE-R1"],
            "expected_cli_tokens": ["router ospf 1", "no passive-interface"],
            **bundle,
        }

    if fault_kind == "hsrp_split_brain":
        dist["show_output"] += (
            f"\n{dist_id}# show standby Vlan{bvlan}\n"
            f"Vlan{bvlan} - Group {bvlan}\n"
            f"  State is Active\n"
            f"  Virtual IP address is {svi_ip}\n"
            f"  Active router is local\n"
            f"  Standby router is unknown\n"
            f"%HSRP-4-DUPADDR: Duplicate address {svi_ip} on Vlan{bvlan}, sourced by 0000.0c07.ac1e\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Network",
            "symptom": f"Default gateway flapping and duplicate VIP alarms on {bldg_name} VLAN {bvlan} ({svi_ip}).",
            "topology_note": f"3-building x 4-floor campus (21 devices). {dist_id} hosts HSRP group {bvlan} SVI for {bldg_name}.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id],
            "expected_cli_tokens": [f"vlan{bvlan}", "standby", "preempt"],
            **bundle,
        }

    if fault_kind == "acl_cross_building_shadow":
        core["acls"] = [
            {"seq": 10, "action": "deny", "proto": "tcp", "src": "any", "dst": "10.99.0.10", "dst_port": 443},
            {"seq": 20, "action": "permit", "proto": "tcp", "src": subnet_prefix, "dst": "10.99.0.10", "dst_port": 443},
            {"seq": 30, "action": "permit", "proto": "ip", "src": "any", "dst": "any"},
        ]
        core["show_output"] += (
            f"\nCORE-R1# show access-lists CAMPUS-DC-IN\n"
            f"Extended IP access list CAMPUS-DC-IN\n"
            f"    10 deny tcp any host 10.99.0.10 eq 443 (412 matches)\n"
            f"    20 permit tcp {subnet_prefix} 0.0.0.255 host 10.99.0.10 eq 443 (0 matches)\n"
            f"    30 permit ip any any (1920 matches)\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Transport",
            "symptom": f"{bldg_name} users can ping DC-SRV1 (10.99.0.10) via ICMP, but HTTPS (TCP 443) connections time out.",
            "topology_note": f"3-building x 4-floor campus (21 devices). ACL CAMPUS-DC-IN is applied on CORE-R1 Gi0/4 facing DC-SRV1.",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "dst_port": 443,
            "expected_devices": ["CORE-R1"],
            "expected_cli_tokens": ["access-list extended campus-dc-in", "permit tcp", "443"],
            **bundle,
        }

    if fault_kind == "dhcp_helper_missing_building":
        dist["show_output"] += (
            f"\n{dist_id}# show running-config interface Vlan{bvlan}\n"
            f"interface Vlan{bvlan}\n"
            f" ip address {svi_ip} 255.255.255.0\n"
            f" no ip helper-address\n"
            f"%DHCP-4-NO_RELAY: DHCPDISCOVER packets on Vlan{bvlan} dropped; central DHCP server is 10.99.0.10\n"
        )
        return {
            "case_id": case_id,
            "mode": "campus",
            "fault_kind": fault_kind,
            "osi_layer": "Application",
            "symptom": f"New laptops connecting to {bldg_name} Floors 1–4 get 169.254.x.x APIPA addresses instead of {subnet_prefix}/24 leases from central DHCP server 10.99.0.10.",
            "topology_note": f"3-building x 4-floor campus (21 devices). Central DHCP server resides at DC-SRV1 (10.99.0.10).",
            "src_host": host_id,
            "dst_host": "DC-SRV1",
            "expected_devices": [dist_id],
            "expected_cli_tokens": [f"vlan{bvlan}", "ip helper-address 10.99.0.10"],
            **bundle,
        }

    # Compound multi-device cascade (Access admin-down + Distribution trunk VLAN pruned)
    for intf in acc["interfaces"]:
        if intf["name"] == "Gi0/1":
            intf["status"] = "administratively down"
            intf["protocol"] = "down"
    acc["show_output"] += (
        f"\n{acc_id}# show ip interface brief\n"
        f"GigabitEthernet0/1     unassigned      YES unset  administratively down down\n"
    )
    for intf in dist["interfaces"]:
        if intf["name"] == dist_uplink_intf:
            intf["allowed_vlans"] = [v for v in intf["allowed_vlans"] if v != bvlan]
    dist["show_output"] += (
        f"\n{dist_id}# show interfaces {dist_uplink_intf} trunk\n"
        f"%SW_VLAN-4-PRUNED: VLAN {bvlan} pruned from trunk {dist_uplink_intf} facing {acc_id}\n"
    )
    return {
        "case_id": case_id,
        "mode": "campus",
        "fault_kind": "compound_multi_device_cascade",
        "osi_layer": "Data Link",
        "symptom": f"Compound outage on {bldg_name} Floor {floor_num}: {acc_id} uplink Gi0/1 is administratively down AND {dist_id} pruned VLAN {bvlan} from trunk {dist_uplink_intf}.",
        "topology_note": f"3-building x 4-floor campus (21 devices). Coordinated 2-device fix required across {dist_id} and {acc_id} without dropping healthy VLANs.",
        "src_host": host_id,
        "dst_host": "DC-SRV1",
        "expected_devices": [dist_id, acc_id],
        "expected_cli_tokens": ["allowed vlan add", str(bvlan), "no shutdown"],
        **bundle,
    }


def build_campus_bench_20() -> List[Dict[str, Any]]:
    """Build 20 diverse held-out multi-building, multi-floor campus scenarios (21 devices each)."""
    plan = [
        ("CAMPUS-001", "trunk_vlan_pruned", "C", 3, 10),
        ("CAMPUS-002", "native_vlan_mismatch", "C", 4, 10),
        ("CAMPUS-003", "stp_bpduguard_errdisable", "B", 3, 10),
        ("CAMPUS-004", "stp_suboptimal_access_root", "C", 2, 10),
        ("CAMPUS-005", "etherchannel_lacp_suspended", "C", 3, 10),
        ("CAMPUS-006", "ospf_mtu_exstart", "C", 3, 10),
        ("CAMPUS-007", "ospf_passive_core_uplink", "B", 3, 10),
        ("CAMPUS-008", "hsrp_split_brain", "C", 3, 10),
        ("CAMPUS-009", "acl_cross_building_shadow", "C", 3, 10),
        ("CAMPUS-010", "dhcp_helper_missing_building", "C", 3, 10),
        ("CAMPUS-011", "compound_multi_device_cascade", "C", 3, 10),
        ("CAMPUS-012", "trunk_vlan_pruned", "B", 4, 15),
        ("CAMPUS-013", "native_vlan_mismatch", "B", 2, 15),
        ("CAMPUS-014", "stp_bpduguard_errdisable", "C", 4, 15),
        ("CAMPUS-015", "etherchannel_lacp_suspended", "B", 3, 15),
        ("CAMPUS-016", "ospf_mtu_exstart", "B", 3, 15),
        ("CAMPUS-017", "ospf_passive_core_uplink", "C", 3, 15),
        ("CAMPUS-018", "acl_cross_building_shadow", "B", 3, 15),
        ("CAMPUS-019", "dhcp_helper_missing_building", "B", 3, 15),
        ("CAMPUS-020", "compound_multi_device_cascade", "B", 3, 15),
    ]
    return [_inject_fault_scenario(*spec) for spec in plan]


def build_rag_multivendor_bench_20() -> List[Dict[str, Any]]:
    """Build 20 unseen modern IOS-XE + Juniper Junos + Arista EOS + FRR cases to ablate Offline RAG."""
    cases: List[Dict[str, Any]] = [
        # --- Cisco IOS-XE (5 cases) ---
        {
            "case_id": "RAG-001",
            "vendor": "cisco_iosxe",
            "osi_layer": "Network",
            "symptom": "IOS-XE 17.9 router cannot reach branch subnet 172.24.8.0/24 inside tenant VRF CORP-EAST via next-hop 10.55.1.2.",
            "topology_note": "Cisco Catalyst 8300 IOS-XE 17.9 multi-VRF campus edge.",
            "show_outputs": "C8300-EDGE# show ip route vrf CORP-EAST\nRouting Table: CORP-EAST\n% Network 172.24.8.0/24 not in table\nC8300-EDGE# show vrf CORP-EAST\n  CORP-EAST  65001:10  ipv4  Gi0/0/1",
            "expected_cli_tokens": ["ip route vrf corp-east", "172.24.8.0", "10.55.1.2"],
        },
        {
            "case_id": "RAG-002",
            "vendor": "cisco_iosxe",
            "osi_layer": "Data Link",
            "symptom": "After enabling DHCP Snooping on VLAN 30 on Catalyst 9200, all Building-B floor clients fail to obtain IP leases from uplink Gi1/0/48.",
            "topology_note": "Cisco Catalyst 9200 IOS-XE access switch with DHCP Snooping enabled.",
            "show_outputs": "C9200-F2# show ip dhcp snooping\nSwitch DHCP snooping is enabled\nDHCP snooping is configured on following VLANs: 30\nInterface   Trusted   Rate limit (pps)\nGi1/0/48    no        unlimited\n%DHCP_SNOOPING-5-DHCP_SNOOPING_UNTRUSTED_PORT: DHCPOFFER dropped on Gi1/0/48",
            "expected_cli_tokens": ["gi1/0/48", "ip dhcp snooping trust"],
        },
        {
            "case_id": "RAG-003",
            "vendor": "cisco_iosxe",
            "osi_layer": "Data Link",
            "symptom": "Catalyst 9300 VXLAN EVPN leaf NVE1 is administratively down and missing VNI 50030 ingress-replication binding.",
            "topology_note": "Cisco IOS-XE Catalyst 9300 VXLAN EVPN fabric leaf.",
            "show_outputs": "LEAF-1# show nve interface nve1\nInterface: nve1, State: Admin Down, encapsulation: VXLAN\n source-interface: Loopback1\nLEAF-1# show nve vni\nNo VNI 50030 configured on nve1",
            "expected_cli_tokens": ["interface nve1", "no shutdown", "member vni 50030"],
        },
        {
            "case_id": "RAG-004",
            "vendor": "cisco_iosxe",
            "osi_layer": "Application",
            "symptom": "AIOps automation controller receives connection refused on TCP 830 (NETCONF) and HTTPS 443 (RESTCONF) against Catalyst 9500.",
            "topology_note": "Cisco IOS-XE 17.x campus core programmability.",
            "show_outputs": "C9500-CORE# show platform software yang-management process\nconfd            : Not Running\nnesd             : Not Running\nnginx            : Not Running",
            "expected_cli_tokens": ["netconf-yang", "restconf", "ip http secure-server"],
        },
        {
            "case_id": "RAG-005",
            "vendor": "cisco_iosxe",
            "osi_layer": "Data Link",
            "symptom": "Access port Gi1/0/12 on Catalyst 9200 stays permanently err-disabled after BPDU Guard tripped and requires automatic 300s recovery.",
            "topology_note": "Cisco IOS-XE floor access switch.",
            "show_outputs": "C9200-F3# show errdisable recovery\nErrDisable Reason   Timer Status\nbpduguard           Disabled\nTimer interval: 300 seconds\nGi1/0/12  err-disabled  bpduguard",
            "expected_cli_tokens": ["errdisable recovery cause bpduguard", "errdisable recovery interval"],
        },
        # --- Juniper Junos OS (5 cases) ---
        {
            "case_id": "RAG-006",
            "vendor": "juniper_junos",
            "osi_layer": "Data Link",
            "symptom": "Juniper EX4300 uplink ge-0/0/47 trunk is missing VLAN30 membership and has wrong native-vlan-id (1 instead of 99).",
            "topology_note": "Juniper EX4300 running Junos ELS.",
            "show_outputs": "root@EX4300-B2> show ethernet-switching interface ge-0/0/47\nInterface    State  VLAN members        Tag   Native VLAN\nge-0/0/47.0  up     VLAN10, VLAN20      tag   1",
            "expected_cli_tokens": ["set interfaces ge-0/0/47", "vlan members", "native-vlan-id 99", "commit"],
        },
        {
            "case_id": "RAG-007",
            "vendor": "juniper_junos",
            "osi_layer": "Network",
            "symptom": "Juniper QFX5120 OSPF adjacency on xe-0/0/1.0 is down because the interface was placed in area 0.0.0.1 and marked passive instead of active area 0.0.0.0.",
            "topology_note": "Juniper QFX5120 campus distribution switch.",
            "show_outputs": "root@QFX-DIST> show ospf interface xe-0/0/1.0\nInterface    State   Area         DR ID           BDR ID\nxe-0/0/1.0   Down    0.0.0.1      0.0.0.0         0.0.0.0   (Passive)",
            "expected_cli_tokens": ["protocols ospf area 0.0.0.0", "xe-0/0/1", "commit"],
        },
        {
            "case_id": "RAG-008",
            "vendor": "juniper_junos",
            "osi_layer": "Data Link",
            "symptom": "Juniper EX4600 aggregated uplink ae0 is down because LACP active mode is not enabled on ae0 and ge-0/0/1 is not bound to 802.3ad ae0.",
            "topology_note": "Juniper EX4600 inter-building LAG.",
            "show_outputs": "root@EX4600> show lacp interfaces ae0\nAggregated interface: ae0 (Down - LACP not configured on ae0; ge-0/0/1 unbound)",
            "expected_cli_tokens": ["802.3ad ae0", "aggregated-ether-options lacp active", "commit"],
        },
        {
            "case_id": "RAG-009",
            "vendor": "juniper_junos",
            "osi_layer": "Transport",
            "symptom": "Juniper MX204 firewall filter EDGE-IN drops HTTPS (TCP 443) because term DENY-ALL appears before term ALLOW-HTTPS.",
            "topology_note": "Juniper MX204 stateless firewall filter ordering.",
            "show_outputs": "root@MX204> show configuration firewall family inet filter EDGE-IN\nterm DENY-ALL { then discard; }\nterm ALLOW-HTTPS { from { protocol tcp; destination-port 443; } then accept; }",
            "expected_cli_tokens": ["insert firewall family inet filter edge-in", "allow-https before term deny-all", "commit"],
        },
        {
            "case_id": "RAG-010",
            "vendor": "juniper_junos",
            "osi_layer": "Network",
            "symptom": "Juniper EX4300 distribution gateway irb.20 is missing VRRP group 20 virtual-address 10.20.1.1 and preempt.",
            "topology_note": "Juniper EX4300 first-hop redundancy on irb.20.",
            "show_outputs": "root@EX4300-DIST> show vrrp summary\n% No VRRP groups active on irb.20 (local address 10.20.1.2/24)",
            "expected_cli_tokens": ["irb unit 20", "vrrp-group 20", "virtual-address 10.20.1.1", "commit"],
        },
        # --- Arista EOS (5 cases) ---
        {
            "case_id": "RAG-011",
            "vendor": "arista_eos",
            "osi_layer": "Data Link",
            "symptom": "Arista 7050X3 MLAG pair is inactive because domain-id mismatches (CAMPUS-MLAG vs WRONG-ID) and mlag configuration is shut down.",
            "topology_note": "Arista EOS campus distribution MLAG pair.",
            "show_outputs": "ARISTA-D2# show mlag\nstate:               disabled\nnegotiation status:  Connecting\ndomain-id:           WRONG-ID (Peer advertises CAMPUS-MLAG)\nlocal-interface:     Vlan4094\npeer-link:           Port-Channel100",
            "expected_cli_tokens": ["mlag configuration", "domain-id campus-mlag", "no shutdown"],
        },
        {
            "case_id": "RAG-012",
            "vendor": "arista_eos",
            "osi_layer": "Network",
            "symptom": "Arista EOS leaf SVI Vlan30 hosts cannot reach their VARP active-active gateway 10.30.1.1/24 because virtual MAC and virtual IP are missing.",
            "topology_note": "Arista EOS VARP distributed gateway.",
            "show_outputs": "ARISTA-LEAF1# show ip virtual-router\nVirtual router MAC address: 00:00:00:00:00:00 (unconfigured)\nInterface Vlan30: no virtual IP configured",
            "expected_cli_tokens": ["ip virtual-router mac-address", "interface vlan30", "ip address virtual 10.30.1.1/24"],
        },
        {
            "case_id": "RAG-013",
            "vendor": "arista_eos",
            "osi_layer": "Network",
            "symptom": "Arista EOS core switch fails to form OSPF adjacency on Ethernet1 because passive-interface default is configured under router ospf 1.",
            "topology_note": "Arista EOS campus core OSPF.",
            "show_outputs": "ARISTA-CORE# show ip ospf interface Ethernet1\nEthernet1 is up, line protocol is up\n  No Hellos (Passive interface - passive-interface default active)",
            "expected_cli_tokens": ["router ospf 1", "no passive-interface ethernet1"],
        },
        {
            "case_id": "RAG-014",
            "vendor": "arista_eos",
            "osi_layer": "Data Link",
            "symptom": "Arista EOS trunk Ethernet12 pruned VLAN 40; must add VLAN 40 without removing existing VLANs 10,20,30.",
            "topology_note": "Arista EOS floor uplink.",
            "show_outputs": "ARISTA-D1# show interfaces trunk\nPort   Vlans allowed\nEt12   10,20,30 (VLAN 40 missing)",
            "expected_cli_tokens": ["interface ethernet12", "switchport trunk allowed vlan add 40"],
        },
        {
            "case_id": "RAG-015",
            "vendor": "arista_eos",
            "osi_layer": "Network",
            "symptom": "Arista EOS spine BGP neighbor 10.255.10.2 is stuck in Active due to wrong remote-as (65099 instead of 65002) and ECMP is capped at 1 path.",
            "topology_note": "Arista EOS spine-leaf BGP.",
            "show_outputs": "ARISTA-SPINE# show ip bgp summary\nNeighbor       AS     State\n10.255.10.2    65099  Active (Notification: Bad Peer AS; peer expects 65002)",
            "expected_cli_tokens": ["router bgp", "neighbor 10.255.10.2 remote-as 65002", "maximum-paths"],
        },
        # --- FRRouting / Linux vtysh (5 cases) ---
        {
            "case_id": "RAG-016",
            "vendor": "frr",
            "osi_layer": "Network",
            "symptom": "FRRouting eBGP peer 10.100.0.2 is Established but exchanges 0 prefixes because RFC 8212 ebgp-requires-policy is active with no route-maps.",
            "topology_note": "FRRouting 9.x (vtysh) Containerlab campus border router AS 65001.",
            "show_outputs": "FRR-BORDER# show bgp ipv4 unicast summary\nNeighbor    AS    State/PfxRcd\n10.100.0.2  65002 0 (Policy required by RFC 8212: bgp ebgp-requires-policy)",
            "expected_cli_tokens": ["router bgp 65001", "ebgp-requires-policy"],
        },
        {
            "case_id": "RAG-017",
            "vendor": "frr",
            "osi_layer": "Network",
            "symptom": "FRRouting OSPF neighbor on eth1 is stuck in ExStart due to MTU mismatch (1450 vs 1500).",
            "topology_note": "FRRouting vtysh inter-building router.",
            "show_outputs": "FRR-B2# show ip ospf neighbor\nNeighbor ID  Pri State        Address     Interface\n10.255.0.1     1 ExStart/DR   10.0.2.1    eth1:10.0.2.2 (MTU mismatch)",
            "expected_cli_tokens": ["interface eth1", "ip ospf mtu-ignore"],
        },
        {
            "case_id": "RAG-018",
            "vendor": "frr",
            "osi_layer": "Network",
            "symptom": "FRRouting router fails to advertise OSPF hellos on eth2 because passive-interface eth2 is configured.",
            "topology_note": "FRRouting vtysh campus distribution.",
            "show_outputs": "FRR-D1# show ip ospf interface eth2\neth2 is up\n  No Hellos (Passive interface)",
            "expected_cli_tokens": ["router ospf", "no passive-interface eth2"],
        },
        {
            "case_id": "RAG-019",
            "vendor": "frr",
            "osi_layer": "Network",
            "symptom": "FRRouting interface eth3 is missing OSPF area 0.0.0.0 assignment.",
            "topology_note": "FRRouting vtysh backbone link.",
            "show_outputs": "FRR-CORE# show ip ospf interface eth3\n% OSPF not enabled on eth3 (peer expects area 0.0.0.0)",
            "expected_cli_tokens": ["interface eth3", "ip ospf area 0.0.0.0"],
        },
        {
            "case_id": "RAG-020",
            "vendor": "frr",
            "osi_layer": "Network",
            "symptom": "FRRouting VRF LAB-VRF lacks static route to 192.168.88.0/24 via next-hop 10.88.0.2.",
            "topology_note": "FRRouting vtysh VRF routing.",
            "show_outputs": "FRR-EDGE# show ip route vrf LAB-VRF\n% Network 192.168.88.0/24 not in table",
            "expected_cli_tokens": ["vrf lab-vrf", "ip route 192.168.88.0/24 10.88.0.2"],
        },
    ]
    return cases


def main() -> None:
    out_dir = Path(__file__).resolve().parent

    campus_20 = build_campus_bench_20()
    campus_path = out_dir / "campus_bench_20.jsonl"
    campus_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in campus_20) + "\n", encoding="utf-8")

    rag_20 = build_rag_multivendor_bench_20()
    rag_path = out_dir / "rag_multivendor_bench_20.jsonl"
    rag_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rag_20) + "\n", encoding="utf-8")

    # Quick compression telemetry summary across campus_bench_20
    reductions = []
    recalls = []
    for c in campus_20:
        camp = build_campus_from_bundle(c)
        cone = extract_fault_cone(camp, src_host=c.get("src_host"), dst_host=c.get("dst_host"), dst_port=int(c.get("dst_port", 80)))
        reductions.append(cone["compression"]["token_reduction_pct"])
        cone_set = set(cone["cone_devices"])
        exp_set = set(c["expected_devices"])
        recalls.append(1.0 if exp_set.issubset(cone_set) else len(exp_set & cone_set) / max(1, len(exp_set)))

    print(f"Wrote {len(campus_20)} campus bench cases -> {campus_path}")
    print(f"  Mean Fault-Cone token reduction: {sum(reductions)/len(reductions):.2f}%")
    print(f"  Mean Fault-Cone expected-device recall: {100.0*sum(recalls)/len(recalls):.2f}%")
    print(f"Wrote {len(rag_20)} multi-vendor RAG bench cases -> {rag_path}")


if __name__ == "__main__":
    main()
