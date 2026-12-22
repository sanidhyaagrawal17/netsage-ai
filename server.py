"""NetSage AI - Modern High-Performance FastAPI Backend Server.

Provides REST APIs for:
- 30 practice cases dataset (/api/cases)
- Live Packet Tracer clipboard buffer (/api/live)
- Multi-tier diagnostic engine (rules + SLM) (/api/diagnose)
- Human-in-the-Loop review logging (/api/review)
- Empirical benchmark dataset (/api/benchmarks)
- Serves modern static web frontend
"""

from __future__ import annotations
from contextlib import asynccontextmanager
import requests

import base64
import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import pandas as pd
import uvicorn
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
import threading
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Local diagnostic engines
from checker import run_all_checks, extract_relevant_context
from pt_ipc_client import fetch_topology_via_ipc
from ocr_engine import extract_text_from_image
from llm_engine import (
    log_telemetry_and_audit,
    query_local_slm,
    query_local_slm_stream,
    chat_slm_stream,
    is_vision_capable_model,
    normalize_base64_images,
    DEFAULT_OLLAMA_KEEP_ALIVE,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_NUM_CTX,
    get_optimal_threads,
    chat_with_twin_tools_stream,
)
from topology_graph import (
    build_default_enterprise_topology,
    calculate_relative_distances,
    NetworkPropertyGraph,
    parse_topology_text_to_graph,
    synthesize_topology_from_prompt,
    extract_topology_json_from_llm_output,
    is_llm_topology_request,
)
from constraint_guard import RemediationConstraintGuard
from db import init_db, log_diagnostic_run, log_remediation_review, measure_bcnf_footprint_reduction
from campus_engine import (
    CampusTopology,
    build_campus_from_bundle,
    build_demo_campus_scenario,
    campus_from_property_graph,
    extract_fault_cone,
    verify_campus_device_fixes,
)
from rag_engine import get_rag_engine, format_rag_snippets_for_prompt

# Active Neuro-Symbolic Digital Twin Topology
_active_topology = build_default_enterprise_topology(has_mismatch=True)
_active_campus: Optional[CampusTopology] = None
_active_campus_scenario: Optional[str] = None
_topology_source: str = "baseline"  # llm | campus_preset | baseline | imported
_active_campus_meta: Dict[str, Any] = {}
_topology_title: str = "Enterprise Baseline"
_active_packet_walk: Optional[Dict[str, Any]] = None
_active_fault_cone: Optional[Dict[str, Any]] = None

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CASES_FILE = BASE_DIR / "cases.csv"
PROMPT_FILE = BASE_DIR / "diagnose_prompt.md"
LIVE_INPUT_FILE = BASE_DIR / "live_cli_input.txt"
RESPONSIBLE_LOG_FILE = BASE_DIR / "responsible_ai_log.csv"
BENCHMARK_LOG_FILE = BASE_DIR / "benchmark_paper_results.csv"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
OLLAMA_ERR_LOG_FILE = BASE_DIR / "ollama.err.log"

_ollama_lock = threading.Lock()
_ollama_proc: Optional[subprocess.Popen] = None


def _normalize_ollama_url(ollama_host: Optional[str] = None) -> str:
    """Normalize an Ollama host/URL into a connectable base HTTP URL."""
    raw = (ollama_host or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).strip().rstrip("/")
    if not raw:
        raw = DEFAULT_OLLAMA_HOST
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    # 0.0.0.0 is valid as a server bind address, but clients must probe loopback on Windows.
    if parsed.hostname == "0.0.0.0":
        port = f":{parsed.port}" if parsed.port else ":11434"
        return f"{parsed.scheme}://127.0.0.1{port}"
    return raw


def _is_local_ollama_host(ollama_url: str) -> bool:
    """Return True when the normalized URL targets the local loopback interface."""
    hostname = (urlparse(ollama_url).hostname or "").lower()
    return hostname in {"127.0.0.1", "localhost", "::1"}


def _is_ollama_reachable(ollama_url: str, timeout: float = 1.5) -> bool:
    """Check whether Ollama is accepting HTTP API requests on /api/tags."""
    try:
        r = requests.get(f"{ollama_url}/api/tags", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def _find_ollama_executable() -> Optional[str]:
    """Locate the local Ollama CLI binary across PATH and standard Windows install paths."""
    override = os.environ.get("OLLAMA_EXE", "").strip()
    if override and Path(override).is_file():
        return override

    on_path = shutil.which("ollama")
    if on_path:
        return on_path

    candidates = [Path(r"D:\ollama\ollama.exe")]
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe")
    program_files = os.environ.get("ProgramFiles", "").strip()
    if program_files:
        candidates.append(Path(program_files) / "Ollama" / "ollama.exe")

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _build_ollama_env(ollama_url: str) -> Dict[str, str]:
    """Build environment variables matching start.bat GPU tuning and local model storage."""
    env = os.environ.copy()
    env.setdefault("CUDA_VISIBLE_DEVICES", "0")
    env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    env.setdefault("OLLAMA_KEEP_ALIVE", "24h")
    if "OLLAMA_MODELS" not in env and Path(r"D:\Ollama_Models").is_dir():
        env["OLLAMA_MODELS"] = r"D:\Ollama_Models"
    parsed = urlparse(ollama_url)
    if parsed.netloc:
        env["OLLAMA_HOST"] = parsed.netloc
    return env


def ensure_ollama_running(
    ollama_host: Optional[str] = None,
    wait: bool = True,
    timeout: float = 15.0,
    skip_initial_probe: bool = False,
) -> bool:
    """Ensure local Ollama is running, spawning `ollama serve` cleanly if unreachable."""
    global _ollama_proc
    ollama_url = _normalize_ollama_url(ollama_host)
    if not skip_initial_probe and _is_ollama_reachable(ollama_url, timeout=1.0):
        return True
    if not _is_local_ollama_host(ollama_url):
        return False
    if os.environ.get("NETSAGE_AUTO_START_OLLAMA", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False

    with _ollama_lock:
        if _is_ollama_reachable(ollama_url, timeout=1.0):
            return True
        if _ollama_proc is None or _ollama_proc.poll() is not None:
            exe = _find_ollama_executable()
            if not exe:
                print("Ollama auto-start skipped: ollama executable not found.", flush=True)
                return False

            creationflags = 0
            if os.name == "nt":
                # Keep console hidden and isolate group from parent Ctrl+C; cannot pair with DETACHED_PROCESS.
                creationflags = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )

            stderr_fh = None
            try:
                try:
                    stderr_fh = open(OLLAMA_ERR_LOG_FILE, "ab")
                except OSError:
                    stderr_fh = subprocess.DEVNULL

                _ollama_proc = subprocess.Popen(
                    [exe, "serve"],
                    env=_build_ollama_env(ollama_url),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_fh,
                    creationflags=creationflags,
                    close_fds=True,
                )
                print(
                    f"Auto-starting local Ollama server via {exe} serve (pid={_ollama_proc.pid})...",
                    flush=True,
                )
            except Exception as exc:
                print(f"Failed to start local Ollama server: {exc}", flush=True)
                return False
            finally:
                if stderr_fh not in (None, subprocess.DEVNULL):
                    try:
                        stderr_fh.close()
                    except Exception:
                        pass

    if not wait:
        return False

    deadline = time.monotonic() + max(timeout, 0.5)
    while time.monotonic() < deadline:
        time.sleep(0.4)
        if _is_ollama_reachable(ollama_url, timeout=1.0):
            print(f"Local Ollama server is ready at {ollama_url}.", flush=True)
            return True
        proc = _ollama_proc
        if proc is not None and proc.poll() is not None:
            # One final probe in case another instance already claimed the port.
            if _is_ollama_reachable(ollama_url, timeout=1.0):
                return True
            print(f"Local Ollama server exited early (code={proc.returncode}, see ollama.err.log).", flush=True)
            return False

    return _is_ollama_reachable(ollama_url, timeout=1.0)


def _prewarm_ollama_model(ollama_host: Optional[str] = None):
    """Quietly warm the default SLM into GPU/RAM once Ollama is responsive."""
    ollama_url = _normalize_ollama_url(ollama_host)
    try:
        url = f"{ollama_url}/api/generate"
        payload = {
            "model": DEFAULT_OLLAMA_MODEL,
            "prompt": "",
            "stream": False,
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": {
                "num_predict": 1,
                "num_ctx": DEFAULT_OLLAMA_NUM_CTX,
                "num_thread": get_optimal_threads(),
            },
        }
        resp = requests.post(url, json=payload, timeout=30.0)
        resp.raise_for_status()
        print("Ollama model pre-warmed into RAM (background pre-warm complete).", flush=True)
    except Exception as exc:
        print(f"Ollama pre-warm notice: {exc}", flush=True)


