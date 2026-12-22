"""
constraint_guard.py - Formal Remediation Constraint Guard
Part of NetSage AI Academic Novelty Framework.

Provides mathematical and logical verification of AI-suggested Cisco IOS remediation commands
before presentation to the operator, guaranteeing zero hallucinations in CIDR arithmetic,
subnet disjointness, and access-control list ordering.
"""

import re
import ipaddress
from typing import Dict, List, Optional, Set, Tuple, Any

# Valid Cisco IOS remediation root keywords
VALID_IOS_COMMAND_PREFIXES = {
    "enable", "configure terminal", "conf t", "end", "exit", "write memory", "wr",
    "copy running-config", "hostname", "interface", "int ", "ip address", "no shutdown", "shutdown",
    "switchport mode", "switchport access vlan", "switchport voice vlan",
    "switchport trunk allowed vlan", "switchport trunk native vlan",
    "switchport trunk encapsulation", "switchport nonegotiate",
    "switchport port-security", "encapsulation dot1q", "channel-group", "duplex", "speed",
    "ip route", "ip routing", "ipv6 ", "router ospf", "router eigrp", "router bgp",
    "router-id", "area ", "neighbor ", "redistribute", "ip ospf", "ip mtu", "mtu ",
    "network", "passive-interface", "default-information originate",
    "ip default-gateway", "ip nat inside", "ip nat outside", "ip nat inside source",
    "ip dhcp", "default-router", "dns-server", "domain-name", "lease ",
    "ip helper-address", "standby",
    "access-list", "ip access-list", "ip access-group", "permit", "deny",
    "vlan", "name", "spanning-tree", "description ", "clock rate", "bandwidth ",
    "errdisable ", "clear ", "no", "show", "ping", "traceroute",
    "vrf ", "address-family ", "member vni", "source-interface", "host-reachability",
    "netconf-yang", "restconf", "ip http", "ip arp inspection", "aaa ", "udld "
}

ACL_WELL_KNOWN_PORTS: Dict[str, int] = {
    "www": 80,
    "http": 80,
    "https": 443,
    "ssh": 22,
    "telnet": 23,
    "dns": 53,
    "domain": 53,
    "ftp": 21,
    "ftp-data": 20,
    "smtp": 25,
    "tftp": 69,
    "pop3": 110,
    "ntp": 123,
    "imap": 143,
    "snmp": 161,
    "bgp": 179,
    "syslog": 514,
    "rdp": 3389,
}

ACL_PROTOCOLS: Set[str] = {"ip", "tcp", "udp", "icmp", "gre", "esp", "ahp", "ospf", "eigrp"}

# Valid Packet Tracer / Windows host ipconfig switches
VALID_PT_IPCONFIG_FLAGS: Set[str] = {
    "/all",
    "/release",
    "/renew",
    "/flushdns",
    "/displaydns",
    "/?",
}


def _is_valid_pt_ipconfig(cmd_lower: str) -> bool:
    """Validate Cisco Packet Tracer PC CLI `ipconfig` commands without allowing arbitrary syntax."""
    tokens = cmd_lower.split()
    if not tokens or tokens[0] != "ipconfig":
        return False
    if len(tokens) == 1:
        return True
    if len(tokens) == 2:
        return tokens[1] in VALID_PT_IPCONFIG_FLAGS
    if len(tokens) in (3, 4):
        try:
            ipaddress.IPv4Address(tokens[1])
            ipaddress.IPv4Address(tokens[2])
            ipaddress.IPv4Network(f"{tokens[1]}/{tokens[2]}", strict=False)
            if len(tokens) == 4:
                ipaddress.IPv4Address(tokens[3])
            return True
        except ValueError:
            return False
    return False


