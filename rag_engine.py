"""NetSage AI — Zero-VRAM Offline Hybrid Networking RAG Engine.

Uses Python's built-in SQLite FTS5 (BM25) combined with domain/vendor token
reranking to retrieve authoritative multi-vendor CLI syntax (Cisco IOS-XE,
Juniper Junos, Arista EOS, FRRouting) and resolved campus ticket history in
< 5 ms on CPU with 0 MB extra GPU VRAM and zero internet connectivity.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_RAG_DB_PATH = Path(__file__).resolve().parent / "netsage_rag_kb.db"

# Curated authoritative multi-vendor CLI & modern IOS-XE / Junos / EOS / FRR reference pack
SEED_KNOWLEDGE_DOCS: List[Dict[str, str]] = [
    # --- Cisco IOS / IOS-XE (Modern Enterprise & Campus) ---
    {
        "doc_id": "CISCO-IOSXE-TRUNK-01",
        "vendor": "cisco_iosxe",
        "protocol": "VLAN/Trunk",
        "topic": "Cisco IOS-XE 802.1Q Trunk Allowed VLAN Add and Native VLAN Alignment",
        "keywords": "cisco ios iosxe trunk allowed vlan pruned native mismatch switchport add",
        "content": (
            "Cisco IOS/IOS-XE safe trunk remediation: ALWAYS use `switchport trunk allowed vlan add <id>` "
            "(never bare `switchport trunk allowed vlan <id>` which overwrites existing VLANs and causes "
            "collateral campus outages). Align native VLAN symmetrically on both peers with "
            "`switchport trunk native vlan <id>`. Verify via `show interfaces trunk`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-STP-02",
        "vendor": "cisco_iosxe",
        "protocol": "STP/RSTP",
        "topic": "Cisco IOS-XE Rapid-PVST Root Bridge & BPDU Guard Errdisable Recovery",
        "keywords": "cisco spanning-tree stp root primary secondary bpduguard errdisable recovery portfast",
        "content": (
            "Cisco IOS/IOS-XE Campus STP hardening: Pin Core/Distribution root bridge via "
            "`spanning-tree vlan <list> root primary` (priority 24576) and backup via `root secondary` (28672). "
            "On access switch err-disabled by BPDU Guard, remove offending rogue switch/loop and restore port via "
            "`interface <intf>`, `shutdown`, `no shutdown`, or enable auto-recovery with "
            "`errdisable recovery cause bpduguard` and `errdisable recovery interval 300`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-EC-03",
        "vendor": "cisco_iosxe",
        "protocol": "EtherChannel/LACP",
        "topic": "Cisco IOS-XE LACP EtherChannel Mode Alignment & Suspended Member Recovery",
        "keywords": "cisco etherchannel port-channel lacp channel-group mode active passive suspended",
        "content": (
            "Cisco IOS/IOS-XE EtherChannel LACP recovery: Ensure both switches use LACP (`channel-group <id> mode active` "
            "on both sides, or active/passive—never mismatched PAgP `desirable` vs LACP `active` or static `on`). "
            "Match speed, duplex, native VLAN, and allowed VLAN list on member ports and `interface Port-channel<id>`. "
            "Verify with `show etherchannel summary` (flags `SU` and `P`)."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-HSRP-04",
        "vendor": "cisco_iosxe",
        "protocol": "HSRP/FHRP",
        "topic": "Cisco IOS-XE HSRP Version 2 Split-Brain & Preempt Configuration",
        "keywords": "cisco hsrp standby version 2 priority preempt duplicate active svi gateway",
        "content": (
            "Cisco IOS/IOS-XE Distribution SVI HSRP v2: Configure `standby version 2`, matching virtual IP "
            "`standby <grp> ip <vip>`, higher priority on primary (`standby <grp> priority 110`), and "
            "`standby <grp> preempt`. Resolve split-brain active-active by verifying trunk transit of the SVI VLAN "
            "between Distribution peers so HSRP hello multicast `224.0.0.102` is not blocked. Verify with `show standby brief`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-OSPF-05",
        "vendor": "cisco_iosxe",
        "protocol": "OSPF",
        "topic": "Cisco IOS-XE Multi-Area OSPF MTU, Area ID, Timers & Passive-Interface Fix",
        "keywords": "cisco ospf exstart mtu-ignore area mismatch hello-interval dead-interval passive-interface",
        "content": (
            "Cisco IOS/IOS-XE OSPF adjacency troubleshooting: EXSTART/EXCHANGE stuck state indicates MTU mismatch — "
            "match interface `ip mtu 1500` or apply `ip ospf mtu-ignore` under interface config. "
            "For area mismatches, align `ip ospf <pid> area <id>` (or `network <net> <wc> area <id>`). "
            "For silenced uplinks under `passive-interface default`, restore peering with `no passive-interface <intf>`. "
            "Verify with `show ip ospf neighbor` and `show ip ospf interface brief`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-VRF-06",
        "vendor": "cisco_iosxe",
        "protocol": "VRF/IOS-XE",
        "topic": "Cisco IOS-XE Modern VRF Definition, Forwarding & VRF-Aware Static Routing",
        "keywords": "cisco ios-xe iosxe vrf definition address-family ipv4 forwarding ip route vrf",
        "content": (
            "Cisco IOS-XE 17.x uses `vrf definition <NAME>` with `address-family ipv4` (replacing legacy `ip vrf`). "
            "Bind interfaces with `vrf forwarding <NAME>` BEFORE assigning `ip address` (attaching VRF removes prior IP). "
            "Install VRF static routes via `ip route vrf <NAME> <prefix> <mask> <next-hop>`. "
            "Verify with `show ip route vrf <NAME>` and `ping vrf <NAME> <dst>`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-DHCPSNOOP-07",
        "vendor": "cisco_iosxe",
        "protocol": "DHCP Snooping/DAI",
        "topic": "Cisco IOS-XE DHCP Snooping Trust & Dynamic ARP Inspection Uplink Trust",
        "keywords": "cisco iosxe dhcp snooping trust arp inspection dai uplink dropped dhcpoffer",
        "content": (
            "Cisco IOS-XE Layer-2 Security: When `ip dhcp snooping` and `ip dhcp snooping vlan <list>` are enabled, "
            "all ports default to untrusted, dropping legitimate DHCP replies from Distribution/Core uplinks. "
            "Fix by configuring `ip dhcp snooping trust` (and `ip arp inspection trust` if DAI is active) on the "
            "uplink trunk interface facing the DHCP server/relay. Verify via `show ip dhcp snooping`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-VXLAN-08",
        "vendor": "cisco_iosxe",
        "protocol": "VXLAN/EVPN",
        "topic": "Cisco IOS-XE Catalyst 9k VXLAN NVE Source-Interface & VNI Member Binding",
        "keywords": "cisco iosxe vxlan evpn nve1 source-interface loopback member vni ingress-replication",
        "content": (
            "Cisco IOS-XE Catalyst 9000 VXLAN EVPN: Ensure `interface nve1` has `no shutdown`, "
            "`source-interface Loopback1`, `host-reachability protocol bgp`, and `member vni <vni> ingress-replication` "
            "(or `mcast-group`). Map VLAN to VNI under `vlan configuration <vid>` with `member vni <vni>`. "
            "Verify with `show nve peers` and `show nve vni`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-NETCONF-09",
        "vendor": "cisco_iosxe",
        "protocol": "Telemetry/NETCONF",
        "topic": "Cisco IOS-XE NETCONF-YANG & RESTCONF Automation Enablement",
        "keywords": "cisco iosxe netconf-yang restconf ip http secure-server telemetry port 830",
        "content": (
            "Cisco IOS-XE model-driven telemetry & programmability: Enable NETCONF on TCP 830 via `netconf-yang`. "
            "Enable RESTCONF on HTTPS 443 via `restconf` plus `ip http secure-server` and AAA local/TACACS auth "
            "(`aaa new-model`, `aaa authentication login default local`). Verify with `show platform software yang-management process`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-ACL-10",
        "vendor": "cisco_iosxe",
        "protocol": "ACL/Security",
        "topic": "Cisco IOS-XE Named Extended ACL Sequence Insertion (No Shadowing)",
        "keywords": "cisco iosxe acl extended sequence permit deny shadow ip access-list",
        "content": (
            "Cisco IOS-XE Named Extended ACLs evaluate top-down first-match. To fix a shadowed permit rule behind "
            "a broader deny (e.g. seq 10 deny tcp any any eq 443), enter `ip access-list extended <NAME>`, "
            "insert the specific permit at a lower sequence number (`5 permit tcp <src> <wc> <dst> <wc> eq 443`) "
            "or remove the conflicting line (`no 10`). Verify via `show access-lists`."
        ),
    },
    {
        "doc_id": "CISCO-IOSXE-DHCP-11",
        "vendor": "cisco_iosxe",
        "protocol": "DHCP/Relay",
        "topic": "Cisco IOS-XE Cross-Building DHCP Relay (`ip helper-address`) on Distribution SVI",
        "keywords": "cisco dhcp helper-address relay svi vlan broadcast pool exhausted",
        "content": (
            "Cisco IOS/IOS-XE cross-subnet DHCP: Routers/SVIs do not forward L2 DHCPDISCOVER broadcasts across VLANs. "
            "Configure `ip helper-address <dhcp-server-ip>` under the client floor's gateway `interface Vlan<id>`. "
            "If DHCP pool is exhausted, expand the subnet or adjust `ip dhcp excluded-address` / lease time. "
            "Verify with `show ip interface Vlan<id>` and `show ip dhcp binding`."
        ),
    },
    # --- Juniper Junos OS ---
    {
        "doc_id": "JUNIPER-JUNOS-TRUNK-01",
        "vendor": "juniper_junos",
        "protocol": "VLAN/Trunk",
        "topic": "Juniper Junos ELS 802.1Q Trunk VLAN Membership & Native VLAN",
        "keywords": "juniper junos trunk vlan ethernet-switching interface-mode members native-vlan-id commit",
        "content": (
            "Juniper Junos OS (ELS / EX-series): Configure trunk ports using "
            "`set interfaces <intf> unit 0 family ethernet-switching interface-mode trunk`, "
            "`set interfaces <intf> unit 0 family ethernet-switching vlan members [ VLAN10 VLAN20 ]` (or add a VLAN "
            "with `set ... vlan members VLAN30`), and align native VLAN via `set interfaces <intf> native-vlan-id <id>`. "
            "Apply changes with `commit check` then `commit`. Verify via `show ethernet-switching interface`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-OSPF-02",
        "vendor": "juniper_junos",
        "protocol": "OSPF",
        "topic": "Juniper Junos OSPF Area Assignment, Passive Interface & MTU Alignment",
        "keywords": "juniper junos ospf area passive mtu interface protocols commit",
        "content": (
            "Juniper Junos OSPF troubleshooting: Move an interface into the correct area with "
            "`delete protocols ospf area <wrong> interface <intf>` and "
            "`set protocols ospf area 0.0.0.0 interface <intf>`. "
            "Remove accidental passive mode via `delete protocols ospf area <area> interface <intf> passive`. "
            "Match L3 MTU via `set interfaces <intf> unit 0 family inet mtu 1500`. Always finish with `commit`. "
            "Verify with `show ospf neighbor` and `show ospf interface`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-LACP-03",
        "vendor": "juniper_junos",
        "protocol": "EtherChannel/LACP",
        "topic": "Juniper Junos Aggregated Ethernet (ae0) LACP Active Configuration",
        "keywords": "juniper junos lacp ae0 aggregated-ether-options ether-options 802.3ad chassis device-count",
        "content": (
            "Juniper Junos Aggregated Ethernet (LAG/LACP): Ensure device count exists (`set chassis aggregated-devices ethernet device-count 4`), "
            "bind member ports with `set interfaces ge-0/0/1 ether-options 802.3ad ae0`, and enable active LACP on the bundle via "
            "`set interfaces ae0 aggregated-ether-options lacp active` and `set interfaces ae0 aggregated-ether-options lacp periodic fast`. "
            "Finish with `commit`. Verify via `show lacp interfaces`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-BGP-04",
        "vendor": "juniper_junos",
        "protocol": "BGP",
        "topic": "Juniper Junos eBGP/iBGP Neighbor Peer-AS & Import/Export Policy Fix",
        "keywords": "juniper junos bgp protocols group neighbor peer-as local-as idle active",
        "content": (
            "Juniper Junos BGP peering fix: Verify AS numbers with "
            "`set protocols bgp group <GRP> neighbor <ip> peer-as <asn>` and `set routing-options autonomous-system <local_asn>`. "
            "For loopback iBGP peering, set `set protocols bgp group <GRP> local-address <lo0_ip>`. "
            "Finish with `commit`. Verify via `show bgp summary`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-FIREWALL-05",
        "vendor": "juniper_junos",
        "protocol": "ACL/Firewall Filter",
        "topic": "Juniper Junos Stateless Firewall Filter Term Ordering (`insert before`)",
        "keywords": "juniper junos firewall family inet filter term insert before then accept discard",
        "content": (
            "Juniper Junos Firewall Filters evaluate terms sequentially. When a broad `discard` term shadows a later `accept` term, "
            "reorder without deleting using `insert firewall family inet filter <FILTER> term <ALLOW_TERM> before term <DENY_TERM>` "
            "or create a permitted term (`set firewall family inet filter <FILTER> term ALLOW-HTTPS from destination-port 443`, "
            "`set ... then accept`) and insert it before the discard term. Apply with `commit`. Verify via `show firewall`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-STATIC-06",
        "vendor": "juniper_junos",
        "protocol": "Static Routing",
        "topic": "Juniper Junos Static Route & Next-Hop Configuration",
        "keywords": "juniper junos routing-options static route next-hop default gateway",
        "content": (
            "Juniper Junos static routing: Add or correct a route with "
            "`set routing-options static route <prefix>/<len> next-hop <gateway_ip>` "
            "(and remove invalid next-hop via `delete routing-options static route <prefix>/<len> next-hop <bad_ip>`). "
            "Finish with `commit`. Verify via `show route`."
        ),
    },
    {
        "doc_id": "JUNIPER-JUNOS-VRRP-07",
        "vendor": "juniper_junos",
        "protocol": "VRRP/FHRP",
        "topic": "Juniper Junos IRB VRRP Virtual Address, Priority & Preempt",
        "keywords": "juniper junos irb vrrp-group virtual-address priority preempt accept-data",
        "content": (
            "Juniper Junos first-hop redundancy uses VRRP on `irb.<unit>`: "
            "`set interfaces irb unit <id> family inet address <ip>/<len> vrrp-group <grp> virtual-address <vip>`, "
            "`set ... vrrp-group <grp> priority 200`, `set ... vrrp-group <grp> preempt`, and `accept-data`. "
            "Finish with `commit`. Verify via `show vrrp summary`."
        ),
    },
    # --- Arista EOS ---
    {
        "doc_id": "ARISTA-EOS-MLAG-01",
        "vendor": "arista_eos",
        "protocol": "MLAG/L2",
        "topic": "Arista EOS MLAG Peer-Link, Domain-ID & Heartbeat Recovery",
        "keywords": "arista eos mlag domain-id local-interface peer-address peer-link inactive reload-delay",
        "content": (
            "Arista EOS Multi-Chassis LAG (MLAG): Ensure both switches share identical `domain-id <ID>` under "
            "`mlag configuration`, define `local-interface Vlan4094` (with `no autostate` and `trunk group MLAGPEER`), "
            "set `peer-address <peer_ip>`, `peer-link Port-Channel100`, and `no shutdown`. "
            "Verify with `show mlag` (`state: active`, `negotiation status: Connected`)."
        ),
    },
    {
        "doc_id": "ARISTA-EOS-VARP-02",
        "vendor": "arista_eos",
        "protocol": "VARP/Anycast GW",
        "topic": "Arista EOS Virtual ARP (VARP) Active-Active Campus Gateway",
        "keywords": "arista eos varp ip virtual-router mac-address ip address virtual svi gateway",
        "content": (
            "Arista EOS active-active distributed gateway (VARP): Set global virtual MAC with "
            "`ip virtual-router mac-address 00:1c:73:00:00:99`, then on each SVI (`interface Vlan<id>`) configure "
            "`ip address <unique_ip>/<len>` plus `ip address virtual <vip>/<len>`. "
            "Verify via `show ip virtual-router`."
        ),
    },
    {
        "doc_id": "ARISTA-EOS-OSPF-03",
        "vendor": "arista_eos",
        "protocol": "OSPF",
        "topic": "Arista EOS OSPF Passive-Interface Default, Area & MTU Fix",
        "keywords": "arista eos ospf router ospf passive-interface default no passive-interface mtu",
        "content": (
            "Arista EOS OSPF: Under `router ospf <pid>`, if `passive-interface default` blocks an uplink, "
            "enable peering via `no passive-interface Ethernet<n>` (or `Port-Channel<n>`). "
            "Bind interface area via `ip ospf area <area>` and match `mtu 1500` (or `ip ospf mtu-ignore`). "
            "Verify with `show ip ospf neighbor`."
        ),
    },
    {
        "doc_id": "ARISTA-EOS-TRUNK-04",
        "vendor": "arista_eos",
        "protocol": "VLAN/Trunk",
        "topic": "Arista EOS Trunk Allowed VLAN Add & LACP Port-Channel",
        "keywords": "arista eos switchport trunk allowed vlan add native channel-group mode active ethernet",
        "content": (
            "Arista EOS uses `interface Ethernet<n>` (not GigabitEthernet). Safely add VLANs to a trunk using "
            "`switchport trunk allowed vlan add <id>` and align native VLAN with `switchport trunk native vlan <id>`. "
            "Configure LACP bundles with `channel-group <id> mode active`. Verify via `show interfaces trunk` "
            "and `show port-channel summary`."
        ),
    },
    {
        "doc_id": "ARISTA-EOS-BGP-05",
        "vendor": "arista_eos",
        "protocol": "BGP",
        "topic": "Arista EOS BGP ECMP (`maximum-paths`) & Neighbor Remote-AS Fix",
        "keywords": "arista eos bgp router bgp neighbor remote-as maximum-paths ecmp idle active",
        "content": (
            "Arista EOS BGP: Under `router bgp <asn>`, verify `neighbor <ip> remote-as <peer_asn>`, "
            "`neighbor <ip> update-source Loopback0` (if loopback peering), and `maximum-paths 4 ecmp 4`. "
            "Ensure `ip routing` is enabled globally. Verify with `show ip bgp summary`."
        ),
    },
    # --- FRRouting (FRR / Linux / Containerlab) ---
    {
        "doc_id": "FRR-OSPF-01",
        "vendor": "frr",
        "protocol": "OSPF",
        "topic": "FRRouting (vtysh) OSPF Area, Passive-Interface & MTU Mismatch Fix",
        "keywords": "frr frrouting vtysh ospf ip ospf area passive-interface mtu-ignore write memory",
        "content": (
            "FRRouting (`vtysh` -> `configure terminal`): Assign interface area with `interface eth1`, "
            "`ip ospf area 0.0.0.0`, and resolve EXSTART MTU mismatches via `ip ospf mtu-ignore`. "
            "Un-silence a passive link under `router ospf` with `no passive-interface eth1`. "
            "Save via `end` and `write memory`. Verify via `show ip ospf neighbor`."
        ),
    },
    {
        "doc_id": "FRR-BGP-02",
        "vendor": "frr",
        "protocol": "BGP",
        "topic": "FRRouting (vtysh) eBGP ebgp-requires-policy & Address-Family Activation",
        "keywords": "frr frrouting vtysh bgp ebgp-requires-policy no bgp ebgp-requires-policy route-map address-family",
        "content": (
            "FRRouting (RFC 8212 default): FRR enforces `bgp ebgp-requires-policy` by default, so eBGP sessions "
            "reach Established state with `0` prefixes exchanged unless inbound/outbound route-maps are attached "
            "(`neighbor <ip> route-map ALLOW-ALL in` / `out` under `address-family ipv4 unicast`) or "
            "`no bgp ebgp-requires-policy` is configured for lab environments. Verify via `show bgp ipv4 unicast summary`."
        ),
    },
    {
        "doc_id": "FRR-STATIC-03",
        "vendor": "frr",
        "protocol": "Static Routing",
        "topic": "FRRouting (vtysh) VRF & Static Route Remediation",
        "keywords": "frr frrouting vtysh ip route vrf next-hop static",
        "content": (
            "FRRouting static routing (`vtysh` -> `configure terminal`): Install routes via "
            "`ip route <prefix>/<len> <next-hop>` (or inside a VRF via `vrf <NAME>` then `ip route <prefix>/<len> <next-hop>`). "
            "Verify Linux/FRR FIB synchronization with `show ip route`."
        ),
    },
    # --- RFC & Cross-Vendor Fundamentals ---
    {
        "doc_id": "RFC-1812-CIDR-01",
        "vendor": "rfc_standard",
        "protocol": "IPv4/CIDR",
        "topic": "RFC 1812 Subnet Disjointness & Valid Host Address Bounds",
        "keywords": "rfc 1812 subnet overlap cidr mask broadcast network address gateway",
        "content": (
            "RFC 1812 IPv4 addressing invariants: Two routed interfaces on the same router MUST belong to disjoint "
            "CIDR prefixes (never overlapping ranges). Host and gateway IPs MUST NOT equal the subnet network ID "
            "or directed broadcast address (except /31 point-to-point RFC 3021 links)."
        ),
    },
    {
        "doc_id": "RFC-CAMPUS-DESIGN-02",
        "vendor": "rfc_standard",
        "protocol": "Campus Architecture",
        "topic": "3-Tier Multi-Building Campus Fault Isolation Order (Core -> Distribution -> Access)",
        "keywords": "campus multi-building floor core distribution access order remediation regression",
        "content": (
            "Enterprise multi-building campus remediation order: Stabilize L1/L2 inter-building Core and Distribution "
            "uplinks (trunks, LACP EtherChannel, STP root, OSPF/BGP backbone) BEFORE modifying floor Access switches "
            "or edge ACLs. Always use additive trunk commands (`allowed vlan add`) to guarantee zero collateral "
            "regression on unaffected buildings and floors."
        ),
    },
]


def _tokenize_technical(text: str) -> List[str]:
    """Tokenize CLI/protocol terms preserving hyphens, dots, and version tags."""
    raw_tokens = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", (text or "").lower())
    stop = {
        "the", "and", "for", "with", "from", "that", "this", "are", "was", "not",
        "into", "show", "output", "issue", "problem", "cannot", "unable", "failing",
        "please", "check", "fix", "network", "device", "building", "floor",
    }
    return [t for t in raw_tokens if len(t) >= 2 and t not in stop]


class OfflineNetworkingRAG:
    """Zero-VRAM offline hybrid BM25 (SQLite FTS5) + technical token reranker."""

    def __init__(self, db_path: Optional[Path] = None, in_memory: bool = False):
        self.db_path = ":memory:" if in_memory else str(db_path or DEFAULT_RAG_DB_PATH)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._ensure_seed_docs()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS kb_docs (
                doc_id TEXT PRIMARY KEY,
                vendor TEXT NOT NULL,
                protocol TEXT NOT NULL,
                topic TEXT NOT NULL,
                keywords TEXT NOT NULL,
                content TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'reference'
            )
            """
        )
        cur.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                doc_id UNINDEXED,
                vendor,
                protocol,
                topic,
                keywords,
                content,
                tokenize='porter unicode61'
            )
            """
        )
        self._conn.commit()

    def _ensure_seed_docs(self) -> None:
        cur = self._conn.cursor()
        count = cur.execute("SELECT COUNT(*) FROM kb_docs").fetchone()[0]
        if count >= len(SEED_KNOWLEDGE_DOCS):
            return
        for doc in SEED_KNOWLEDGE_DOCS:
            self.upsert_document(
                doc_id=doc["doc_id"],
                vendor=doc["vendor"],
                protocol=doc["protocol"],
                topic=doc["topic"],
                keywords=doc["keywords"],
                content=doc["content"],
                source_type="reference",
            )

    def upsert_document(
        self,
        doc_id: str,
        vendor: str,
        protocol: str,
        topic: str,
        keywords: str,
        content: str,
        source_type: str = "reference",
    ) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("DELETE FROM kb_fts WHERE doc_id = ?", (doc_id,))
            cur.execute(
                """
                INSERT INTO kb_docs (doc_id, vendor, protocol, topic, keywords, content, source_type)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    vendor=excluded.vendor,
                    protocol=excluded.protocol,
                    topic=excluded.topic,
                    keywords=excluded.keywords,
                    content=excluded.content,
                    source_type=excluded.source_type
                """,
                (doc_id, vendor, protocol, topic, keywords, content, source_type),
            )
            cur.execute(
                """
                INSERT INTO kb_fts (doc_id, vendor, protocol, topic, keywords, content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, vendor, protocol, topic, keywords, content),
            )
            self._conn.commit()

    def index_resolved_ticket(
        self,
        case_id: str,
        vendor: str,
        osi_layer: str,
        root_cause: str,
        fix_steps: Sequence[str],
    ) -> None:
        """Case-Based RAG: index a verified resolved ticket for future campus precedent retrieval."""
        cmds = " ; ".join(str(c).strip() for c in fix_steps if str(c).strip())
        self.upsert_document(
            doc_id=f"TICKET-{case_id}",
            vendor=vendor or "cisco_ios",
            protocol=osi_layer or "Network",
            topic=f"Verified Prior Resolution ({case_id})",
            keywords=f"{vendor} {osi_layer} {root_cause}",
            content=f"Root Cause: {root_cause}. Verified CLI Fix: {cmds}",
            source_type="resolved_ticket",
        )

    def count_documents(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM kb_docs").fetchone()[0])

    def search(
        self,
        query: str,
        vendor: Optional[str] = None,
        top_k: int = 3,
    ) -> Dict[str, Any]:
        """Hybrid BM25 + technical-keyword + vendor-affinity search in < 5 ms on CPU."""
        t0 = time.perf_counter()
        tokens = _tokenize_technical(query)
        if not tokens:
            return {"results": [], "latency_ms": 0.0, "total_kb_docs": self.count_documents()}

        # Build safe FTS5 OR-query using double-quoted alphanumeric tokens
        fts_terms: List[str] = []
        seen_t: set = set()
        for tok in tokens[:24]:
            cleaned = re.sub(r"[^a-zA-Z0-9_]", "", tok)
            if len(cleaned) >= 2 and cleaned not in seen_t:
                seen_t.add(cleaned)
                fts_terms.append(f'"{cleaned}"')

        candidates: List[Dict[str, Any]] = []
        with self._lock:
            if fts_terms:
                fts_expr = " OR ".join(fts_terms)
                sql = """
                    SELECT d.doc_id, d.vendor, d.protocol, d.topic, d.keywords, d.content, d.source_type,
                           bm25(kb_fts, 1.0, 2.0, 2.5, 3.0, 1.0) AS bm25_score
                    FROM kb_fts
                    JOIN kb_docs d ON d.doc_id = kb_fts.doc_id
                    WHERE kb_fts MATCH ?
                    ORDER BY bm25_score ASC
                    LIMIT 12
                """
                try:
                    rows = self._conn.execute(sql, (fts_expr,)).fetchall()
                    for r in rows:
                        candidates.append(dict(r))
                except sqlite3.OperationalError:
                    candidates = []

            # Fallback scan if FTS returned nothing
            if not candidates:
                rows = self._conn.execute(
                    "SELECT doc_id, vendor, protocol, topic, keywords, content, source_type, 0.0 AS bm25_score FROM kb_docs"
                ).fetchall()
                candidates = [dict(r) for r in rows]

        query_set = set(tokens)
        vendor_norm = (vendor or "").strip().lower()
        scored: List[Dict[str, Any]] = []
        for c in candidates:
            doc_tokens = set(_tokenize_technical(f"{c['vendor']} {c['protocol']} {c['topic']} {c['keywords']} {c['content']}"))
            overlap = len(query_set & doc_tokens) / max(1, len(query_set))
            # SQLite bm25 is negative (more negative = better match)
            bm25_mag = max(0.0, -float(c.get("bm25_score") or 0.0))
            vendor_boost = 0.0
            doc_v = str(c["vendor"]).lower()
            if vendor_norm:
                if doc_v == vendor_norm or (vendor_norm.startswith("cisco") and doc_v.startswith("cisco")):
                    vendor_boost = 3.5
                elif doc_v == "rfc_standard":
                    vendor_boost = 0.5
                else:
                    vendor_boost = -1.5
            final_score = round(bm25_mag + (6.0 * overlap) + vendor_boost, 4)
            scored.append(
                {
                    "doc_id": c["doc_id"],
                    "vendor": c["vendor"],
                    "protocol": c["protocol"],
                    "topic": c["topic"],
                    "content": c["content"],
                    "source_type": c["source_type"],
                    "score": final_score,
                }
            )

        scored.sort(key=lambda x: (-x["score"], x["doc_id"]))
        top_results = [r for r in scored[:top_k] if r["score"] > 0.2]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "results": top_results,
            "latency_ms": elapsed_ms,
            "total_kb_docs": self.count_documents(),
        }

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass


_GLOBAL_RAG: Optional[OfflineNetworkingRAG] = None


def get_rag_engine() -> OfflineNetworkingRAG:
    """Return a singleton zero-VRAM offline RAG instance."""
    global _GLOBAL_RAG
    if _GLOBAL_RAG is None:
        _GLOBAL_RAG = OfflineNetworkingRAG()
    return _GLOBAL_RAG


def format_rag_snippets_for_prompt(snippets: Sequence[Dict[str, Any]]) -> str:
    """Compact prompt block for injecting retrieved multi-vendor CLI docs."""
    if not snippets:
        return ""
    lines = ["[OFFLINE VERIFIED CLI REFERENCE (ZERO-VRAM RAG)]"]
    for idx, s in enumerate(snippets, 1):
        lines.append(
            f"{idx}. [{s.get('vendor', 'cisco_ios')} | {s.get('protocol', '')}] "
            f"{s.get('topic', '')}: {s.get('content', '')}"
        )
    return "\n".join(lines)