def _startup_ollama_and_prewarm():
    """Start Ollama if needed and pre-warm the default model without blocking API boot."""
    if ensure_ollama_running(wait=True, timeout=20.0):
        _prewarm_ollama_model()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize telemetry DB and ensure local Ollama is started on server boot."""
    init_db()
    threading.Thread(target=_startup_ollama_and_prewarm, daemon=True).start()
    yield


app = FastAPI(title="NetSage AI Copilot API", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(GZipMiddleware, minimum_size=500)


class TopologyRequest(BaseModel):
    cli_text: str


MAX_UPLOAD_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MiB safety cap per uploaded screenshot


def _prepare_multimodal_inputs(
    images: Optional[List[str]],
    model_name: str,
    ollama_host: str,
) -> tuple[List[str], str, str]:
    """Route base64 images either natively to vision-capable Ollama models or via Tesseract OCR fallback.

    Returns:
        (vision_images, ocr_fallback_text, vision_mode)
        where vision_mode is one of: 'none', 'native_vision', 'ocr_fallback'.
    """
    normalized = normalize_base64_images(images)
    if not normalized:
        return [], "", "none"

    valid_b64: List[str] = []
    decoded_blobs: List[bytes] = []
    for b64_str in normalized:
        try:
            raw = base64.b64decode(b64_str, validate=True)
        except Exception:
            continue
        if not raw or len(raw) > MAX_UPLOAD_IMAGE_BYTES:
            continue
        valid_b64.append(b64_str)
        decoded_blobs.append(raw)

    if not valid_b64:
        return [], "", "none"

    if is_vision_capable_model(model_name, ollama_host=ollama_host, probe_ollama=True):
        return valid_b64, "", "native_vision"

    # Graceful OCR fallback for text-only SLMs (e.g. netsage-ai:4b / qwen2.5-coder:3b)
    ocr_chunks: List[str] = []
    for raw in decoded_blobs:
        extracted = extract_text_from_image(raw)
        if extracted and not extracted.startswith("ERROR:"):
            ocr_chunks.append(extracted.strip())
    return [], "\n\n".join(ocr_chunks), "ocr_fallback"


@app.post("/api/ocr")
async def ocr_upload(file: UploadFile = File(...)):
    """Extract text via OCR and return base64 payload so vision models can also inspect the screenshot natively."""
    contents = await file.read()
    if not contents:
        return {"success": False, "text": "ERROR: Uploaded image is empty."}
    if len(contents) > MAX_UPLOAD_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded image exceeds 10 MB limit.")
    image_b64 = base64.b64encode(contents).decode("ascii")
    mime_type = file.content_type or "image/png"
    text = extract_text_from_image(contents)
    if text.startswith("ERROR:"):
        return {"success": False, "text": text, "image_base64": image_b64, "mime_type": mime_type}
    return {"success": True, "text": text, "image_base64": image_b64, "mime_type": mime_type}

@app.post("/api/topology/discover")
async def discover_topology(req: TopologyRequest):
    """
    Discover and structure network topology from active CLI buffer or CDP output.
    Note: Direct PTMP IPC Socket integration is designated for Future Scope / Roadmap.
    """
    from checker import parse_cdp_neighbors
    if req.cli_text:
        # 1. Check for CDP neighbor output
        topology = parse_cdp_neighbors(req.cli_text)
        if topology:
            return {"topology": topology, "status": "success"}
            
        # 2. Check for OCR extracted topology headers
        if "# === DISCOVERED TOPOLOGY MAP ===" in req.cli_text or "Routers:" in req.cli_text:
            return {"topology": req.cli_text.strip(), "status": "success"}
            
    return {
        "topology": "",
        "status": "no_data",
        "message": "No CDP output found in terminal buffer. Paste 'show cdp neighbors' or a screenshot via Ctrl+V."
    }


class TopologyMutationRequest(BaseModel):
    action: str
    id: Optional[str] = None
    device_id: Optional[str] = None
    type: Optional[str] = None
    device_type: Optional[str] = None
    ip: Optional[str] = None
    vlan: Optional[Any] = None
    gw: Optional[str] = None
    default_gateway: Optional[str] = None
    label: Optional[str] = None
    new_id: Optional[str] = None
    source: Optional[str] = None
    target: Optional[str] = None
    dev_a: Optional[str] = None
    dev_b: Optional[str] = None
    intf_a: Optional[str] = None
    intf_b: Optional[str] = None
    status: Optional[str] = None
    is_trunk: Optional[bool] = None
    native_vlan: Optional[int] = None
    allowed_vlans: Optional[List[int]] = None
    building: Optional[str] = None
    floor: Optional[str] = None
    tier: Optional[str] = None
    vendor: Optional[str] = None
    model: Optional[str] = None
    scenario: Optional[str] = None
    cli_text: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    nodes: Optional[List[Dict[str, Any]]] = None
    links: Optional[List[Dict[str, Any]]] = None
    layout: Optional[str] = "hierarchical"


class TopologyExportRequest(BaseModel):
    image_base64: Optional[str] = None
    dot: Optional[str] = None
    filename: Optional[str] = None


class PacketWalkRequest(BaseModel):
    src: str
    dst: str
    protocol: str = "tcp"
    dst_port: int = 80


class PreChangeDiffRequest(BaseModel):
    fix_steps: Optional[List[str]] = None
    cli_commands: Optional[List[str]] = None
    commit: bool = False
    protocol: str = "tcp"
    dst_port: int = 80
    target_device: Optional[str] = None


class CampusPresetRequest(BaseModel):
    scenario: str = "trunk_pruned"


class ActiveCampusSliceRequest(BaseModel):
    src_host: Optional[str] = None
    dst_host: Optional[str] = None
    protocol: str = "tcp"
    dst_port: int = 80
    max_cone_devices: int = 4
    include_rag: bool = True
    symptom: str = ""
    vendor: Optional[str] = None
    symptom_device: Optional[str] = None
    symptom_text: Optional[str] = None


class TopologyImportCliRequest(BaseModel):
    cli_text: str


def _build_topology_response(mutation_result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Serialize current Digital Twin + optional Campus metadata consistently for React Flow."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta, _topology_source
    health = _active_topology.analyze_health()
    payload: Dict[str, Any] = {
        "status": "success",
        "react_flow": _active_topology.to_react_flow(),
        "dot": _active_topology.to_dot(),
        "reachability_l2": health["reachability_l2"],
        "has_mismatch": health["has_mismatch"],
        "fault_label": health["fault_label"],
        "anomalies": health["anomalies"],
        "is_campus": _active_campus is not None,
        "campus_scenario": _active_campus_scenario,
        "campus_summary": _active_campus.get_hierarchy_summary() if _active_campus else None,
        "campus_meta": _active_campus_meta or None,
        "topology_source": _topology_source,
        "topology_title": _topology_title,
        "active_packet_walk": _active_packet_walk,
        "active_fault_cone": _active_fault_cone,
    }
    if mutation_result is not None:
        payload["mutation_result"] = mutation_result
    return payload


def _load_campus_preset_internal(scenario: str = "trunk_pruned") -> Dict[str, Any]:
    """Instantiate a 21-device 3-Building x 4-Floor campus twin and compute campus coordinates."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta, _topology_source, _topology_title
    bundle = build_demo_campus_scenario(scenario=scenario)
    campus = build_campus_from_bundle(bundle)
    pos_map = calculate_relative_distances(campus.graph.graph, layout="campus")
    for nid, pos in pos_map.items():
        if campus.graph.graph.has_node(nid):
            campus.graph.graph.nodes[nid]["x"] = pos["x"]
            campus.graph.graph.nodes[nid]["y"] = pos["y"]
    _active_campus = campus
    _active_topology = campus.graph
    _active_campus_scenario = bundle["scenario"]
    _active_campus_meta = bundle["meta"]
    _topology_source = "campus_preset"
    scenario_label = str(bundle["scenario"]).replace("_", " ").title()
    _topology_title = f"Campus Network · {scenario_label}"
    return {
        "status": "success",
        "message": f"Loaded 21-device 3-Building Campus Twin: {bundle['meta']['title']}",
    }


@app.get("/api/topology/current")
def get_current_topology():
    """Return active digital twin topology in React Flow JSON and Graphviz DOT formats."""
    return _build_topology_response()


@app.post("/api/topology/mutate")
def mutate_topology(req: TopologyMutationRequest):
    """Apply dynamic AI mutation to active digital twin topology."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta, _topology_source, _topology_title
    act = (req.action or "").strip().upper()
    if act == "LOAD_CAMPUS_PRESET":
        result = _load_campus_preset_internal(req.scenario or "trunk_pruned")
        return _build_topology_response(mutation_result=result)
    if act == "IMPORT_CLI":
        parsed_g = parse_topology_text_to_graph(req.cli_text or "")
        dev_count = sum(1 for _, d in parsed_g.graph.nodes(data=True) if d.get("node_type") == "device")
        if dev_count == 0:
            return {"status": "error", "message": "No devices or links detected in pasted CLI/CDP text."}
        pos_map = calculate_relative_distances(parsed_g.graph, layout="hierarchical")
        for nid, pos in pos_map.items():
            if parsed_g.graph.has_node(nid):
                parsed_g.graph.nodes[nid]["x"] = pos["x"]
                parsed_g.graph.nodes[nid]["y"] = pos["y"]
        _active_topology = parsed_g
        _active_campus = None
        _active_campus_scenario = None
        _active_campus_meta = {}
        _topology_source = "imported"
        _topology_title = "Imported CLI Topology"
        return _build_topology_response(mutation_result={"status": "success", "message": f"Materialized {dev_count} devices from CLI/CDP output."})

    if act in {"BUILD_TOPOLOGY", "RESET"}:
        _active_campus = None
        _active_campus_scenario = None
        _active_campus_meta = {}
        _topology_source = "baseline"
        _topology_title = "Enterprise Baseline" if act == "RESET" else "Custom Topology"

    if act == "AUTO_LAYOUT" and _active_campus is not None and (not req.layout or req.layout == "hierarchical"):
        payload_dict = req.dict(exclude_none=True)
        payload_dict["layout"] = "campus"
        result = _active_topology.apply_mutation(payload_dict)
    else:
        result = _active_topology.apply_mutation(req.dict(exclude_none=True))
    return _build_topology_response(mutation_result=result)


@app.post("/api/topology/campus/load")
def load_campus_preset(req: CampusPresetRequest):
    """Load a 21-device 3-Building x 4-Floor enterprise campus preset into the active Digital Twin."""
    result = _load_campus_preset_internal(req.scenario)
    return _build_topology_response(mutation_result=result)


@app.post("/api/topology/campus/slice")
def slice_active_campus(req: ActiveCampusSliceRequest):
    """Run deterministic Fault-Cone Slicing + zero-VRAM Offline RAG on the active Digital Twin."""
    global _active_topology, _active_campus, _active_campus_meta, _active_fault_cone
    campus_obj = _active_campus if _active_campus is not None else campus_from_property_graph(_active_topology)
    if (req.symptom_device or req.symptom_text) and not (req.src_host and req.dst_host):
        from twin_tools import _pick_hosts
        _ps, _pd, _sd = _pick_hosts(_active_topology, req.symptom_device, req.symptom_text or req.symptom or "")
        req.src_host = req.src_host or _ps
        req.dst_host = req.dst_host or _pd
    src_h = req.src_host or (_active_campus_meta.get("src_host") if _active_campus_meta else None)
    dst_h = req.dst_host or (_active_campus_meta.get("dst_host") if _active_campus_meta else None)

    if not src_h or not dst_h:
        hosts = [
            n for n, d in campus_obj.graph.graph.nodes(data=True)
            if d.get("node_type") == "device" and str(d.get("device_type", "")).lower() in ("host", "pc", "server")
        ]
        if len(hosts) >= 2:
            src_h = src_h or hosts[0]
            dst_h = dst_h or hosts[-1]

    cone = extract_fault_cone(
        campus_obj,
        src_host=src_h,
        dst_host=dst_h,
        protocol=req.protocol,
        dst_port=req.dst_port,
        max_cone_devices=req.max_cone_devices,
    )
    rag_hits: List[Dict[str, Any]] = []
    if req.include_rag:
        symptom_str = req.symptom or req.symptom_text or (_active_campus_meta.get("symptom", "") if _active_campus_meta else "")
        findings_str = " ".join(str(f.get("description", "")) for f in (cone.get("cone_findings") or [])[:4])
        rag_query = f"{symptom_str} {findings_str}".strip() or cone.get("cone_show_outputs", "")[:400]
        if rag_query:
            rag_res = get_rag_engine().search(rag_query, vendor=req.vendor, top_k=3)
            rag_hits = rag_res.get("results") or []

    cone["cone_device_ids"] = list(cone.get("cone_devices") or [])
    cone["rag_references"] = rag_hits
    cone["recommended_fix_steps"] = list(_active_campus_meta.get("suggested_fix_steps", [])) if _active_campus_meta else []
    cone["target_device"] = _active_campus_meta.get("target_device") if _active_campus_meta else cone.get("drop_device")
    cone["status"] = "success"
    _active_fault_cone = cone
    return cone


@app.post("/api/topology/clear")
def clear_topology():
    """Reset the Studio canvas to an empty custom twin."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta
    global _active_packet_walk, _active_fault_cone, _topology_source, _topology_title
    _active_topology = NetworkPropertyGraph()
    _active_campus = None
    _active_campus_scenario = None
    _active_campus_meta = {}
    _active_packet_walk = None
    _active_fault_cone = None
    _topology_source = "custom"
    _topology_title = "Blank Canvas"
    return _build_topology_response()