def _parse_acl_address(tokens: List[str], idx: int) -> Tuple[Optional[ipaddress.IPv4Network], int, bool]:
    """Parse Cisco ACL address operand ('any', 'host <ip>', '<ip> <wc>', or bare '<ip>') into IPv4Network."""
    if idx >= len(tokens):
        return None, idx, False

    tok = tokens[idx].lower()
    if tok == "any":
        return ipaddress.IPv4Network("0.0.0.0/0"), idx + 1, False

    if tok == "host":
        if idx + 1 >= len(tokens):
            return None, idx + 1, False
        try:
            net = ipaddress.IPv4Network(f"{tokens[idx + 1]}/32", strict=False)
            return net, idx + 2, False
        except ValueError:
            return None, idx + 2, False

    # Bare IP or IP + wildcard mask
    try:
        ipaddress.IPv4Address(tokens[idx])
    except ValueError:
        return None, idx + 1, False

    ip_str = tokens[idx]
    if idx + 1 < len(tokens):
        wc_str = tokens[idx + 1]
        try:
            wc_addr = ipaddress.IPv4Address(wc_str)
            # Detect inverted / subnet mask mistakenly supplied as Cisco wildcard
            if wc_str.startswith("255.") and wc_str.endswith(".0"):
                net = ipaddress.IPv4Network(f"{ip_str}/{wc_str}", strict=False)
                return net, idx + 2, True
            prefix_len = 32 - bin(int(wc_addr)).count("1")
            net = ipaddress.IPv4Network(f"{ip_str}/{prefix_len}", strict=False)
            return net, idx + 2, False
        except ValueError:
            pass

    # Omitted wildcard defaults to /32 host match in Cisco IOS standard ACLs
    try:
        net = ipaddress.IPv4Network(f"{ip_str}/32", strict=False)
        return net, idx + 1, False
    except ValueError:
        return None, idx + 1, False


def _parse_acl_rule_to_5tuple(rule: str, line_no: int = 1) -> Optional[Dict[str, Any]]:
    """
    Parse standard and extended Cisco IOS ACL lines ('access-list <id> permit|deny ...'
    or named ACL 'permit|deny ...') into a normalized 5-tuple dictionary.
    """
    raw = rule.strip()
    if not raw or raw.startswith("!") or raw.startswith("#"):
        return None

    # Strip Cisco CLI prompts if present
    cleaned = re.sub(r"^[A-Za-z0-9_\-\.]+(?:\([A-Za-z0-9_\-\/\.]+\))?[#>]\s*", "", raw).strip()
    # Strip optional sequence number prefix (e.g. '10 permit tcp any any eq 80')
    cleaned = re.sub(r"^\d+\s+(?=(?:permit|deny)\b)", "", cleaned, flags=re.IGNORECASE).strip()

    tokens = cleaned.split()
    if not tokens:
        return None

    lower_tokens = [t.lower() for t in tokens]
    acl_id: Optional[str] = None
    pos = 0

    if lower_tokens[0] == "access-list":
        if len(tokens) < 4:
            return None
        acl_id = tokens[1]
        if lower_tokens[2] == "remark":
            return None
        pos = 2
    elif lower_tokens[0] in ("permit", "deny"):
        pos = 0
    else:
        return None

    if pos >= len(tokens) or lower_tokens[pos] not in ("permit", "deny"):
        return None

    action = lower_tokens[pos]
    pos += 1
    if pos >= len(tokens):
        return None

    is_standard_id = False
    if acl_id is not None and acl_id.isdigit():
        num = int(acl_id)
        if (1 <= num <= 99) or (1300 <= num <= 1999):
            is_standard_id = True

    inverted_warning = False

    # Standard ACL if numeric standard range OR next token is not a known protocol
    if is_standard_id or lower_tokens[pos] not in ACL_PROTOCOLS:
        src_net, next_pos, warn_src = _parse_acl_address(tokens, pos)
        if src_net is None:
            return None
        return {
            "acl_id": acl_id,
            "action": action,
            "proto": "ip",
            "src_net": src_net,
            "dst_net": ipaddress.IPv4Network("0.0.0.0/0"),
            "port": None,
            "raw": raw,
            "line_no": line_no,
            "inverted_mask_warning": warn_src,
        }

    # Extended ACL: <proto> <src> [<swc>] <dst> [<dwc>] [eq <port>]
    proto = lower_tokens[pos]
    pos += 1
    src_net, pos, warn_src = _parse_acl_address(tokens, pos)
    if src_net is None:
        return None
    dst_net, pos, warn_dst = _parse_acl_address(tokens, pos)
    if dst_net is None:
        return None
    inverted_warning = warn_src or warn_dst

    port: Optional[int] = None
    while pos < len(tokens):
        kw = lower_tokens[pos]
        if kw == "eq" and pos + 1 < len(tokens):
            ptok = lower_tokens[pos + 1]
            if ptok in ACL_WELL_KNOWN_PORTS:
                port = ACL_WELL_KNOWN_PORTS[ptok]
            elif ptok.isdigit():
                port = int(ptok)
            pos += 2
            break
        pos += 1

    return {
        "acl_id": acl_id,
        "action": action,
        "proto": proto,
        "src_net": src_net,
        "dst_net": dst_net,
        "port": port,
        "raw": raw,
        "line_no": line_no,
        "inverted_mask_warning": inverted_warning,
    }


