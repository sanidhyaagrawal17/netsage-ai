"""
db.py - Normalized BCNF Relational Persistence Layer for NetSage AI

Implements ACID-compliant SQLite persistence with strict foreign-key integrity:
  - Devices
  - SubnetCatalog (BCNF extraction eliminating InterfaceID -> SubnetMask -> NetworkAddress)
  - Interfaces
  - IPConfigs
  - DiagnosticRuns
  - DetectedAnomalies
  - RemediationLogs
"""

from __future__ import annotations

import datetime
import ipaddress
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "netsage_audit.db"


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Create normalized BCNF schema tables and indices if they do not exist."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS Devices (
                    device_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hostname TEXT UNIQUE NOT NULL,
                    device_type TEXT NOT NULL DEFAULT 'Router',
                    model TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS SubnetCatalog (
                    subnet_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cidr TEXT UNIQUE NOT NULL,
                    subnet_mask TEXT NOT NULL,
                    network_address TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS Interfaces (
                    interface_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id INTEGER NOT NULL,
                    interface_name TEXT NOT NULL,
                    mac_address TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'up',
                    UNIQUE(device_id, interface_name),
                    FOREIGN KEY(device_id) REFERENCES Devices(device_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS IPConfigs (
                    ip_config_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    interface_id INTEGER NOT NULL,
                    subnet_id INTEGER NOT NULL,
                    ip_address TEXT NOT NULL,
                    is_gateway INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(interface_id) REFERENCES Interfaces(interface_id) ON DELETE CASCADE,
                    FOREIGN KEY(subnet_id) REFERENCES SubnetCatalog(subnet_id) ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS DiagnosticRuns (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL,
                    osi_layer TEXT NOT NULL DEFAULT 'Network',
                    severity TEXT NOT NULL DEFAULT 'Medium',
                    model_used TEXT NOT NULL DEFAULT 'qwen2.5-coder:3b',
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    verified_pass INTEGER NOT NULL DEFAULT 1,
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS DetectedAnomalies (
                    anomaly_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    rule_id TEXT NOT NULL,
                    layer TEXT NOT NULL DEFAULT 'Network',
                    severity TEXT NOT NULL DEFAULT 'Medium',
                    description TEXT NOT NULL,
                    evidence_snippet TEXT DEFAULT '',
                    FOREIGN KEY(run_id) REFERENCES DiagnosticRuns(run_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS RemediationLogs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    suggested_commands TEXT NOT NULL DEFAULT '',
                    rollback_commands TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL DEFAULT 'Pending',
                    engineer_notes TEXT DEFAULT '',
                    timestamp TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES DiagnosticRuns(run_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_runs_case ON DiagnosticRuns(case_id);
                CREATE INDEX IF NOT EXISTS idx_anomalies_run ON DetectedAnomalies(run_id);
                CREATE INDEX IF NOT EXISTS idx_remediation_run ON RemediationLogs(run_id);
            """)
    finally:
        conn.close()


def upsert_device_interface(
    hostname: str,
    device_type: str,
    interface_name: str,
    ip_addr: Optional[str] = None,
    subnet_mask: Optional[str] = None,
    status: str = "up",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Persist device, interface, and BCNF SubnetCatalog/IPConfig records."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO Devices (hostname, device_type) VALUES (?, ?)",
                (hostname, device_type),
            )
            dev_id = conn.execute(
                "SELECT device_id FROM Devices WHERE hostname = ?", (hostname,)
            ).fetchone()["device_id"]

            conn.execute(
                """
                INSERT INTO Interfaces (device_id, interface_name, status)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id, interface_name) DO UPDATE SET status=excluded.status
                """,
                (dev_id, interface_name, status),
            )
            intf_id = conn.execute(
                "SELECT interface_id FROM Interfaces WHERE device_id = ? AND interface_name = ?",
                (dev_id, interface_name),
            ).fetchone()["interface_id"]

            if ip_addr and subnet_mask:
                net = ipaddress.IPv4Network(f"{ip_addr}/{subnet_mask}", strict=False)
                cidr = str(net)
                conn.execute(
                    "INSERT OR IGNORE INTO SubnetCatalog (cidr, subnet_mask, network_address) VALUES (?, ?, ?)",
                    (cidr, str(net.netmask), str(net.network_address)),
                )
                sub_id = conn.execute(
                    "SELECT subnet_id FROM SubnetCatalog WHERE cidr = ?", (cidr,)
                ).fetchone()["subnet_id"]
                conn.execute(
                    "INSERT INTO IPConfigs (interface_id, subnet_id, ip_address) VALUES (?, ?, ?)",
                    (intf_id, sub_id, ip_addr),
                )
            return intf_id
    finally:
        conn.close()


def log_diagnostic_run(
    case_id: str,
    osi_layer: str,
    severity: str,
    model_used: str,
    latency_ms: float,
    verified_pass: bool,
    findings: List[Dict[str, Any]],
    suggested_commands: str = "",
    rollback_commands: str = "",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Record a diagnostic run, its detected anomalies, and initial remediation log."""
    init_db(db_path)
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO DiagnosticRuns (case_id, osi_layer, severity, model_used, latency_ms, verified_pass, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, osi_layer, severity, model_used, round(latency_ms, 3), int(verified_pass), ts),
            )
            run_id = cur.lastrowid

            for f in findings:
                conn.execute(
                    """
                    INSERT INTO DetectedAnomalies (run_id, rule_id, layer, severity, description, evidence_snippet)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        f.get("rule_id", "RULE-UNKNOWN"),
                        f.get("layer", osi_layer),
                        f.get("severity", severity),
                        f.get("description", f.get("title", "")),
                        f.get("evidence_snippet", ""),
                    ),
                )

            if suggested_commands:
                conn.execute(
                    """
                    INSERT INTO RemediationLogs (run_id, suggested_commands, rollback_commands, decision, timestamp)
                    VALUES (?, ?, ?, 'Pending', ?)
                    """,
                    (run_id, suggested_commands, rollback_commands, ts),
                )
            return int(run_id)
    finally:
        conn.close()


def log_remediation_review(
    case_id: str,
    decision: str,
    suggested_commands: str,
    rollback_commands: str = "",
    engineer_notes: str = "",
    osi_layer: str = "Network",
    model_used: str = "qwen2.5-coder:3b",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Persist Human-in-the-Loop review decision into SQLite."""
    init_db(db_path)
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        with conn:
            row = conn.execute(
                "SELECT run_id FROM DiagnosticRuns WHERE case_id = ? ORDER BY run_id DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            if row:
                run_id = row["run_id"]
            else:
                cur = conn.execute(
                    """
                    INSERT INTO DiagnosticRuns (case_id, osi_layer, severity, model_used, latency_ms, verified_pass, timestamp)
                    VALUES (?, ?, 'Medium', ?, 0.0, 1, ?)
                    """,
                    (case_id, osi_layer, model_used, ts),
                )
                run_id = cur.lastrowid

            cur = conn.execute(
                """
                INSERT INTO RemediationLogs (run_id, suggested_commands, rollback_commands, decision, engineer_notes, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, suggested_commands, rollback_commands, decision, engineer_notes, ts),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def measure_bcnf_footprint_reduction(num_snapshots: int = 50, ports_per_switch: int = 24) -> Dict[str, Any]:
    """
    Empirically measure storage footprint of an unnormalized 1NF flat table
    versus the BCNF normalized schema over identical campus topology snapshots.
    """
    with tempfile.TemporaryDirectory() as tmp:
        flat_db = Path(tmp) / "flat_1nf.db"
        bcnf_db = Path(tmp) / "normalized_bcnf.db"

        # 1. Flat unnormalized table
        c1 = sqlite3.connect(str(flat_db))
        with c1:
            c1.execute("""
                CREATE TABLE FlatTopologySnapshots (
                    snapshot_id INTEGER,
                    hostname TEXT,
                    device_type TEXT,
                    model TEXT,
                    interface_name TEXT,
                    mac_address TEXT,
                    status TEXT,
                    ip_address TEXT,
                    subnet_mask TEXT,
                    network_address TEXT,
                    cidr TEXT
                )
            """)
            rows = []
            for snap in range(num_snapshots):
                for port in range(1, ports_per_switch + 1):
                    rows.append((
                        snap,
                        "Distribution-SW1-Campus-BlockA",
                        "Layer2-Managed-Switch",
                        "Cisco-Catalyst-2960-24TT-L",
                        f"GigabitEthernet0/{port}",
                        f"00:1A:2B:3C:4D:{port:02X}",
                        "up",
                        f"192.168.10.{port}",
                        "255.255.255.0",
                        "192.168.10.0",
                        "192.168.10.0/24",
                    ))
            c1.executemany(
                "INSERT INTO FlatTopologySnapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        c1.close()

        # 2. Normalized BCNF schema
        init_db(bcnf_db)
        c2 = get_connection(bcnf_db)
        with c2:
            c2.execute(
                "INSERT INTO Devices (hostname, device_type, model) VALUES (?, ?, ?)",
                ("Distribution-SW1-Campus-BlockA", "Layer2-Managed-Switch", "Cisco-Catalyst-2960-24TT-L"),
            )
            dev_id = c2.execute("SELECT last_insert_rowid()").fetchone()[0]
            c2.execute(
                "INSERT INTO SubnetCatalog (cidr, subnet_mask, network_address) VALUES (?, ?, ?)",
                ("192.168.10.0/24", "255.255.255.0", "192.168.10.0"),
            )
            sub_id = c2.execute("SELECT last_insert_rowid()").fetchone()[0]
            for port in range(1, ports_per_switch + 1):
                c2.execute(
                    "INSERT INTO Interfaces (device_id, interface_name, mac_address, status) VALUES (?, ?, ?, ?)",
                    (dev_id, f"GigabitEthernet0/{port}", f"00:1A:2B:3C:4D:{port:02X}", "up"),
                )
                intf_id = c2.execute("SELECT last_insert_rowid()").fetchone()[0]
                for _ in range(num_snapshots):
                    c2.execute(
                        "INSERT INTO IPConfigs (interface_id, subnet_id, ip_address) VALUES (?, ?, ?)",
                        (intf_id, sub_id, f"192.168.10.{port}"),
                    )
        c2.close()

        flat_bytes = flat_db.stat().st_size
        bcnf_bytes = bcnf_db.stat().st_size
        reduction_pct = ((flat_bytes - bcnf_bytes) / flat_bytes) * 100.0 if flat_bytes else 0.0
        return {
            "flat_bytes": flat_bytes,
            "bcnf_bytes": bcnf_bytes,
            "flat_kb": round(flat_bytes / 1024.0, 2),
            "bcnf_kb": round(bcnf_bytes / 1024.0, 2),
            "reduction_pct": round(reduction_pct, 2),
            "num_snapshots": num_snapshots,
            "ports_per_switch": ports_per_switch,
        }