@app.get("/api/topology/snapshot/export")
def export_topology_snapshot():
    """Serialize the live twin to a portable JSON snapshot (layout preserved)."""
    from twin_tools import _links
    g = _active_topology
    nodes: List[Dict[str, Any]] = []
    for nid, d in g.graph.nodes(data=True):
        if d.get("node_type") != "device":
            continue
        nodes.append({
            "id": nid, "type": d.get("device_type"), "x": d.get("x"), "y": d.get("y"),
            "ip": d.get("ip"), "vlan": d.get("vlan"), "building": d.get("building"),
            "floor": d.get("floor"), "tier": d.get("tier"), "vendor": d.get("vendor"),
            "model": d.get("model"), "status": d.get("status", "up"),
            "gw": d.get("default_gateway") or d.get("gw"), "label": d.get("label"),
        })
    return {"title": _topology_title, "topology_source": _topology_source, "nodes": nodes, "links": _links(g)}


class TopologySnapshotImport(BaseModel):
    title: Optional[str] = None
    topology_source: Optional[str] = None
    layout: Optional[str] = None
    nodes: List[Dict[str, Any]]
    links: List[Dict[str, Any]] = []


@app.post("/api/topology/snapshot/import")
def import_topology_snapshot(req: TopologySnapshotImport):
    """Rebuild the live twin from a snapshot (preserving x/y when provided)."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta
    global _active_packet_walk, _active_fault_cone, _topology_source, _topology_title
    from twin_tools import normalize_topology_spec
    clean_nodes = [{k: v for k, v in n.items() if v is not None} for n in req.nodes]
    try:
        spec = normalize_topology_spec(clean_nodes, req.links, req.layout)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid snapshot: {exc}")
    g = NetworkPropertyGraph()
    res = g.apply_mutation({"action": "BUILD_TOPOLOGY", "nodes": spec["nodes"], "links": spec["links"], "layout": spec["layout"]})
    if res.get("status") != "success":
        raise HTTPException(status_code=400, detail=res.get("message", "snapshot import failed"))
    for nd in spec["nodes"]:
        nid = nd["id"]
        if not g.graph.has_node(nid):
            continue
        for key in ("label", "status", "vlan"):
            if nd.get(key) is not None:
                g.graph.nodes[nid][key] = nd[key]
    for lk in spec["links"]:
        if str(lk.get("status", "up")).lower() == "down":
            g.apply_mutation({"action": "SET_LINK_STATUS", "source": lk["source"], "target": lk["target"], "status": "down"})
    pos = calculate_relative_distances(g.graph, layout=spec["layout"])
    given = {n.get("id"): n for n in req.nodes}
    for nid, p in pos.items():
        if not g.graph.has_node(nid):
            continue
        gn = given.get(nid) or {}
        if gn.get("x") is not None and gn.get("y") is not None:
            g.graph.nodes[nid]["x"], g.graph.nodes[nid]["y"] = gn["x"], gn["y"]
        else:
            g.graph.nodes[nid]["x"], g.graph.nodes[nid]["y"] = p["x"], p["y"]
    _active_topology = g
    if any(n.get("building") for n in spec["nodes"]):
        _active_campus = campus_from_property_graph(g)
        _active_campus_scenario = "imported_snapshot"
        _active_campus_meta = {"title": req.title or "Imported Topology"}
    else:
        _active_campus = None
        _active_campus_scenario = None
        _active_campus_meta = {}
    _active_packet_walk = None
    _active_fault_cone = None
    _topology_source = req.topology_source or "imported"
    _topology_title = req.title or "Imported Topology"
    return _build_topology_response(mutation_result={"status": "success", "message": f"Imported {len(spec['nodes'])} devices"})


@app.post("/api/topology/import-cli")
def import_topology_from_cli(req: TopologyImportCliRequest):
    """Materialize a live Digital Twin topology directly from pasted Cisco CDP/running-config text."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta, _topology_source, _topology_title
    parsed_g = parse_topology_text_to_graph(req.cli_text or "")
    dev_count = sum(1 for _, d in parsed_g.graph.nodes(data=True) if d.get("node_type") == "device")
    if dev_count == 0:
        raise HTTPException(
            status_code=400,
            detail="No recognizable devices or links found. Paste 'show cdp neighbors', 'hostname/interface' blocks, or 'SW1 (Gi0/1) <--- Trunk ---> (Gi0/1) SW2'.",
        )
    pos_map = calculate_relative_distances(parsed_g.graph, layout="hierarchical")
    for nid, pos in pos_map.items():
        if parsed_g.graph.has_node(nid):
            parsed_g.graph.nodes[nid]["x"] = pos["x"]
            parsed_g.graph.nodes[nid]["y"] = pos["y"]
    _active_topology = parsed_g
    _active_campus = None
    _active_campus_scenario = None
    _active_campus_meta = {}
    _topology_source = "imported"
    _topology_title = "Imported CLI Topology"
    return _build_topology_response(
        mutation_result={"status": "success", "message": f"Imported {dev_count} devices from pasted CLI/CDP output."}
    )


@app.post("/api/topology/export")
def export_topology(req: TopologyExportRequest):
    """Export network topology diagram directly to D:\\downloads\\ as vector PNG or DOT."""
    import base64
    export_dir = Path("D:/downloads")
    export_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    def _get_safe_filename(raw_fn: Optional[str], default_ext: str) -> str:
        fallback = f"netsage_topology_{timestamp}.{default_ext}"
        if not raw_fn:
            return fallback
        safe_name = Path(raw_fn).name
        if not safe_name or safe_name in {".", ".."}:
            return fallback
        target_path = (export_dir / safe_name).resolve()
        if target_path.parent != export_dir.resolve():
            raise HTTPException(status_code=400, detail="Invalid filename path traversal")
        return safe_name
    
    if req.image_base64:
        b64_str = req.image_base64
        if "base64," in b64_str:
            b64_str = b64_str.split("base64,")[1]
        img_bytes = base64.b64decode(b64_str)
        fname = _get_safe_filename(req.filename, "png")
        out_path = export_dir / fname
        out_path.write_bytes(img_bytes)
        return {"status": "success", "file_path": str(out_path), "filename": fname}
        
    elif req.dot or _active_topology:
        dot_content = req.dot or _active_topology.to_dot()
        fname = _get_safe_filename(req.filename, "dot")
        out_path = export_dir / fname
        out_path.write_text(dot_content, encoding="utf-8")
        return {"status": "success", "file_path": str(out_path), "filename": fname}
        
    return {"status": "error", "message": "No export data provided"}


@app.post("/api/topology/packet-walk")
def run_packet_walk(req: PacketWalkRequest):
    """Simulate 4-stage hop-by-hop packet walk across the active Digital Twin topology."""
    global _active_topology, _active_packet_walk
    walk_res = _active_topology.simulate_packet_walk(
        src_node=req.src,
        dst_node=req.dst,
        protocol=req.protocol,
        dst_port=req.dst_port,
    )
    matrix = _active_topology.compute_reachability_matrix(
        protocol=req.protocol,
        dst_port=req.dst_port,
    )
    _walk = dict(walk_res)
    _walk.setdefault("src", req.src)
    _walk.setdefault("dst", req.dst)
    _walk.setdefault("protocol", req.protocol)
    _walk.setdefault("dst_port", req.dst_port)
    _active_packet_walk = _walk
    return {
        "status": "success",
        **walk_res,
        "reachability_matrix": matrix,
    }


@app.post("/api/topology/pre-change-diff")
def run_pre_change_diff(req: PreChangeDiffRequest):
    """Evaluate staged CLI remediation impact on a cloned twin, optionally committing if zero-regression."""
    global _active_topology
    steps = list(req.fix_steps or req.cli_commands or [])
    if not steps:
        raise HTTPException(status_code=422, detail="fix_steps (or cli_commands) required")
    impact = _active_topology.evaluate_staged_cli_impact(
        fix_steps=steps,
        protocol=req.protocol,
        dst_port=req.dst_port,
        target_device=req.target_device,
    )
    committed = False
    if req.commit and impact["safe_to_commit"]:
        resolved_target = _active_topology._resolve_node_id(req.target_device) if req.target_device else None
        _active_topology.apply_cli_commands(steps, target_device=resolved_target)
        committed = True

    resp = _build_topology_response()
    resp["status"] = "success" if (not req.commit or committed) else "blocked"
    resp["committed"] = committed
    resp["impact_diff"] = impact
    return resp


def load_prompt_template() -> str:
    if not PROMPT_FILE.exists():
        return "Diagnose case: {{case_id}} {{show_outputs}}"
    return PROMPT_FILE.read_text(encoding="utf-8")


# --- Request/Response Models ---
class DiagnoseRequest(BaseModel):
    case_id: str
    symptom: str
    topology_note: Optional[str] = ""
    show_outputs: Optional[str] = ""
    osi_layer: Optional[str] = "Network"
    severity: Optional[str] = "Medium"
    concept_tag: Optional[str] = "manual"
    model_name: Optional[str] = DEFAULT_OLLAMA_MODEL
    ollama_host: Optional[str] = "http://127.0.0.1:11434"
    images: Optional[List[str]] = None


class ReviewRequest(BaseModel):
    case_id: str
    osi_layer: str
    severity: str
    concept_tag: str
    model_used: str
    is_simulated: bool
    decision: str
    failure_category: str
    root_cause: str
    fix_steps: str
    rule_agreement: bool
    engineer_notes: str
    telemetry: Dict[str, Any] = {}


# --- REST API Endpoints ---


@app.get("/api/health")
def health_check():
    """Lightweight liveness check for launcher polling without probing Ollama."""
    return {"status": "ok"}


@app.get("/api/models")
def get_available_models():
    """Return list of locally installed Ollama models."""
    ollama_url = _normalize_ollama_url(None)
    try:
        r = requests.get(f"{ollama_url}/api/tags", timeout=2.0)
        if r.status_code == 200:
            models = [m.get("name") for m in r.json().get("models", [])]
            if DEFAULT_OLLAMA_MODEL in models:
                active = DEFAULT_OLLAMA_MODEL
            elif "qwen2.5-coder:3b" in models:
                active = "qwen2.5-coder:3b"
            else:
                active = models[0] if models else "mock-slm"
            vision_models = [
                m for m in models
                if m and is_vision_capable_model(m, ollama_host=ollama_url, probe_ollama=True)
            ]
            return {"online": True, "models": models, "active": active, "vision_models": vision_models}
    except Exception:
        pass
    ensure_ollama_running(ollama_url, wait=False, skip_initial_probe=True)
    return {
        "online": False,
        "models": [f"{DEFAULT_OLLAMA_MODEL} (offline fallback)"],
        "active": DEFAULT_OLLAMA_MODEL,
        "vision_models": [DEFAULT_OLLAMA_MODEL] if is_vision_capable_model(DEFAULT_OLLAMA_MODEL) else [],
    }


@app.get("/api/cases")
def get_cases():
    """Return list of 30 standard practice cases."""
    if not CASES_FILE.exists():
        return []
    df = pd.read_csv(CASES_FILE)
    return df.to_dict(orient="records")