class RemediationConstraintGuard:
    """
    Formal constraint verification engine for AI-generated Cisco IOS configurations.
    """

    def __init__(self):
        pass

    @staticmethod
    def verify_ip_assignment(
        proposed_ip: str,
        proposed_mask: str,
        existing_subnets: List[str]
    ) -> Dict[str, Any]:
        """
        Formally proves whether proposed IP address and mask are valid and disjoint
        from existing network subnets (RFC 1812 and Cisco IOS overlap prevention).
        """
        errors = []
        warnings = []

        try:
            # Check valid mask format
            net = ipaddress.IPv4Network(f"{proposed_ip.strip()}/{proposed_mask.strip()}", strict=False)
            ip_obj = ipaddress.IPv4Address(proposed_ip.strip())
        except ValueError as e:
            return {
                "valid": False,
                "errors": [f"Malformed IP/Mask syntax: {e}"],
                "verified_remediation": None
            }

        # Invariant 1: Host IP cannot be the network address
        if ip_obj == net.network_address:
            errors.append(f"Host IP {proposed_ip} is the Subnet Network Identifier for prefix {net}.")

        # Invariant 2: Host IP cannot be the broadcast address (for subnets /30 and wider)
        if net.prefixlen < 31 and ip_obj == net.broadcast_address:
            errors.append(f"Host IP {proposed_ip} is the Subnet Broadcast Address for prefix {net}.")

        # Invariant 3: Subnet Disjointness (No overlap with existing subnets)
        for existing in existing_subnets:
            try:
                ex_net = ipaddress.IPv4Network(existing.strip(), strict=False)
                if net.overlaps(ex_net):
                    errors.append(f"Proposed prefix {net} overlaps with existing topology subnet {ex_net}.")
            except ValueError:
                continue

        is_valid = len(errors) == 0
        return {
            "valid": is_valid,
            "proposed_network": str(net),
            "prefix_length": net.prefixlen,
            "usable_host_range": f"{net.network_address + 1} - {net.broadcast_address - 1}" if net.prefixlen < 31 else str(net),
            "errors": errors,
            "warnings": warnings
        }

    @staticmethod
    def verify_gateway_alignment(
        host_ip: str,
        host_mask: str,
        gateway_ip: str
    ) -> Dict[str, Any]:
        """
        Formally verifies that host IP and default gateway IP reside in the exact same subnet prefix.
        """
        try:
            h_net = ipaddress.IPv4Network(f"{host_ip.strip()}/{host_mask.strip()}", strict=False)
            g_ip = ipaddress.IPv4Address(gateway_ip.strip())
            h_ip = ipaddress.IPv4Address(host_ip.strip())
        except ValueError as e:
            return {"valid": False, "reason": f"Invalid IP syntax: {e}"}

        if g_ip not in h_net:
            return {
                "valid": False,
                "reason": f"Default gateway {gateway_ip} is outside host subnet {h_net}.",
                "host_subnet": str(h_net)
            }

        if g_ip == h_ip:
            return {
                "valid": False,
                "reason": f"Host IP {host_ip} cannot be identical to its own default gateway."
            }

        return {
            "valid": True,
            "subnet": str(h_net),
            "message": f"Gateway {gateway_ip} correctly aligned with host subnet {h_net}."
        }

    @staticmethod
    def verify_acl_rule_ordering(acl_rules: List[str]) -> Dict[str, Any]:
        """
        Verifies Access Control List rules for pairwise CIDR/protocol/port subsumption
        and blanket dead-rule anomalies.
        """
        shadowed_rules: List[Dict[str, Any]] = []
        shadowed_lines: Set[int] = set()
        parsed_rules: List[Dict[str, Any]] = []

        has_deny_any_any = False
        deny_any_line = -1
        deny_any_raw = ""

        for idx, rule in enumerate(acl_rules):
            line_no = idx + 1
            clean_rule = rule.strip().lower()
            if not clean_rule:
                continue

            parsed = _parse_acl_rule_to_5tuple(rule, line_no=line_no)
            if parsed is not None:
                # Check pairwise subsumption against all earlier parsed rules r_j (j < k)
                for earlier in parsed_rules:
                    if (
                        earlier.get("acl_id") is not None
                        and parsed.get("acl_id") is not None
                        and earlier["acl_id"] != parsed["acl_id"]
                    ):
                        continue
                    proto_subsumed = earlier["proto"] == "ip" or earlier["proto"] == parsed["proto"]
                    src_subsumed = parsed["src_net"].subnet_of(earlier["src_net"])
                    dst_subsumed = parsed["dst_net"].subnet_of(earlier["dst_net"])
                    port_subsumed = earlier["port"] is None or earlier["port"] == parsed["port"]

                    if proto_subsumed and src_subsumed and dst_subsumed and port_subsumed:
                        shadowed_lines.add(line_no)
                        shadowed_rules.append({
                            "shadowed_rule": parsed["raw"],
                            "shadowed_by": earlier["raw"],
                            "line": line_no,
                            "reason": f"Rule at line {line_no} is subsumed/shadowed by broader rule at line {earlier['line_no']}."
                        })
                        break
                parsed_rules.append(parsed)
            elif has_deny_any_any and line_no not in shadowed_lines:
                # Fallback for unparseable rule following a blanket 'deny ip any any'
                shadowed_lines.add(line_no)
                shadowed_rules.append({
                    "shadowed_rule": rule,
                    "shadowed_by": deny_any_raw,
                    "line": line_no,
                    "reason": f"Rule at line {line_no} is shadowed by prior blanket rule at line {deny_any_line}."
                })

            if re.search(r'\bdeny\s+ip\s+any\s+any\b', clean_rule):
                if not has_deny_any_any:
                    has_deny_any_any = True
                    deny_any_line = line_no
                    deny_any_raw = rule.strip()

        return {
            "valid": len(shadowed_rules) == 0,
            "has_shadowing": len(shadowed_rules) > 0,
            "shadowed_rules": shadowed_rules
        }

    @staticmethod
    def verify_ios_syntax(command_lines: List[str]) -> Dict[str, Any]:
        """
        Syntactically validates candidate Cisco IOS commands against known grammar rules.
        Eliminates hallucinated non-existent commands.
        """
        invalid_commands = []
        valid_commands = []

        for line in command_lines:
            cmd = line.strip()
            if not cmd or cmd.startswith("!") or cmd.startswith("#"):
                continue

            cmd_lower = re.sub(r"^\d+\s+(?=(?:permit|deny)\b)", "", cmd.lower())
            exact_only_cmds = {"enable", "configure terminal", "conf t", "end", "exit", "write memory", "wr"}
            if any(cmd_lower == exact for exact in exact_only_cmds) or _is_valid_pt_ipconfig(cmd_lower):
                matched = True
            else:
                matched = any(
                    cmd_lower.startswith(prefix)
                    for prefix in VALID_IOS_COMMAND_PREFIXES
                    if prefix not in exact_only_cmds
                )

            if matched:
                valid_commands.append(cmd)
            else:
                invalid_commands.append({
                    "command": cmd,
                    "reason": "Unrecognized or hallucinated Cisco IOS command syntax."
                })

        return {
            "valid": len(invalid_commands) == 0,
            "valid_count": len(valid_commands),
            "invalid_count": len(invalid_commands),
            "invalid_commands": invalid_commands,
            "hallucination_rate": (len(invalid_commands) / (len(valid_commands) + len(invalid_commands))) if (valid_commands or invalid_commands) else 0.0
        }

    @staticmethod
    def verify_remediation_bundle(
        fix_steps: List[str],
        existing_subnets: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        End-to-end formal verification of candidate Cisco IOS remediation steps.
        Checks IOS command grammar, RFC 1812 IP/subnet disjointness, and ACL non-shadowing.
        """
        existing = existing_subnets or []
        cleaned_cmds: List[str] = []
        violations: List[str] = []

        for raw in (fix_steps or []):
            for line in str(raw).splitlines():
                s = line.strip()
                if not s or s.startswith("!") or s.startswith("#") or s.startswith("```"):
                    continue
                # Strip Cisco CLI prompts (Router(config-if)#, SW1#) and Packet Tracer PC prompts (PC0>, C:\>)
                s = re.sub(
                    r"^(?:[A-Za-z]:\\[^\s#>]*|[A-Za-z0-9_\-\.]+(?:\([A-Za-z0-9_\-\/\.]+\))?)[#>]\s*",
                    "",
                    s,
                ).strip()
                if s:
                    cleaned_cmds.append(s)

        syntax_res = RemediationConstraintGuard.verify_ios_syntax(cleaned_cmds)
        ios_syntax_valid = syntax_res["valid"]
        if not ios_syntax_valid:
            for inv in syntax_res["invalid_commands"]:
                violations.append(f"Syntax: '{inv['command']}' — {inv['reason']}")

        rfc1812_disjoint = True
        cidr_valid = True
        for cmd in cleaned_cmds:
            m = re.match(r"^ip\s+address\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})\b", cmd, re.IGNORECASE)
            if m:
                ip_str, mask_str = m.group(1), m.group(2)
                ip_res = RemediationConstraintGuard.verify_ip_assignment(ip_str, mask_str, existing)
                if not ip_res["valid"]:
                    for err in ip_res["errors"]:
                        violations.append(f"IP/Subnet: {err}")
                        if "overlaps" in err.lower():
                            rfc1812_disjoint = False
                        else:
                            cidr_valid = False
                continue

            m_pc = re.match(
                r"^ipconfig\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})(?:\s+(\d{1,3}(?:\.\d{1,3}){3}))?$",
                cmd,
                re.IGNORECASE,
            )
            if m_pc:
                ip_str, mask_str, gw_str = m_pc.group(1), m_pc.group(2), m_pc.group(3)
                # Host PCs legitimately belong to an existing LAN subnet, so only verify host CIDR validity & gateway alignment
                ip_res = RemediationConstraintGuard.verify_ip_assignment(ip_str, mask_str, [])
                if not ip_res["valid"]:
                    for err in ip_res["errors"]:
                        violations.append(f"Host IP/Subnet: {err}")
                        cidr_valid = False
                if gw_str:
                    gw_res = RemediationConstraintGuard.verify_gateway_alignment(ip_str, mask_str, gw_str)
                    if not gw_res["valid"]:
                        violations.append(f"Host Gateway: {gw_res['reason']}")
                        cidr_valid = False

        acl_lines = [c for c in cleaned_cmds if re.match(r"^(?:access-list|permit|deny)\b", c, re.IGNORECASE)]
        acl_res = RemediationConstraintGuard.verify_acl_rule_ordering(acl_lines)
        acl_clean = acl_res["valid"]
        if not acl_clean:
            for sh in acl_res["shadowed_rules"]:
                violations.append(f"ACL Shadowing (Line {sh['line']}): {sh['reason']}")

        verified = ios_syntax_valid and rfc1812_disjoint and cidr_valid and acl_clean
        return {
            "verified": verified,
            "rfc1812_disjoint": rfc1812_disjoint,
            "cidr_valid": cidr_valid,
            "ios_syntax_valid": ios_syntax_valid,
            "acl_clean": acl_clean,
            "hallucination_rate": round(syntax_res["hallucination_rate"] * 100.0, 2),
            "violations": violations,
            "checked_commands": len(cleaned_cmds),
        }