@app.get("/api/live")
def get_live_cli():
    """Return current contents of live Packet Tracer CLI buffer."""
    if not LIVE_INPUT_FILE.exists():
        return {
            "exists": False,
            "content": "",
            "mtime": None,
            "age_sec": 99999,
            "is_fresh": False,
        }

    st_stat = LIVE_INPUT_FILE.stat()
    mtime = datetime.datetime.fromtimestamp(st_stat.st_mtime)
    age_sec = (datetime.datetime.now() - mtime).total_seconds()
    try:
        content = LIVE_INPUT_FILE.read_text(encoding="utf-8").strip()
        is_fresh = age_sec < 180 and len(content) > 10
        return {
            "exists": True,
            "content": content,
            "mtime": mtime.strftime("%H:%M:%S"),
            "age_sec": round(age_sec, 1),
            "is_fresh": is_fresh,
        }
    except Exception as e:
        return {
            "exists": False,
            "content": "",
            "mtime": None,
            "age_sec": 99999,
            "is_fresh": False,
            "error": str(e),
        }


@app.post("/api/diagnose")
def run_diagnosis(req: DiagnoseRequest):
    """Run deterministic rule engine + local SLM diagnosis (text or native vision) + Formal Constraint Guard (with CEGIS repair)."""
    t0 = time.perf_counter()
    target_ollama_host = _normalize_ollama_url(req.ollama_host)
    active_model = req.model_name or DEFAULT_OLLAMA_MODEL
    ensure_ollama_running(target_ollama_host, wait=True, timeout=15.0)

    # 0. Multimodal routing: native vision for Gemma-4/vision models, OCR fallback for text-only SLMs
    vision_images, ocr_text, vision_mode = _prepare_multimodal_inputs(
        req.images,
        model_name=active_model,
        ollama_host=target_ollama_host,
    )

    show_outputs = req.show_outputs or ""
    if ocr_text:
        show_outputs = f"{show_outputs}\n\n[SCREENSHOT OCR TRANSCRIPT]\n{ocr_text}".strip()

    # 1. Deterministic rules
    findings = run_all_checks(show_outputs)
    
    # 2. Extract relevant context (Phase 2 optimization)
    filtered_context = extract_relevant_context(show_outputs, findings)
    if vision_images and not filtered_context.strip():
        filtered_context = (
            "[Multimodal Packet Tracer screenshot attached â€” inspect the image directly "
            "for topology links, interface states, and CLI diagnostic output.]"
        )
    
    # 3. Local SLM reasoning
    prompt_template = load_prompt_template()
    case_data = {
        "case_id": req.case_id,
        "symptom": req.symptom,
        "topology_note": req.topology_note or "",
        "show_outputs": filtered_context,
        "osi_layer": req.osi_layer or "Network",
        "severity": req.severity or "Medium",
        "concept_tag": req.concept_tag or "general",
    }

    print(
        f"[DIAGNOSE] case={req.case_id} | deterministic_findings={len(findings)} | model={active_model} | vision={vision_mode}",
        flush=True,
    )

    diagnosis = query_local_slm(
        prompt_template=prompt_template,
        case_data=case_data,
        model_name=active_model,
        ollama_host=target_ollama_host,
        deterministic_findings=findings,
        allow_simulation_fallback=True,
        images=vision_images or None,
    )
    diagnosis["fix_steps"] = _normalize_fix_steps(diagnosis.get("fix_steps", []))

    # 4. Formal Remediation Constraint Guard & CEGIS Counterexample-Guided Self-Repair
    existing_subnets = [
        d.get("cidr") for _, d in _active_topology.graph.nodes(data=True)
        if d.get("node_type") == "subnet" and d.get("cidr")
    ] if _active_topology else []

    verification = RemediationConstraintGuard.verify_remediation_bundle(
        diagnosis.get("fix_steps", []),
        existing_subnets=existing_subnets,
    )
    verification["repair_attempted"] = False

    if _active_topology:
        impact_diff = _active_topology.evaluate_staged_cli_impact(diagnosis.get("fix_steps", []))
        verification["impact_diff"] = impact_diff
        verification["zero_collateral_regression"] = impact_diff["zero_collateral_regression"]
        if not impact_diff["zero_collateral_regression"]:
            regressed_flows = ", ".join(
                f.get("flow_id", f"{f.get('src')}->{f.get('dst')}") for f in impact_diff.get("regressed_flows", [])
            )
            verification["violations"].append(
                f"Collateral Regression: Proposed remediation breaks existing healthy flow(s): {regressed_flows}"
            )
            verification["verified"] = False

    if not verification["verified"] and diagnosis.get("fix_steps"):
        verification["repair_attempted"] = True
        counterexample = "; ".join(verification["violations"])
        print(f"[DIAGNOSE] CEGIS self-repair triggered: {counterexample}", flush=True)
        repair_case = dict(case_data)
        repair_case["show_outputs"] = (
            f"{filtered_context}\n\n[CONSTRAINT GUARD COUNTEREXAMPLE - FIX THESE VIOLATIONS]:\n{counterexample}"
        )
        repaired = query_local_slm(
            prompt_template=prompt_template,
            case_data=repair_case,
            model_name=active_model,
            ollama_host=target_ollama_host,
            deterministic_findings=findings,
            allow_simulation_fallback=True,
            images=vision_images or None,
        )
        repaired["fix_steps"] = _normalize_fix_steps(repaired.get("fix_steps", []))
        re_verify = RemediationConstraintGuard.verify_remediation_bundle(
            repaired.get("fix_steps", []),
            existing_subnets=existing_subnets,
        )
        if _active_topology:
            re_impact_diff = _active_topology.evaluate_staged_cli_impact(repaired.get("fix_steps", []))
            re_verify["impact_diff"] = re_impact_diff
            re_verify["zero_collateral_regression"] = re_impact_diff["zero_collateral_regression"]
            if not re_impact_diff["zero_collateral_regression"]:
                regressed_flows = ", ".join(
                    f.get("flow_id", f"{f.get('src')}->{f.get('dst')}") for f in re_impact_diff.get("regressed_flows", [])
                )
                re_verify["violations"].append(
                    f"Collateral Regression: Proposed remediation breaks existing healthy flow(s): {regressed_flows}"
                )
                re_verify["verified"] = False
        re_verify["repair_attempted"] = True
        if re_verify["verified"] or len(re_verify["violations"]) < len(verification["violations"]):
            diagnosis = repaired
            verification = re_verify

    latency_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"[DIAGNOSE] completed case={req.case_id} in {latency_ms:.0f}ms | simulated={diagnosis.get('_is_simulated', False)} | verified={verification.get('verified')}",
        flush=True,
    )
    try:
        log_diagnostic_run(
            case_id=req.case_id,
            osi_layer=diagnosis.get("osi_layer", req.osi_layer or "Network"),
            severity=req.severity or "Medium",
            model_used=active_model,
            latency_ms=latency_ms,
            verified_pass=verification["verified"],
            findings=findings,
            suggested_commands="\n".join(diagnosis.get("fix_steps", [])),
        )
    except Exception:
        pass

    return {
        "case_id": req.case_id,
        "vision_mode": vision_mode,
        "deterministic_findings": findings,
        "diagnosis": diagnosis,
        "verification": verification,
    }


@app.post("/api/diagnose/image")
async def run_diagnosis_from_image(
    file: UploadFile = File(...),
    case_id: str = Form("VISION-PT-SESSION"),
    symptom: str = Form("Analyze attached Packet Tracer screenshot for network anomalies."),
    topology_note: str = Form(""),
    show_outputs: str = Form(""),
    osi_layer: str = Form("Network"),
    severity: str = Form("Medium"),
    concept_tag: str = Form("vision"),
    model_name: str = Form(DEFAULT_OLLAMA_MODEL),
    ollama_host: str = Form(DEFAULT_OLLAMA_HOST),
):
    """Direct multipart screenshot upload endpoint for multimodal vision diagnosis (with automatic OCR fallback)."""
    if file.content_type and not file.content_type.lower().startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Expected image upload, got '{file.content_type}'.")
    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")
    if len(contents) > MAX_UPLOAD_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded image exceeds 10 MB limit.")

    b64_image = base64.b64encode(contents).decode("ascii")
    diag_req = DiagnoseRequest(
        case_id=case_id,
        symptom=symptom,
        topology_note=topology_note,
        show_outputs=show_outputs,
        osi_layer=osi_layer,
        severity=severity,
        concept_tag=concept_tag,
        model_name=model_name,
        ollama_host=ollama_host,
        images=[b64_image],
    )
    return await run_in_threadpool(run_diagnosis, diag_req)


@app.post("/api/diagnose/stream")
def run_diagnosis_stream(req: DiagnoseRequest):
    """Stream diagnosis tokens via SSE (supports native multimodal images or OCR fallback)."""
    target_ollama_host = _normalize_ollama_url(req.ollama_host)
    active_model = req.model_name or DEFAULT_OLLAMA_MODEL
    ensure_ollama_running(target_ollama_host, wait=True, timeout=15.0)

    vision_images, ocr_text, vision_mode = _prepare_multimodal_inputs(
        req.images,
        model_name=active_model,
        ollama_host=target_ollama_host,
    )

    show_outputs = req.show_outputs or ""
    if ocr_text:
        show_outputs = f"{show_outputs}\n\n[SCREENSHOT OCR TRANSCRIPT]\n{ocr_text}".strip()
    
    # 1. Deterministic rules
    findings = run_all_checks(show_outputs)
    
    # 2. Extract relevant context
    filtered_context = extract_relevant_context(show_outputs, findings)
    if vision_images and not filtered_context.strip():
        filtered_context = (
            "[Multimodal Packet Tracer screenshot attached â€” inspect the image directly "
            "for topology links, interface states, and CLI diagnostic output.]"
        )
    
    # 3. Build Case Data
    prompt_template = load_prompt_template()
    case_data = {
        "case_id": req.case_id,
        "symptom": req.symptom,
        "topology_note": req.topology_note or "",
        "show_outputs": filtered_context,
        "osi_layer": req.osi_layer or "Network",
        "severity": req.severity or "Medium",
        "concept_tag": req.concept_tag or "general",
    }

    def generate_events():
        # First send the findings so the UI can update immediately
        yield f"data: {json.dumps({'type': 'findings', 'data': findings, 'vision_mode': vision_mode})}\n\n"

        # Then stream the LLM response
        token_stream = query_local_slm_stream(
            prompt_template=prompt_template,
            case_data=case_data,
            model_name=active_model,
            ollama_host=target_ollama_host,
            deterministic_findings=findings,
            images=vision_images or None,
        )
        
        for token in token_stream:
            # We wrap the token in our own JSON structure
            yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"
            
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(generate_events(), media_type="text/event-stream")



def detect_and_execute_topology_intent(
    user_msg: str, 
    active_topology: Any, 
    history: Optional[List[Dict[str, str]]] = None,
    context: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Detect if user is commanding a topological mutation or topology construction on the Digital Twin and execute it immediately."""
    if not active_topology:
        return None
    
    msg = user_msg.strip().lower()
    history_corpus = " ".join([h.get("content", "") for h in (history or [])[-6:]])
    full_text = f"{user_msg}\n{history_corpus}\n{context or ''}"
    full_lower = full_text.lower()
    
    mutation = None
    
    # 1. AUTO_HEAL / FIX VLAN MISMATCH / RESOLVE ANOMALY
    if (
        re.search(r"\b(fix|heal|resolve|sync|synchronize|repair|cure|correct)\b.*\b(vlan|mismatch|trunk|native|twin|topology|anomaly)\b", msg)
        or re.search(r"\b(auto[ -]?heal)\b", msg)
        or "fix native vlan mismatch in digital twin" in msg
        or "fix native vlan mismatch" in msg
        or "heal digital twin" in msg
        or "heal the network" in msg
    ):
        mutation = {"action": "AUTO_HEAL", "reason": "Synchronized trunk native VLANs to VLAN 1 across switches, resolving L2 transit drop."}

    # 2. SIMULATE_FAIL / BREAK TRUNK / LINK FAILURE
    elif (
        re.search(r"\b(simulate|inject|trigger|cause|break|cut|drop|fail)\b.*\b(fail|failure|break|drop|cut|down|anomaly|fault|outage)\b", msg)
        or re.search(r"\b(break|cut|shut\s*down)\b.*\b(trunk|link|cable|transit)\b", msg)
        or "simulate core trunk failure in digital twin" in msg
        or "simulate core trunk failure" in msg
    ):
        mutation = {"action": "SIMULATE_FAIL", "target": "trunk", "reason": "Injected link failure on core transit path between switches."}

    # 3. ADD_BACKUP_ROUTER (HSRP / R2 REDUNDANCY)
    elif (
        re.search(r"\b(add|deploy|create|introduce)\b.*\b(backup|redundant|standby|hsrp|r2|secondary)\b.*\b(router)?\b", msg)
        or "deploy redundant backup router r2 (hsrp)" in msg
        or "deploy redundant backup router r2" in msg
        or "add backup router r2" in msg
        or "add backup router" in msg
    ):
        mutation = {"action": "ADD_BACKUP_ROUTER", "reason": "Deployed redundant Cisco 4331 router R2-Backup with dual HSRP uplinks."}

    # 4. RESET TOPOLOGY
    elif (
        re.search(r"\b(reset|restore|revert|default)\b.*\b(topology|network|twin|baseline)\b", msg)
        or "reset digital twin" in msg
    ):
        mutation = {"action": "RESET", "reason": "Restored baseline enterprise 4-node topology."}

    # 4b. OPEN-ENDED BUILD PROMPTS are authored by the LLM (see /api/chat/stream), never by a baked-in template
    elif is_llm_topology_request(user_msg):
        mutation = None

    # 5. UNIVERSAL BUILD_TOPOLOGY / DIGITAL TWIN GENERATION
    elif (
        re.search(r"\b(build|create|design|setup|make|generate|draw|show|display|render|map|construct|synthesize)\b.*\b(topology|twin|network|star|hierarchical|layout|scenario)\b", msg)
        or re.search(r"\b(use|open|launch|see)\b.*\b(digital twin|twin|topology)\b", msg)
        or "digital twin tool" in msg
        or "digital twin output" in msg
        or ("digital twin" in msg and any(k in msg for k in ["tool", "for it", "show", "use", "make", "create", "generate"]))
        or "star configuration" in msg
        or "star topology" in msg
        or "build a dense neatly organized topology" in msg
        or "generate topology" in msg
        or "build topology" in msg
    ):
        # Determine scenario from full context
        # Scenario A: 3-Tier Enterprise Redundant Topology (R1 + SW1 + SW2 + 4 Hosts)
        if (("hsrp" in full_lower or "core layer" in full_lower or "r1" in full_lower) and ("sw1" in full_lower or "sw2" in full_lower or "distribution layer" in full_lower)):
            mutation = {
                "action": "BUILD_TOPOLOGY",
                "layout": "hierarchical",
                "nodes": [
                    {"id": "R1", "type": "Router", "ip": "192.168.0.1/30"},
                    {"id": "SW1", "type": "Switch", "ip": "192.168.0.5/30", "vlan": 10},
                    {"id": "SW2", "type": "Switch", "ip": "192.168.0.7/30", "vlan": 10},
                    {"id": "Host-A", "type": "Host", "ip": "192.168.0.9/30"},
                    {"id": "Host-B", "type": "Host", "ip": "192.168.0.11/30"},
                    {"id": "Host-C", "type": "Host", "ip": "192.168.0.13/30"},
                    {"id": "Host-D", "type": "Host", "ip": "192.168.0.15/30"},
                ],
                "links": [
                    {"source": "R1", "target": "SW1", "is_trunk": True, "native_vlan": 10},
                    {"source": "R1", "target": "SW2", "is_trunk": True, "native_vlan": 10},
                    {"source": "SW1", "target": "SW2", "is_trunk": True, "native_vlan": 10},
                    {"source": "SW1", "target": "Host-A", "is_trunk": False},
                    {"source": "SW1", "target": "Host-B", "is_trunk": False},
                    {"source": "SW2", "target": "Host-C", "is_trunk": False},
                    {"source": "SW2", "target": "Host-D", "is_trunk": False},
                ],
                "reason": "Constructed 3-tier enterprise hierarchical topology with Core Router R1, dual HSRP Distribution Switches SW1 & SW2, and 4 Access Hosts."
            }

        # Scenario B: Multi-Floor Campus (5 floors with management and data switches)
        elif (("floor" in full_lower and "50" in full_lower) or "sw1-fm" in full_lower or "sw1-dt" in full_lower or "5 floor" in full_lower):
            floor_nodes = [
                {"id": "Core-R1", "type": "Router", "ip": "192.168.1.1/24"},
                {"id": "SW-Core", "type": "Switch", "ip": "192.168.1.2/24"},
                {"id": "SW1-FM", "type": "Switch", "ip": "192.168.10.1/24"},
                {"id": "SW1-DT", "type": "Switch", "ip": "192.168.10.2/24"},
                {"id": "SW2-FM", "type": "Switch", "ip": "192.168.11.1/24"},
                {"id": "SW2-DT", "type": "Switch", "ip": "192.168.11.2/24"},
                {"id": "SW3-FM", "type": "Switch", "ip": "192.168.12.1/24"},
                {"id": "SW3-DT", "type": "Switch", "ip": "192.168.12.2/24"},
                {"id": "SW4-FM", "type": "Switch", "ip": "192.168.13.1/24"},
                {"id": "SW4-DT", "type": "Switch", "ip": "192.168.13.2/24"},
                {"id": "SW5-FM", "type": "Switch", "ip": "192.168.14.1/24"},
                {"id": "SW5-DT", "type": "Switch", "ip": "192.168.14.2/24"},
            ]
            floor_links = [
                {"source": "Core-R1", "target": "SW-Core", "is_trunk": True},
                {"source": "SW-Core", "target": "SW1-FM", "is_trunk": True},
                {"source": "SW-Core", "target": "SW1-DT", "is_trunk": True},
                {"source": "SW-Core", "target": "SW2-FM", "is_trunk": True},
                {"source": "SW-Core", "target": "SW2-DT", "is_trunk": True},
                {"source": "SW-Core", "target": "SW3-FM", "is_trunk": True},
                {"source": "SW-Core", "target": "SW3-DT", "is_trunk": True},
                {"source": "SW-Core", "target": "SW4-FM", "is_trunk": True},
                {"source": "SW-Core", "target": "SW4-DT", "is_trunk": True},
                {"source": "SW-Core", "target": "SW5-FM", "is_trunk": True},
                {"source": "SW-Core", "target": "SW5-DT", "is_trunk": True},
            ]
            mutation = {
                "action": "BUILD_TOPOLOGY",
                "layout": "hierarchical",
                "nodes": floor_nodes,
                "links": floor_links,
                "reason": "Constructed 5-floor enterprise building topology with Core Router, Core Distribution Switch, and dedicated Management + Data switch pairs per floor."
            }

        # Scenario C: Star Configuration (1 Switch + 4 Hosts or N hosts)
        elif ("star" in full_lower or "single core switch" in full_lower or ("switch" in full_lower and "hosts" in full_lower)):
            mutation = {
                "action": "BUILD_TOPOLOGY",
                "layout": "star",
                "nodes": [
                    {"id": "SW1", "type": "Switch", "ip": "192.168.10.1/24", "vlan": 10},
                    {"id": "Host-A", "type": "Host", "ip": "192.168.10.10/24"},
                    {"id": "Host-B", "type": "Host", "ip": "192.168.10.11/24"},
                    {"id": "Host-C", "type": "Host", "ip": "192.168.10.12/24"},
                    {"id": "Host-D", "type": "Host", "ip": "192.168.10.13/24"},
                ],
                "links": [
                    {"source": "SW1", "target": "Host-A", "is_trunk": False},
                    {"source": "SW1", "target": "Host-B", "is_trunk": False},
                    {"source": "SW1", "target": "Host-C", "is_trunk": False},
                    {"source": "SW1", "target": "Host-D", "is_trunk": False},
                ],
                "reason": "Constructed star configuration topology with central switch SW1 directly connected to 4 client workstations."
            }

        # Scenario D: Dynamic NL Synthesis from user's exact device/shape specification
        else:
            synthesized = synthesize_topology_from_prompt(full_text)
            if synthesized:
                mutation = synthesized
            else:
                # Default: 3-Tier Enterprise Hierarchical
                mutation = {
                    "action": "BUILD_TOPOLOGY",
                    "layout": "hierarchical",
                    "nodes": [
                        {"id": "R1", "type": "Router", "ip": "192.168.0.1/30"},
                        {"id": "SW1", "type": "Switch", "ip": "192.168.0.5/30", "vlan": 10},
                        {"id": "SW2", "type": "Switch", "ip": "192.168.0.7/30", "vlan": 10},
                        {"id": "Host-A", "type": "Host", "ip": "192.168.0.9/30"},
                        {"id": "Host-B", "type": "Host", "ip": "192.168.0.11/30"},
                    ],
                    "links": [
                        {"source": "R1", "target": "SW1", "is_trunk": True},
                        {"source": "R1", "target": "SW2", "is_trunk": True},
                        {"source": "SW1", "target": "SW2", "is_trunk": True},
                        {"source": "SW1", "target": "Host-A", "is_trunk": False},
                        {"source": "SW2", "target": "Host-B", "is_trunk": False},
                    ],
                    "reason": "Constructed standard enterprise hierarchical topology."
                }

    # 6. DYNAMIC DEVICE ADD (Routers, Switches, PCs, Servers, Clouds, APs, Firewalls)
    elif re.search(r"\b(add|create|deploy)\s+(router|switch|server|pc|host|cloud|wan|internet|ap|wireless|wifi|firewall|asa)\s+([a-zA-Z0-9_\-]+)", msg):
        m = re.search(r"\b(add|create|deploy)\s+(router|switch|server|pc|host|cloud|wan|internet|ap|wireless|wifi|firewall|asa)\s+([a-zA-Z0-9_\-]+)(?:\s+(?:with\s+)?ip\s+([0-9\./]+))?", msg)
        raw_type = m.group(2).lower()
        dtype_map = {
            "router": "Router", "switch": "Switch", "server": "Server", "pc": "Host", "host": "Host",
            "cloud": "Cloud", "wan": "Cloud", "internet": "Cloud",
            "ap": "AccessPoint", "wireless": "AccessPoint", "wifi": "AccessPoint",
            "firewall": "Firewall", "asa": "Firewall"
        }
        dev_type = dtype_map.get(raw_type, "Device")
        dev_id = m.group(3)
        dev_ip = m.group(4) if (m.lastindex and m.lastindex >= 4) else None
        mutation = {
            "action": "ADD_DEVICE",
            "id": dev_id,
            "type": dev_type,
            "ip": dev_ip,
            "reason": f"Added new {dev_type} {dev_id} to the digital twin."
        }

    # 7. DYNAMIC DEVICE REMOVE
    elif re.search(r"\b(remove|delete)\s+(?:device\s+|node\s+)?([a-zA-Z0-9_\-]+)", msg):
        m = re.search(r"\b(remove|delete)\s+(?:device\s+|node\s+)?([a-zA-Z0-9_\-]+)", msg)
        dev_id = m.group(2)
        mutation = {
            "action": "REMOVE_DEVICE",
            "id": dev_id,
            "reason": f"Removed device {dev_id} from the digital twin."
        }

    # 8. CONNECT / ADD LINK
    elif re.search(r"\b(connect|link|cable)\s+([a-zA-Z0-9_\-]+)\s+(?:and|<->|to|with)\s+([a-zA-Z0-9_\-]+)", msg):
        m = re.search(r"\b(connect|link|cable)\s+([a-zA-Z0-9_\-]+)\s+(?:and|<->|to|with)\s+([a-zA-Z0-9_\-]+)(?:\s+(?:as|in)\s+(trunk|access))?", msg)
        dev_a = m.group(2)
        dev_b = m.group(3)
        mode = (m.group(4) or "").lower()
        is_trunk = (mode == "trunk") or ("switch" in dev_a.lower() and "switch" in dev_b.lower())
        mutation = {
            "action": "ADD_LINK",
            "source": dev_a,
            "target": dev_b,
            "is_trunk": is_trunk,
            "native_vlan": 1,
            "reason": f"Connected {dev_a} <-> {dev_b} ({'802.1Q Trunk' if is_trunk else 'Access Link'})."
        }

    # 9. DISCONNECT / REMOVE LINK
    elif re.search(r"\b(disconnect|cut|remove\s+link|delete\s+link)\s+(?:between\s+|link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to|from)\s+([a-zA-Z0-9_\-]+)", msg):
        m = re.search(r"\b(disconnect|cut|remove\s+link|delete\s+link)\s+(?:between\s+|link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to|from)\s+([a-zA-Z0-9_\-]+)", msg)
        dev_a = m.group(2)
        dev_b = m.group(3)
        mutation = {
            "action": "REMOVE_LINK",
            "source": dev_a,
            "target": dev_b,
            "reason": f"Disconnected physical link between {dev_a} and {dev_b}."
        }

    # 10. SET LINK STATUS (Shut down / Enable)
    elif re.search(r"\b(shut\s*down|disable|bring\s*up|enable)\s+(?:link\s+between\s+|link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to)\s+([a-zA-Z0-9_\-]+)", msg):
        m = re.search(r"\b(shut\s*down|disable|bring\s*up|enable)\s+(?:link\s+between\s+|link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to)\s+([a-zA-Z0-9_\-]+)", msg)
        cmd = m.group(1).lower()
        st = "down" if "down" in cmd or "disable" in cmd else "up"
        dev_a = m.group(2)
        dev_b = m.group(3)
        mutation = {
            "action": "SET_LINK_STATUS",
            "source": dev_a,
            "target": dev_b,
            "status": st,
            "reason": f"Set link between {dev_a} and {dev_b} to {st.upper()}."
        }

    # 11. UPDATE DEVICE IP
    elif re.search(r"\b(change|set|update|assign)\s+(?:ip\s+(?:of\s+|for\s+)?|address\s+(?:of\s+|for\s+)?)?([a-zA-Z0-9_\-]+)\s+(?:to\s+|ip\s+)?([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:/[0-9]{1,2})?)", msg):
        m = re.search(r"\b(change|set|update|assign)\s+(?:ip\s+(?:of\s+|for\s+)?|address\s+(?:of\s+|for\s+)?)?([a-zA-Z0-9_\-]+)\s+(?:to\s+|ip\s+)?([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:/[0-9]{1,2})?)", msg)
        dev_id = m.group(2)
        new_ip = m.group(3)
        mutation = {
            "action": "UPDATE_DEVICE",
            "id": dev_id,
            "ip": new_ip,
            "reason": f"Updated IP address of {dev_id} to {new_ip}."
        }

    # 12. UPDATE DEVICE VLAN
    elif re.search(r"\b(change|set|update|assign)\s+vlan\s+(?:of\s+|for\s+)?([a-zA-Z0-9_\-]+)\s+(?:to\s+)?(?:vlan\s+)?([0-9]{1,4})", msg):
        m = re.search(r"\b(change|set|update|assign)\s+vlan\s+(?:of\s+|for\s+)?([a-zA-Z0-9_\-]+)\s+(?:to\s+)?(?:vlan\s+)?([0-9]{1,4})", msg)
        dev_id = m.group(2)
        vlan_num = int(m.group(3))
        mutation = {
            "action": "UPDATE_DEVICE",
            "id": dev_id,
            "vlan": vlan_num,
            "reason": f"Updated VLAN assignment on {dev_id} to VLAN {vlan_num}."
        }

    # 13. UPDATE TRUNK NATIVE VLAN
    elif re.search(r"\b(?:set|change|sync)\s+native\s+vlan\s+(?:on\s+)?(?:link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to)\s+([a-zA-Z0-9_\-]+)\s+(?:to\s+)?(?:vlan\s+)?([0-9]{1,4})", msg):
        m = re.search(r"\b(?:set|change|sync)\s+native\s+vlan\s+(?:on\s+)?(?:link\s+)?([a-zA-Z0-9_\-]+)\s+(?:and|<->|to)\s+([a-zA-Z0-9_\-]+)\s+(?:to\s+)?(?:vlan\s+)?([0-9]{1,4})", msg)
        dev_a = m.group(1)
        dev_b = m.group(2)
        vlan_num = int(m.group(3))
        mutation = {
            "action": "UPDATE_LINK",
            "source": dev_a,
            "target": dev_b,
            "native_vlan": vlan_num,
            "reason": f"Set native VLAN on link {dev_a} <-> {dev_b} to VLAN {vlan_num}."
        }

    # 14. AUTO_LAYOUT / TIDY CANVAS
    elif re.search(r"\b(auto[ -]?layout|tidy|reorganize|clean\s+layout|arrange)\b.*\b(topology|twin|canvas|nodes|graph)?\b", msg):
        layout_mode = "star" if "star" in msg else "hierarchical"
        mutation = {
            "action": "AUTO_LAYOUT",
            "layout": layout_mode,
            "reason": f"Recomputed collision-free {layout_mode} layout across all topology devices."
        }

    if not mutation:
        return None

    # Execute mutation on active digital twin
    result = active_topology.apply_mutation(mutation)
    health = active_topology.analyze_health()
    reachability = health["reachability_l2"]
    has_mismatch = health["has_mismatch"]
    fault_label = health["fault_label"]

    action_name = mutation.get("action", "AUTO_HEAL")
    reason_str = mutation.get("reason", result.get("message", "Applied reconfiguration"))

    card_dict = {
        "action": action_name,
        "reason": reason_str,
    }
    for k in ["layout", "nodes", "links", "id", "type", "ip", "vlan", "source", "target", "status", "native_vlan"]:
        if k in mutation:
            card_dict[k] = mutation[k]

    card_json = json.dumps(card_dict, indent=2)
    card_md = f"```topology-action\n{card_json}\n```\n\n"

    return {
        "action": action_name,
        "mutation_result": result,
        "message": reason_str,
        "action_card_md": card_md,
        "open_modal": True,
        "detail": {
            "react_flow": active_topology.to_react_flow(),
            "dot": active_topology.to_dot(),
            "reachability_l2": reachability,
            "has_mismatch": has_mismatch,
            "fault_label": fault_label
        }
    }


LLM_TOPOLOGY_DIRECTIVE = (
    "\n\n[DIGITAL TWIN TOPOLOGY DESIGN TASK]\n"
    "STRICT OUTPUT ORDER (the UI only renders the JSON block, so it MUST come early):\n"
    "1) Write a SHORT summary of 3-5 bullets only (tiers, buildings, redundancy, VLAN plan). NO Cisco configs, NO ASCII diagrams, NO tables before the JSON.\n"
    "2) IMMEDIATELY emit exactly ONE fenced block tagged topology-json with valid JSON (no comments, no trailing commas):\n"
    "```topology-json\n"
    "{\n"
    '  "action": "BUILD_TOPOLOGY",\n'
    '  "layout": "campus",\n'
    '  "reason": "Short summary of generated topology",\n'
    '  "nodes": [\n'
    '    {"id": "CORE-R1", "type": "Router", "ip": "10.0.0.1/30", "vlan": null, "building": "Core-MDF", "floor": "MDF", "tier": "core", "vendor": "Cisco", "model": "Catalyst 9500"}\n'
    "  ],\n"
    '  "links": [\n'
    '    {"source": "CORE-R1", "target": "DIST-A", "is_trunk": true, "native_vlan": 1, "allowed_vlans": [10, 20, 30], "label": "10G Fiber"}\n'
    "  ]\n"
    "}\n"
    "```\n"
    "3) Only AFTER the closing fence may you add optional ```cisco config snippets.\n"
    "Rules: layout is one of campus, hierarchical, star, mesh, ring. type is one of Router, Switch, Host, Server, Firewall, AccessPoint, Cloud. "
    "tier is one of core, distribution, access, host. Every link source/target must be a node id. "
    "For complex or multi-building requests design 12-28 devices across multiple buildings and floors with redundant core/distribution pairs, "
    "access switches, firewalls, servers and hosts. Keep each node on ONE compact line. Use unique ids and real /24 or /30 IPs."
)

_CAMPUS_HINTS = ("building", "campus", "complex", "enterprise", "multi-floor", "multi floor", "multi-site")


def apply_llm_topology_response(user_msg: str, llm_text: str) -> Optional[Dict[str, Any]]:
    """Apply an LLM-authored (or fallback) topology to the active Digital Twin. Returns a topology_update-style info dict."""
    global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta, _topology_source
    _ulog = logging.getLogger("uvicorn.error")
    low = (user_msg or "").lower()
    mutation = extract_topology_json_from_llm_output(llm_text)
    if mutation is None:
        _ulog.info("[digital-twin] LLM topology JSON NOT found in reply (%d chars, has_fence=%s) -> trying fallback",
                   len(llm_text or ""), "```" in (llm_text or ""))
    source = "llm"
    result: Optional[Dict[str, Any]] = None

    if mutation is None:
        source = "fallback"
        campus_prompt = any(k in low for k in _CAMPUS_HINTS)
        # For campus-style prompts the LLM's prose (R1/SW1 mentions) must not hijack into a tiny template
        synth = synthesize_topology_from_prompt(user_msg if campus_prompt else f"{user_msg}\n{llm_text}")
        if synth:
            mutation = synth
        elif campus_prompt:
            scenario = "trunk_pruned" if any(k in low for k in ("fault", "broken", "mismatch")) else "healthy"
            result = _load_campus_preset_internal(scenario)
            mutation = {"action": "BUILD_TOPOLOGY", "layout": "campus", "reason": result["message"]}
            _ulog.info("[digital-twin] source=fallback (campus_preset '%s'): LLM emitted no parsable topology JSON", scenario)
        else:
            _ulog.info("[digital-twin] source=fallback: no LLM JSON and no synthesizable prompt -> topology unchanged")
            return None

    if result is None:
        result = _active_topology.apply_mutation(mutation)
        if result.get("status") != "success":
            _ulog.info("[digital-twin] apply_mutation failed: %s", result.get("message"))
            return None
        _topology_source = "llm" if source == "llm" else "baseline"
        if source == "llm":
            _ulog.info("[digital-twin] source=llm nodes=%d links=%d", len(mutation.get("nodes", [])), len(mutation.get("links", [])))
        else:
            _ulog.info("[digital-twin] source=fallback (prompt synthesis) nodes=%d", len(mutation.get("nodes", []) or []))
        if any(n.get("building") for n in mutation.get("nodes", [])):
            _active_campus = campus_from_property_graph(_active_topology)
            _active_campus_scenario = "llm_generated"
            _active_campus_meta = {"title": mutation.get("reason", "LLM-generated campus topology")}
        else:
            _active_campus = None
            _active_campus_scenario = None
            _active_campus_meta = {}

    health = _active_topology.analyze_health()
    return {
        "action": "BUILD_TOPOLOGY",
        "source": source,
        "mutation_result": result,
        "message": mutation.get("reason") or result.get("message", "Topology built"),
        "detail": {
            "react_flow": _active_topology.to_react_flow(),
            "dot": _active_topology.to_dot(),
            "reachability_l2": health["reachability_l2"],
            "has_mismatch": health["has_mismatch"],
            "fault_label": health["fault_label"],
            "is_campus": _active_campus is not None,
            "topology_source": _topology_source,
        },
    }


class ChatRequest(BaseModel):
    message: str
    context: Optional[str] = ""
    history: Optional[List[Dict[str, str]]] = []
    model_name: Optional[str] = DEFAULT_OLLAMA_MODEL
    ollama_host: Optional[str] = "http://127.0.0.1:11434"
    images: Optional[List[str]] = None
    selected_node_id: Optional[str] = None
    selected_edge_id: Optional[str] = None
    enable_twin_tools: bool = True


def _twin_ground_truth_summary() -> str:
    """Authoritative live node/link/type counts from _active_topology to prevent LLM count hallucination."""
    if not _active_topology:
        return "[AUTHORITATIVE LIVE TWIN COUNTS — NEVER CONTRADICT]: 0 devices, 0 links."
    type_counts: Dict[str, int] = {}
    node_count = 0
    for _, d in _active_topology.graph.nodes(data=True):
        if d.get("node_type") == "device":
            node_count += 1
            dtype = str(d.get("device_type") or "device").strip().lower()
            type_counts[dtype] = type_counts.get(dtype, 0) + 1
    link_count = sum(
        1 for _, _, ed in _active_topology.graph.edges(data=True)
        if ed.get("relation") == "physical_link"
    )
    def _plural(label: str, count: int) -> str:
        if count == 1:
            return f"1 {label}"
        if label.endswith(("s", "x", "z", "ch", "sh")):
            return f"{count} {label}es"
        return f"{count} {label}s"
    breakdown = ", ".join(_plural(k, v) for k, v in sorted(type_counts.items())) or "none"
    health = _active_topology.analyze_health()
    health_status = f"anomaly ({health.get('fault_label')})" if health.get("has_mismatch") else "healthy"
    return (
        f"[AUTHORITATIVE LIVE TWIN COUNTS — NEVER CONTRADICT]: "
        f'title="{_topology_title}", node_count={node_count}, link_count={link_count} '
        f"({breakdown}), health={health_status}"
    )


def _twin_state_api(selected_node_id: Optional[str] = None, selected_edge_id: Optional[str] = None) -> Dict[str, Any]:
    """Callable bundle handed to twin_tools (which never imports server)."""
    def get_topology():
        return _active_topology

    def set_topology(g, source="llm", title=None, campus=None, scenario=None, meta=None):
        global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta
        global _topology_source, _topology_title, _active_packet_walk, _active_fault_cone
        _active_topology = g
        _active_campus = campus
        _active_campus_scenario = scenario
        _active_campus_meta = dict(meta or {})
        _topology_source = source or "llm"
        _topology_title = (title or "").strip() or "Custom Topology"
        _active_packet_walk = None
        _active_fault_cone = None

    def refresh_campus():
        global _active_campus, _active_campus_scenario
        if any(d.get("building") for _, d in _active_topology.graph.nodes(data=True) if d.get("node_type") == "device"):
            _active_campus = campus_from_property_graph(_active_topology)
            _active_campus_scenario = _active_campus_scenario or "llm_generated"

    def mark_custom():
        global _topology_source
        if _topology_source in ("baseline", "campus_preset"):
            _topology_source = "custom"

    def get_selection():
        return {"node_id": selected_node_id, "edge_id": selected_edge_id}

    def get_state_meta():
        return {"source": _topology_source, "title": _topology_title,
                "packet_walk": _active_packet_walk, "fault_cone": _active_fault_cone}

    def set_packet_walk(walk):
        global _active_packet_walk
        _active_packet_walk = walk

    def set_fault_cone(cone):
        global _active_fault_cone
        _active_fault_cone = cone

    def load_campus_preset(scenario):
        global _active_packet_walk, _active_fault_cone
        _load_campus_preset_internal(scenario)
        _active_packet_walk = None
        _active_fault_cone = None

    def reset_baseline():
        global _active_topology, _active_campus, _active_campus_scenario, _active_campus_meta
        global _topology_source, _topology_title, _active_packet_walk, _active_fault_cone
        _active_topology = build_default_enterprise_topology(has_mismatch=True)
        _active_campus = None
        _active_campus_scenario = None
        _active_campus_meta = {}
        _topology_source = "baseline"
        _topology_title = "Enterprise Baseline"
        _active_packet_walk = None
        _active_fault_cone = None

    return {
        "get_topology": get_topology, "set_topology": set_topology, "refresh_campus": refresh_campus,
        "mark_custom": mark_custom, "get_campus": lambda: _active_campus,
        "get_campus_meta": lambda: _active_campus_meta, "get_selection": get_selection,
        "get_state_meta": get_state_meta, "set_packet_walk": set_packet_walk, "set_fault_cone": set_fault_cone,
        "load_campus_preset": load_campus_preset, "reset_baseline": reset_baseline,
        "build_response": _build_topology_response,
    }


@app.post("/api/chat/stream")
def run_chat_stream(req: ChatRequest):
    """Stream conversational Copilot assistance via SSE with live Digital Twin awareness and Agentic Mutation execution."""
    global _active_topology
    enriched_context = req.context or ""
    
    # Check if user message triggers an agentic digital twin mutation
    mutation_info = None if req.enable_twin_tools else detect_and_execute_topology_intent(req.message, _active_topology, req.history, req.context)
    if mutation_info:
        enriched_context += (
            f"\n\n[AGENTIC DIGITAL TWIN ACTION EXECUTED LIVE]\n"
            f"Action: {mutation_info['action']}\n"
            f"Result: {mutation_info['mutation_result'].get('message', 'Applied')}\n"
            f"Detail: {mutation_info['message']}\n"
            f"New L2 Status: {'Operational (Normal)' if not mutation_info['detail']['has_mismatch'] else 'Anomaly Active'}\n"
            f"The digital twin has already been updated accordingly in real time. Explain the changes and provide the exact Cisco IOS commands to the student.\n"
        )
    
    llm_topology_build = (not req.enable_twin_tools) and (not mutation_info) and is_llm_topology_request(req.message)
    if llm_topology_build:
        enriched_context += LLM_TOPOLOGY_DIRECTIVE

    if _active_topology:
        reachability = _active_topology.analyze_health()["reachability_l2"]
        devs = []
        for n, d in _active_topology.graph.nodes(data=True):
            if d.get("node_type") == "device":
                intfs = _active_topology.device_interfaces.get(n, {})
                intf_strs = [
                    f"{k} (IP: {v.get('ip') or 'None'}, Trunk: {v.get('is_trunk')}, VLAN: {v.get('native_vlan', 1) if v.get('is_trunk') else v.get('vlan', 1)})"
                    for k, v in intfs.items()
                ]
                devs.append(f"- {n} [{d.get('device_type', 'Device')}]: {', '.join(intf_strs) if intf_strs else 'Active'}")

        links = []
        for u, v, ed in _active_topology.graph.edges(data=True):
            if ed.get("relation") == "physical_link":
                st = ed.get("status", "up")
                links.append(f"- {u} <-> {v}: status={st}, trunk={ed.get('is_trunk', False)}, native_vlan={ed.get('native_vlan', 1)}")

        topo_summary = (
            f"\n\n{_twin_ground_truth_summary()}\n"
            "[LIVE DIGITAL TWIN TOPOLOGY STATE G=(V,E)]\n"
            "Devices in active network:\n" + "\n".join(devs) + "\n"
            "Physical & Trunk Links:\n" + "\n".join(links) + "\n"
            f"Layer-2 Host-A <-> Host-B Reachability: {'REACHABLE' if reachability.get('reachable') else 'BROKEN / CUT-SET ANOMALY'}\n"
            f"Topology Anomaly: {reachability.get('reason', 'All paths operational')}\n"
            "=========================================\n"
        )
        enriched_context += topo_summary
        sel_lines: List[str] = []
        if req.selected_node_id and _active_topology.graph.has_node(req.selected_node_id):
            nd = _active_topology.graph.nodes[req.selected_node_id]
            keys = ("device_type", "ip", "vlan", "building", "floor", "tier", "vendor", "model", "status")
            sel_lines.append(f"Selected device: {req.selected_node_id} " + ", ".join(f"{k}={nd[k]}" for k in keys if nd.get(k) is not None))
        if req.selected_edge_id:
            for u, v, ed in _active_topology.graph.edges(data=True):
                if ed.get("relation") == "physical_link" and f"e-{str(u).lower().replace(' ', '-')}-{str(v).lower().replace(' ', '-')}" == req.selected_edge_id:
                    sel_lines.append(f"Selected link: {u} <-> {v} status={ed.get('status', 'up')}, trunk={ed.get('is_trunk', False)}, native_vlan={ed.get('native_vlan', 1)}")
                    break
        if sel_lines:
            enriched_context += "\n[USER SELECTION IN STUDIO]\n" + "\n".join(sel_lines) + "\n"

    def generate_chat_events():
        # 1. If an agentic mutation occurred, emit topology_update SSE event immediately to update canvas
        if mutation_info:
            yield f"data: {json.dumps({'type': 'topology_update', 'open_modal': True, 'mutation_action': mutation_info['action'], 'mutation_result': mutation_info['mutation_result'], 'message': mutation_info['message'], 'detail': mutation_info['detail']})}\n\n"
            # Also yield the topology-action markdown card so it renders in the chat message
            yield f"data: {json.dumps({'type': 'token', 'token': mutation_info['action_card_md']})}\n\n"

        target_ollama_host = _normalize_ollama_url(req.ollama_host)
        active_model = req.model_name or DEFAULT_OLLAMA_MODEL
        ensure_ollama_running(target_ollama_host, wait=True, timeout=15.0)

        vision_images, ocr_text, _vision_mode = _prepare_multimodal_inputs(
            req.images,
            model_name=active_model,
            ollama_host=target_ollama_host,
        )
        stream_context = enriched_context
        if ocr_text:
            stream_context = f"{stream_context}\n\n[ATTACHED SCREENSHOT OCR TRANSCRIPT]\n{ocr_text}"

        if req.enable_twin_tools:
            for ev in chat_with_twin_tools_stream(
                message=req.message,
                context=stream_context,
                history=req.history or [],
                model_name=active_model,
                ollama_host=target_ollama_host,
                images=vision_images or None,
                state_api=_twin_state_api(req.selected_node_id, req.selected_edge_id),
                max_rounds=4,
            ):
                yield f"data: {json.dumps(ev)}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
            return

        # 2. Stream conversational SLM response
        token_stream = chat_slm_stream(
            message=req.message,
            context=stream_context,
            history=req.history or [],
            model_name=active_model,
            ollama_host=target_ollama_host,
            images=vision_images or None,
        )
        collected: List[str] = []
        for token in token_stream:
            collected.append(token)
            yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"
        if llm_topology_build:
            try:
                built = apply_llm_topology_response(req.message, "".join(collected))
            except Exception as exc:  # never break the chat stream over a topology failure
                logging.getLogger(__name__).warning("LLM topology apply failed: %s", exc)
                built = None
            if built:
                yield f"data: {json.dumps({'type': 'topology_update', 'open_modal': True, 'mutation_action': 'BUILD_TOPOLOGY', 'source': built['source'], 'mutation_result': built['mutation_result'], 'message': built['message'], 'detail': built['detail']})}\n\n"
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(generate_chat_events(), media_type="text/event-stream")


CHAT_SESSIONS_DIR = BASE_DIR / "docs" / "chat_sessions"

@app.get("/api/chat/sessions")
def get_chat_sessions():
    """List archived chat transcripts from disk."""
    CHAT_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    sessions = []
    for p in sorted(CHAT_SESSIONS_DIR.glob("*.json"), key=os.path.getmtime, reverse=True):
        try:
            with open(p, "r", encoding="utf-8") as f:
                sessions.append(json.load(f))
        except Exception:
            continue
    return {"sessions": sessions}

@app.post("/api/chat/sessions")
def save_chat_session(payload: Dict[str, Any]):
    """Archive a completed chat session transcript to disk."""
    CHAT_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    session_id = payload.get("id") or f"session_{int(time.time())}"
    filepath = CHAT_SESSIONS_DIR / f"{session_id}.json"
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return {"status": "success", "session_id": session_id}


@app.post("/api/review")
def submit_review(req: ReviewRequest):
    """Save human-in-the-loop review and failure taxonomy to responsible_ai_log.csv."""
    review_dict = req.dict()
    review_dict["timestamp"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    log_telemetry_and_audit(review_dict, str(RESPONSIBLE_LOG_FILE))
    try:
        log_remediation_review(
            case_id=req.case_id,
            decision=req.decision,
            suggested_commands=req.fix_steps,
            engineer_notes=req.engineer_notes,
            osi_layer=req.osi_layer,
            model_used=req.model_used,
        )
    except Exception:
        pass
    return {"status": "success", "message": f"Case {req.case_id} logged successfully."}


@app.get("/api/audit")
def get_audit_logs():
    """Return responsible AI audit data."""
    if not RESPONSIBLE_LOG_FILE.exists():
        return {"exists": False, "records": []}
    df = pd.read_csv(RESPONSIBLE_LOG_FILE)
    df = df.fillna("")
    return {
        "exists": True,
        "records": df.to_dict(orient="records")
    }

@app.get("/api/benchmarks")
def get_benchmarks():
    """Return empirical benchmark data."""
    if not BENCHMARK_LOG_FILE.exists():
        return {"exists": False, "records": []}
    df = pd.read_csv(BENCHMARK_LOG_FILE)
    return {
        "exists": True,
        "records": df.to_dict(orient="records"),
        "summary": {
            "total_cases": len(df),
            "mean_rules_latency_ms": round(df["rules_latency_ms"].mean(), 3),
            "mean_slm_latency_ms": round(df["inference_time_ms"].mean(), 1),
            "mean_throughput_tps": round(df["tokens_per_second"].mean(), 1),
            "mean_process_ram_mb": round(df["process_memory_mb"].mean(), 1),
        },
    }


# Mount static files and root fallback
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    if (STATIC_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")



# --- Listener Management ---
_listener_proc = None

@app.post("/api/listener/toggle")
def toggle_listener():
    global _listener_proc
    if _listener_proc and _listener_proc.poll() is None:
        _listener_proc.terminate()
        _listener_proc = None
        return {"status": "stopped", "running": False}
    try:
        _listener_proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "pt_listener.py")],
            cwd=str(BASE_DIR),
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        return {"status": "started", "running": True, "pid": _listener_proc.pid}
    except Exception as e:
        return {"status": "error", "running": False, "detail": str(e)}


def start_listener():
    global _listener_proc
    if _listener_proc and _listener_proc.poll() is None:
        return {"status": "already_running", "pid": _listener_proc.pid}
    try:
        _listener_proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "pt_listener.py")],
            cwd=str(BASE_DIR),
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        return {"status": "started", "pid": _listener_proc.pid}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

def stop_listener():
    global _listener_proc
    if _listener_proc and _listener_proc.poll() is None:
        _listener_proc.terminate()
        _listener_proc = None
        return {"status": "stopped"}
    return {"status": "not_running"}

@app.get("/api/listener/status")
def listener_status():
    global _listener_proc
    running = _listener_proc is not None and _listener_proc.poll() is None
    return {"running": running, "pid": _listener_proc.pid if running else None}

@app.get("/")
def serve_index():
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return JSONResponse({"status": "NetSage AI Backend Live", "docs": "/docs"})


@app.get("/favicon.ico")
def serve_favicon():
    fav = STATIC_DIR / "favicon.ico"
    if fav.exists():
        return FileResponse(str(fav))
    return JSONResponse(status_code=404, content={"detail": "Not found"})


class CampusSliceRequest(BaseModel):
    campus_name: str = "Enterprise-Campus"
    devices: List[Dict[str, Any]]
    links: List[Dict[str, Any]] = []
    src_host: Optional[str] = None
    dst_host: Optional[str] = None
    protocol: str = "tcp"
    dst_port: int = 80
    max_cone_devices: int = 4
    include_rag: bool = True
    symptom: str = ""
    vendor: Optional[str] = None


class CampusVerifyRequest(BaseModel):
    campus_name: str = "Enterprise-Campus"
    devices: List[Dict[str, Any]]
    links: List[Dict[str, Any]] = []
    case_data: Dict[str, Any] = {}
    raw_model_output: str


class RagSearchRequest(BaseModel):
    query: str
    vendor: Optional[str] = None
    top_k: int = 3


class RagTicketIndexRequest(BaseModel):
    case_id: str
    vendor: str = "cisco_ios"
    osi_layer: str = "Network"
    root_cause: str
    fix_steps: List[str]


@app.post("/api/campus/slice")
def api_campus_slice(req: CampusSliceRequest):
    """Slice a multi-building/multi-floor campus down to its 2â€“4 device Fault Cone."""
    campus = build_campus_from_bundle(req.model_dump())
    cone = extract_fault_cone(
        campus,
        src_host=req.src_host,
        dst_host=req.dst_host,
        protocol=req.protocol,
        dst_port=req.dst_port,
        max_cone_devices=req.max_cone_devices,
    )
    rag_hits: List[Dict[str, Any]] = []
    if req.include_rag:
        rag_query = f"{req.symptom} " + " ".join(
            str(f.get("description", "")) for f in (cone.get("cone_findings") or [])[:4]
        )
        rag_res = get_rag_engine().search(rag_query.strip() or cone["cone_show_outputs"][:400], vendor=req.vendor, top_k=3)
        rag_hits = rag_res.get("results") or []
    cone["cone_device_ids"] = list(cone.get("cone_devices") or [])
    cone["rag_references"] = rag_hits
    cone["rag_context_block"] = format_rag_snippets_for_prompt(rag_hits)
    return cone


@app.post("/api/campus/verify")
def api_campus_verify(req: CampusVerifyRequest):
    """Verify ordered multi-device campus fixes against full-campus Digital Twin (Zero Collateral Regression)."""
    campus = build_campus_from_bundle(req.model_dump())
    ver = verify_campus_device_fixes(req.raw_model_output, req.case_data, campus=campus)
    ver.pop("parsed", None)
    return ver


@app.post("/api/rag/search")
def api_rag_search(req: RagSearchRequest):
    """Zero-VRAM offline SQLite FTS5 hybrid search over multi-vendor CLI knowledge base."""
    return get_rag_engine().search(req.query, vendor=req.vendor, top_k=req.top_k)


@app.post("/api/rag/index-ticket")
def api_rag_index_ticket(req: RagTicketIndexRequest):
    """Index a verified resolved network incident into Case-Based Offline RAG memory."""
    rag = get_rag_engine()
    rag.index_resolved_ticket(
        case_id=req.case_id,
        vendor=req.vendor,
        osi_layer=req.osi_layer,
        root_cause=req.root_cause,
        fix_steps=req.fix_steps,
    )
    return {"status": "indexed", "doc_id": f"TICKET-{req.case_id}", "total_kb_docs": rag.count_documents()}


def _disable_windows_quick_edit() -> None:
    """Disable Windows console QuickEdit mode so clicking the console never pauses uvicorn stdout."""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        std_input_handle = -10
        enable_quick_edit_mode = 0x0040
        enable_extended_flags = 0x0080
        handle = kernel32.GetStdHandle(std_input_handle)
        if not handle or handle == -1:
            return
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            new_mode = (mode.value & ~enable_quick_edit_mode) | enable_extended_flags
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def _normalize_fix_steps(raw_steps: Any) -> List[str]:
    """Ensure LLM fix_steps is always a clean list of strings for guard/DB/UI safety."""
    if not raw_steps:
        return []
    if isinstance(raw_steps, str):
        return [line.strip() for line in raw_steps.splitlines() if line.strip()]
    if not isinstance(raw_steps, list):
        return [str(raw_steps).strip()] if str(raw_steps).strip() else []
    normalized: List[str] = []
    for item in raw_steps:
        if isinstance(item, str):
            text = item.strip()
            if text:
                normalized.append(text)
        elif isinstance(item, dict):
            val = item.get("command") or item.get("cmd") or item.get("step") or item.get("text")
            if val is not None and str(val).strip():
                normalized.append(str(val).strip())
            else:
                normalized.append(json.dumps(item))
        elif item is not None:
            text = str(item).strip()
            if text:
                normalized.append(text)
    return normalized


if __name__ == "__main__":
    _disable_windows_quick_edit()
    uvicorn.run(app, host="127.0.0.1", port=8001)
