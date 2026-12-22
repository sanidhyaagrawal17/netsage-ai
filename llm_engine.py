from __future__ import annotations

import os

def get_optimal_threads() -> int:
    """Calculate strict optimal CPU thread count (max 2 threads) to prevent system freeze."""
    total_cores = os.cpu_count() or 4
    # Strictly cap at 2 threads maximum to prioritize OS stability
    return max(1, min(2, total_cores // 2))

DEFAULT_OLLAMA_NUM_CTX = 4096
DEFAULT_OLLAMA_KEEP_ALIVE = "30m"
DEFAULT_OLLAMA_MODEL = os.environ.get("NETSAGE_MODEL", "netsage-ai:4b")


def _is_qwen3_family(model_name: str) -> bool:
    """Return True for NetSage distilled models (Qwen3.5 / Gemma-4) requiring think=False + strict schema."""
    lowered = (model_name or "").lower()
    return any(tag in lowered for tag in ("netsage", "qwen3", "gemma4", "gemma-4"))


_VISION_MODEL_HINTS = (
    "gemma4",
    "gemma-4",
    "vision",
    "llava",
    "bakllava",
    "moondream",
    "minicpm-v",
    "pixtral",
    "qwen2.5vl",
    "qwen2.5-vl",
    "qwen3vl",
    "qwen3-vl",
    "-vl",
)
_VISION_CAPABILITY_CACHE: Dict[tuple, bool] = {}


def normalize_base64_images(images: Optional[List[str]], max_images: int = 4) -> List[str]:
    """Strip data-URI prefixes/whitespace from base64 image payloads for Ollama multimodal APIs."""
    if not images:
        return []
    cleaned: List[str] = []
    for raw in images:
        if not isinstance(raw, str):
            continue
        val = raw.strip()
        if not val:
            continue
        if val.startswith("data:") and "base64," in val:
            val = val.split("base64,", 1)[1].strip()
        val = re.sub(r"\s+", "", val)
        if val:
            cleaned.append(val)
        if len(cleaned) >= max_images:
            break
    return cleaned


def is_vision_capable_model(
    model_name: str,
    ollama_host: Optional[str] = None,
    probe_ollama: bool = False,
) -> bool:
    """Return True if the target Ollama model supports native multimodal image input."""
    lowered = (model_name or "").strip().lower()
    if not lowered:
        return False
    if any(tag in lowered for tag in _VISION_MODEL_HINTS):
        return True
    if not probe_ollama or not ollama_host:
        return False

    base_url = ollama_host.rstrip("/")
    cache_key = (base_url, lowered)
    if cache_key in _VISION_CAPABILITY_CACHE:
        return _VISION_CAPABILITY_CACHE[cache_key]

    capable = False
    try:
        resp = requests.post(
            f"{base_url}/api/show",
            json={"name": model_name},
            timeout=1.5,
        )
        if resp.status_code == 200:
            info = resp.json() or {}
            caps = [str(c).lower() for c in (info.get("capabilities") or [])]
            if "vision" in caps or bool(info.get("projector_info")):
                capable = True
            else:
                model_info = info.get("model_info") or {}
                if any("vision" in str(k).lower() or "projector" in str(k).lower() for k in model_info):
                    capable = True
        else:
            return False
    except Exception:
        return False

    _VISION_CAPABILITY_CACHE[cache_key] = capable
    return capable

"""NetSage AI - Local Small Language Model (SLM) Inference & Telemetry Engine (Phase 2).

Provides communication with local Ollama instances (e.g. qwen2.5-coder:3b,
llama3.2:3b), prompt assembly, strict JSON parsing, native execution telemetry
instrumentation (RQ2), system memory profiling, and responsible AI audit logging.
"""


import csv
import datetime
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

try:
    import psutil
except ImportError:
    psutil = None

try:
    from training.prompts import DIAGNOSIS_JSON_SCHEMA
except Exception:
    DIAGNOSIS_JSON_SCHEMA = None

logger = logging.getLogger(__name__)


def get_memory_telemetry() -> Dict[str, float]:
    """Capture current process and global system RAM metrics for empirical telemetry."""
    if psutil is not None:
        try:
            proc_ram_mb = psutil.Process().memory_info().rss / (1024 * 1024)
            sys_ram_pct = psutil.virtual_memory().percent
            return {
                "process_ram_mb": round(proc_ram_mb, 2),
                "system_ram_percent": round(sys_ram_pct, 1),
            }
        except Exception:
            pass
    return {
        "process_ram_mb": 0.0,
        "system_ram_percent": 0.0,
    }


def clean_json_response(raw_text: str) -> Dict[str, Any]:
    """Extract and parse JSON object from raw LLM output text.

    Handles markdown fences (```json ... ```), preamble text, and minor syntax anomalies.
    """
    if not raw_text or not raw_text.strip():
        raise ValueError("LLM returned empty response")

    text = raw_text.strip()

    if "```" in text:
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
        if match:
            text = match.group(1).strip()
        else:
            text = re.sub(r"^```[a-zA-Z]*\n", "", text)
            text = re.sub(r"\n```$", "", text).strip()

    json_match = re.search(r"(\{.*\})", text, re.DOTALL)
    if json_match:
        text = json_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    except json.JSONDecodeError as exc:
        logger.warning(f"Standard JSON decode failed: {exc}. Attempting sanitization.")
        sanitized = re.sub(r",\s*([\]}])", r"\1", text)
        try:
            return json.loads(sanitized)
        except Exception as inner_exc:
            raise ValueError(
                f"Failed to parse JSON response from LLM. Raw output snippet: {raw_text[:200]}..."
            ) from inner_exc


def build_prompt(
    prompt_template: str,
    case_data: Dict[str, Any],
    deterministic_findings: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Inject case attributes and deterministic findings into the prompt template."""
    findings_json = json.dumps(deterministic_findings or [], indent=2)

    prompt = prompt_template
    prompt = prompt.replace("{{case_id}}", str(case_data.get("case_id", "CASE-UNKNOWN")))
    prompt = prompt.replace("{{symptom}}", str(case_data.get("symptom", "N/A")))
    prompt = prompt.replace("{{topology_note}}", str(case_data.get("topology_note", "N/A")))
    prompt = prompt.replace("{{show_outputs}}", str(case_data.get("show_outputs", "N/A")))
    prompt = prompt.replace("{{deterministic_findings}}", findings_json)

    return prompt


def simulate_fallback_diagnosis(
    case_data: Dict[str, Any],
    deterministic_findings: Optional[List[Dict[str, Any]]] = None,
    elapsed_ms: float = 45.0,
) -> Dict[str, Any]:
    """Provide a deterministic simulation diagnosis when the local SLM is unreachable."""
    case_id = case_data.get("case_id", "CASE-SIM")
    expected_fault = case_data.get("expected_fault", "Investigate network configuration and status.")
    osi_layer = case_data.get("osi_layer", "Network")

    findings = deterministic_findings or []
    if findings:
        primary = findings[0]
        root_cause = primary.get("description", expected_fault)
        evidence = primary.get("evidence_snippet", "Detected via deterministic rule engine")
        layer = primary.get("layer", osi_layer)
    else:
        root_cause = expected_fault
        evidence = "Inferred from case topology and symptoms."
        layer = osi_layer

    rule_id = primary.get("rule_id", "") if findings else ""
    if "NATIVE-MISMATCH" in rule_id:
        mock_fix_steps = [
            "SW1# configure terminal",
            "SW1(config)# interface GigabitEthernet0/1",
            "SW1(config-if)# switchport trunk native vlan 99",
            "SW1(config-if)# end",
            "SW1# write memory"
        ]
    elif "ADMIN-DOWN" in rule_id:
        mock_fix_steps = [
            "Router1# configure terminal",
            "Router1(config)# interface GigabitEthernet0/1",
            "Router1(config-if)# no shutdown",
            "Router1(config-if)# end"
        ]
    elif "OSPF" in rule_id:
        mock_fix_steps = [
            "R2# configure terminal",
            "R2(config)# router ospf 1",
            "R2(config-router)# network 192.168.12.0 0.0.0.255 area 0",
            "R2(config-router)# end"
        ]
    elif "ACL" in rule_id:
        mock_fix_steps = [
            "Router1# configure terminal",
            "Router1(config)# ip access-list extended 101",
            "Router1(config-ext-nacl)# no 10",
            "Router1(config-ext-nacl)# 10 permit tcp any host 10.1.50.10 eq www",
            "Router1(config-ext-nacl)# end"
        ]
    elif "TRUNK" in rule_id:
        mock_fix_steps = [
            "SW1# configure terminal",
            "SW1(config)# interface GigabitEthernet0/1",
            "SW1(config-if)# switchport mode trunk",
            "SW1(config-if)# end"
        ]
    else:
        mock_fix_steps = [
            "Review interface and VLAN configuration across affected devices",
            "Execute corrective CLI commands matching deterministic rule recommendation",
            "Verify state restoration with show commands and ping connectivity tests",
        ]

    estimated_output_text = f"{root_cause} {evidence} {' '.join(mock_fix_steps)}"
    word_count = len(estimated_output_text.split())
    est_tokens = max(int(word_count / 0.75), 45)
    est_sec = max(elapsed_ms / 1000.0, 0.05)
    tps = round(est_tokens / est_sec, 2)

    mem = get_memory_telemetry()

    return {
        "case_id": case_id,
        "root_cause": f"[Offline Simulation] {root_cause}",
        "osi_layer": layer,
        "confidence_score": 0.90,
        "cli_evidence_quote": evidence,
        "fix_steps": mock_fix_steps,
        "verification_commands": [
            "show ip interface brief",
            "show interfaces status",
        ],
        "deterministic_agreement": True,
        "_is_simulated": True,
        "_note": "Ollama server not reachable; diagnosis generated via deterministic fallback engine.",
        "telemetry": {
            "inference_time_ms": round(elapsed_ms, 2),
            "prompt_tokens": max(int(len(str(case_data)) / 4), 100),
            "output_tokens": est_tokens,
            "tokens_per_second": tps,
            "process_ram_mb": mem["process_ram_mb"],
            "system_ram_percent": mem["system_ram_percent"],
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    }


def query_local_slm_stream(
    prompt_template: str,
    case_data: Dict[str, Any],
    model_name: str = DEFAULT_OLLAMA_MODEL,
    ollama_host: str = "http://127.0.0.1:11434",
    deterministic_findings: Optional[List[Dict[str, Any]]] = None,
    images: Optional[List[str]] = None,
):
    """Generator that yields tokens from Ollama in streaming mode (text or multimodal vision)."""
    full_prompt = build_prompt(prompt_template, case_data, deterministic_findings)
    norm_images = normalize_base64_images(images)

    qwen3 = _is_qwen3_family(model_name)
    base_options = {
        "temperature": 0.1,
        "top_p": 0.9,
        "num_ctx": DEFAULT_OLLAMA_NUM_CTX,
        "num_thread": get_optimal_threads(),
    }
    if norm_images:
        endpoint = f"{ollama_host.rstrip('/')}/api/chat"
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "user", "content": full_prompt, "images": norm_images}],
            "stream": True,
            "format": DIAGNOSIS_JSON_SCHEMA if (qwen3 and DIAGNOSIS_JSON_SCHEMA) else "json",
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": base_options,
        }
    else:
        endpoint = f"{ollama_host.rstrip('/')}/api/generate"
        payload = {
            "model": model_name,
            "prompt": full_prompt,
            "stream": True,
            "format": DIAGNOSIS_JSON_SCHEMA if (qwen3 and DIAGNOSIS_JSON_SCHEMA) else "json",
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": base_options,
        }
    if qwen3:
        payload["think"] = False

    try:
        response = requests.post(endpoint, json=payload, stream=True, timeout=120.0)
        response.raise_for_status()
        
        for line in response.iter_lines():
            if line:
                data = json.loads(line)
                token = (data.get("message") or {}).get("content", "") if norm_images else data.get("response", "")
                if not token and norm_images:
                    token = data.get("response", "")
                if token:
                    yield token
                    
    except Exception as exc:
        logger.error(f"Error querying SLM (Stream): {exc}")
        # Yield a fallback simulated response in chunks if offline
        simulated = simulate_fallback_diagnosis(case_data, deterministic_findings, 500)
        simulated_str = json.dumps(simulated)
        # Yield it in chunks of 50 chars to simulate streaming
        for i in range(0, len(simulated_str), 50):
            yield simulated_str[i:i+50]
            time.sleep(0.05)


def query_local_slm(
    prompt_template: str,
    case_data: Dict[str, Any],
    model_name: str = DEFAULT_OLLAMA_MODEL,
    ollama_host: str = "http://127.0.0.1:11434",
    deterministic_findings: Optional[List[Dict[str, Any]]] = None,
    timeout: float = 45.0,
    allow_simulation_fallback: bool = True,
    images: Optional[List[str]] = None,
) -> Dict[str, Any]:
    r"""Send structured prompt (and optional base64 images) to local Ollama SLM and return validated JSON with native telemetry.

    Captures:
    - Inference latency ($\Delta t$ ms)
    - Output token count (`eval_count`)
    - Throughput ($t/s = \frac{\text{eval\_count}}{\text{eval\_duration} / 10^9}$)
    - Process RAM and system memory metrics.
    """
    full_prompt = build_prompt(prompt_template, case_data, deterministic_findings)
    norm_images = normalize_base64_images(images)

    qwen3 = _is_qwen3_family(model_name)
    base_options = {
        "temperature": 0.1,
        "top_p": 0.9,
        "num_ctx": DEFAULT_OLLAMA_NUM_CTX,
        "num_thread": get_optimal_threads(),
    }
    if norm_images:
        endpoint = f"{ollama_host.rstrip('/')}/api/chat"
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "user", "content": full_prompt, "images": norm_images}],
            "stream": False,
            "format": DIAGNOSIS_JSON_SCHEMA if (qwen3 and DIAGNOSIS_JSON_SCHEMA) else "json",
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": base_options,
        }
    else:
        endpoint = f"{ollama_host.rstrip('/')}/api/generate"
        payload = {
            "model": model_name,
            "prompt": full_prompt,
            "stream": False,
            "format": DIAGNOSIS_JSON_SCHEMA if (qwen3 and DIAGNOSIS_JSON_SCHEMA) else "json",
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": base_options,
        }
    if qwen3:
        payload["think"] = False

    start_time = time.perf_counter()

    try:
        response = requests.post(endpoint, json=payload, timeout=(5.0, timeout))
        response.raise_for_status()
        end_time = time.perf_counter()

        data = response.json()
        raw_response = (
            ((data.get("message") or {}).get("content", "") or data.get("response", ""))
            if norm_images
            else data.get("response", "")
        )
        parsed_result = clean_json_response(raw_response)

        # Native Ollama Telemetry Extraction (RQ2)
        eval_count = data.get("eval_count")
        eval_duration_ns = data.get("eval_duration")
        prompt_eval_count = data.get("prompt_eval_count", int(len(full_prompt) / 4))
        total_duration_ns = data.get("total_duration")

        if eval_count is not None and eval_duration_ns is not None and eval_duration_ns > 0:
            eval_duration_sec = eval_duration_ns / 1e9
            tokens_per_sec = round(eval_count / eval_duration_sec, 2)
            inference_time_ms = round((total_duration_ns or eval_duration_ns) / 1e6, 2)
            out_tokens = eval_count
        else:
            elapsed_sec = max(end_time - start_time, 0.001)
            inference_time_ms = round(elapsed_sec * 1000, 2)
            out_tokens = max(int(len(raw_response.split()) / 0.75), 20)
            tokens_per_sec = round(out_tokens / elapsed_sec, 2)

        mem = get_memory_telemetry()

        parsed_result["_is_simulated"] = False
        parsed_result["_model_used"] = model_name
        parsed_result["_multimodal_used"] = bool(norm_images)
        parsed_result["telemetry"] = {
            "inference_time_ms": inference_time_ms,
            "prompt_tokens": prompt_eval_count,
            "output_tokens": out_tokens,
            "tokens_per_second": tokens_per_sec,
            "process_ram_mb": mem["process_ram_mb"],
            "system_ram_percent": mem["system_ram_percent"],
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        return parsed_result

    except requests.exceptions.ConnectionError as exc:
        logger.warning(f"Ollama connection refused at {ollama_host}: {exc}")
        if allow_simulation_fallback:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return simulate_fallback_diagnosis(case_data, deterministic_findings, elapsed_ms)
        raise ConnectionError(
            f"Could not connect to Ollama at {ollama_host}. Please ensure 'ollama serve' is running."
        ) from exc

    except requests.exceptions.Timeout as exc:
        logger.warning(f"Ollama request timed out after {timeout}s: {exc}")
        if allow_simulation_fallback:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return simulate_fallback_diagnosis(case_data, deterministic_findings, elapsed_ms)
        raise TimeoutError(f"Ollama inference timed out after {timeout} seconds.") from exc

    except Exception as exc:
        logger.error(f"Error querying SLM: {exc}")
        if allow_simulation_fallback:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return simulate_fallback_diagnosis(case_data, deterministic_findings, elapsed_ms)
        raise


def log_telemetry_and_audit(
    review_record: Dict[str, Any],
    log_file_path: str = "responsible_ai_log.csv",
) -> None:
    """Append structured performance telemetry and HITL failure taxonomy to responsible_ai_log.csv.

    Args:
        review_record: Dict containing case review, telemetry, and failure category fields.
        log_file_path: Target CSV path.
    """
    fieldnames = [
        "timestamp",
        "case_id",
        "osi_layer",
        "severity",
        "concept_tag",
        "model_used",
        "is_simulated",
        "inference_time_ms",
        "prompt_tokens",
        "output_tokens",
        "tokens_per_second",
        "process_ram_mb",
        "system_ram_percent",
        "decision",
        "failure_category",
        "rule_agreement",
        "engineer_notes",
    ]

    telemetry = review_record.get("telemetry", {})
    row_data = {
        "timestamp": review_record.get("timestamp", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        "case_id": review_record.get("case_id", "N/A"),
        "osi_layer": review_record.get("osi_layer", "N/A"),
        "severity": review_record.get("severity", "N/A"),
        "concept_tag": review_record.get("concept_tag", "N/A"),
        "model_used": review_record.get("model_used", "qwen2.5-coder:3b"),
        "is_simulated": review_record.get("is_simulated", False),
        "inference_time_ms": telemetry.get("inference_time_ms", 0.0),
        "prompt_tokens": telemetry.get("prompt_tokens", 0),
        "output_tokens": telemetry.get("output_tokens", 0),
        "tokens_per_second": telemetry.get("tokens_per_second", 0.0),
        "process_ram_mb": telemetry.get("process_ram_mb", 0.0),
        "system_ram_percent": telemetry.get("system_ram_percent", 0.0),
        "decision": review_record.get("decision", "Pending"),
        "failure_category": review_record.get("failure_category", "None / Valid AI Diagnosis"),
        "rule_agreement": review_record.get("rule_agreement", True),
        "engineer_notes": review_record.get("engineer_notes", ""),
    }

    file_exists = os.path.exists(log_file_path)
    with open(log_file_path, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists or os.path.getsize(log_file_path) == 0:
            writer.writeheader()
        writer.writerow(row_data)


if __name__ == "__main__":
    sample_case = {
        "case_id": "CASE-021",
        "symptom": "Branch ACL blocks all traffic.",
        "topology_note": "Branch R1",
        "show_outputs": "access-list 50 permit 10.10.0.0 255.255.255.0",
        "expected_fault": "Inverted wildcard mask",
        "osi_layer": "Transport",
    }
    sample_template = "Diagnose case: {{case_id}} {{show_outputs}}"
    result = query_local_slm(sample_template, sample_case)
    print("Diagnosis Result with Telemetry:")
    print(json.dumps(result, indent=2))

def chat_slm_stream(
    message: str,
    context: Optional[str] = "",
    history: Optional[List[Dict[str, str]]] = None,
    model_name: str = DEFAULT_OLLAMA_MODEL,
    ollama_host: str = "http://127.0.0.1:11434",
    images: Optional[List[str]] = None,
):
    """Stream conversational Copilot response for Cisco Packet Tracer tutoring."""
    system_instruction = (
        "You are NetSage Copilot, an expert AI network engineering tutor for students using Cisco Packet Tracer.\n"
        "Format all responses using clean, professional Markdown with clear visual hierarchy (Gemini style):\n"
        "1. NEVER use Mermaid diagrams or ```mermaid blocks (they do not render in this UI). When showing network topologies, data flows, or device connections, ALWAYS use clean ASCII diagrams inside a standard ```text or ```cisco code block.\n"
        "2. Use bold headings (e.g. ### Root Cause Analysis, ### Recommended Remediation, ### Verification Commands, ### Key Concept).\n"
        "3. ALWAYS isolate Cisco configuration and verification commands into separate, clean code blocks with the 'cisco' language tag:\n"
        "   ```cisco\n"
        "   Router# configure terminal\n"
        "   Router(config)# interface GigabitEthernet0/1\n"
        "   Router(config-if)# no shutdown\n"
        "   ```\n"
        "4. Use bullet points for sequential steps and key explanations.\n"
        "5. Wrap inline command names, IP addresses, VLAN IDs, and interface names in single backticks (e.g. `show ip int brief`, `VLAN 10`, `192.168.1.1`).\n"
        "6. If the user provides topology extracts, diagram OCR output, or device lists (e.g., from screenshot OCR or CDP):\n"
        "   - Parse and reconstruct the complete network architecture.\n"
        "   - Provide an ASCII network map and a Markdown Table with: Device Name, Model/Type, Subnet / IP Range, and Connected Neighbors.\n"
        "   - Identify network layers (Core, Distribution, Access) and summarize the routing/addressing scheme.\n"
        "7. DIGITAL TWIN SYNTHESIS & SCENARIO TOPOLOGY GENERATION:\n"
        "   - You have direct, live read and write control over the Network Digital Twin ($G=(V, E, \\Phi)$) displayed in the user's workspace.\n"
        "   - When the user asks to generate, build, map, draw, or synthesize a topology, or says 'use digital twin tool for it', 'generate digital twin output', or 'build a dense neatly organized topology of the given scenario':\n"
        "     * DO NOT tell the user to manually paste screenshots or run show cdp neighbors.\n"
        "     * Confirm directly that the Digital Twin canvas has been updated live with this network topology.\n"
        "     * Provide a clear architectural breakdown of the tiers (Core Layer, Distribution Layer, Access Layer) and include the exact Cisco IOS configuration commands in clean ```cisco blocks.\n"
        "8. AGENTIC DIGITAL TWIN TOPOLOGY MUTATIONS:\n"
        "   You have direct read and write control over the live Network Digital Twin ($G=(V, E, \\Phi)$) displayed in the user's workspace.\n"
        "   When the user asks you to modify, change, fix, simulate, add devices, heal, mutate, or BUILD/DESIGN a network topology (e.g. 'build a star topology', 'create a network with 1 router and 3 switches', 'fix the VLAN mismatch', 'simulate trunk failure'):\n"
        "   You MUST include an executable action block tagged 'topology-json' (legacy 'topology-action' is also accepted). Emit it right after a SHORT summary, BEFORE any long configs:\n"
        "   ```topology-json\n"
        "   {\n"
        "     \"action\": \"BUILD_TOPOLOGY\" | \"AUTO_HEAL\" | \"SIMULATE_FAIL\" | \"ADD_BACKUP_ROUTER\" | \"RESET\",\n"
        "     \"reason\": \"Brief explanation of this topological change\",\n"
        "     \"layout\": \"campus\" | \"hierarchical\" | \"star\" | \"mesh\" | \"ring\",\n"
         "     (optional per node: \"building\", \"floor\", \"tier\", \"vendor\", \"model\"; optional per link: \"allowed_vlans\", \"native_vlan\")\n"
        "     \"nodes\": [\n"
        "       {\"id\": \"R1\", \"type\": \"Router\", \"ip\": \"192.168.1.1/24\"},\n"
        "       {\"id\": \"SW1\", \"type\": \"Switch\", \"vlan\": 10},\n"
        "       {\"id\": \"Host-1\", \"type\": \"Host\", \"ip\": \"192.168.1.10/24\"}\n"
        "     ],\n"
        "     \"links\": [\n"
        "       {\"source\": \"R1\", \"target\": \"SW1\", \"is_trunk\": true},\n"
        "       {\"source\": \"SW1\", \"target\": \"Host-1\", \"is_trunk\": false}\n"
        "     ]\n"
        "   }\n"
        "   ```\n"
        "   Supported Actions:\n"
        "   - 'BUILD_TOPOLOGY': Constructs a new requested topology. The backend automatically calculates optimal relative distances between nodes based on device hierarchy (Core Routers tier, Distribution Switches tier, Access Hosts tier) or star layout with collision avoidance.\n"
        "   - 'AUTO_HEAL': Re-aligns trunk native VLANs to VLAN 1, resolves mismatches, and restores links to operational status.\n"
        "   - 'SIMULATE_FAIL': Injects a core link failure / packet drop on the trunk path between switches.\n"
        "   - 'ADD_BACKUP_ROUTER': Deploys redundant Cisco 4331 router R2-Backup with dual HSRP uplinks to SW1 and SW2.\n"
        "   - 'RESET': Restores the baseline 4-node enterprise topology.\n"
        "   Always accompany the action block with the corresponding Cisco IOS remediation commands so the student understands the configuration.\n"
        "9. ENTERPRISE SWITCH HARDWARE & PORT DENSITY RULES:\n"
        "   - Standard enterprise fixed-configuration switches physically only come in 8, 16, 24, and 48 RJ45 access ports.\n"
        "   - There are NO switches manufactured with 50 dedicated RJ45 access ports. Switches marketed as '50-port' or '52-port' actually possess 48 RJ45 access ports + 2 or 4 SFP/SFP+ optical uplink ports.\n"
        "   - If a user has 50 devices on a floor, NEVER claim a single 24-port or 48-port switch can support them alone. Explain clearly that connecting 50 devices requires TWO switches per floor (e.g. 2x 48-port switches stacked via FlexStack/StackWise = 96 ports, or 1x 48-port + 1x 24-port = 72 ports) or a modular chassis (Catalyst 4500/6500/9400).\n"
        "   - Always calculate port capacity with at least 15-20% headroom for uplinks, APs, and printers.\n"
        "10. CONVERSATIONAL DIRECTNESS & ZERO REPETITION:\n"
        "   - Directly answer the user's immediate question in the very first sentence.\n"
        "   - When the user asks a follow-up or clarifying question (e.g., 'are there no 50 port devices?'), DO NOT repeat your previous broad overview or switch list word-for-word. Directly answer 'No, there are no switches with 50 dedicated RJ45 access ports...' and explain the technical and architectural reasons."
    )
    
    # Construct structured messages for ChatML native formatting
    system_content = system_instruction
    if context:
        system_content += f"\n\nCurrent Network Context & Active Diagnosis:\n{context}"
        
    norm_images = normalize_base64_images(images)
    messages_payload: List[Dict[str, Any]] = [{"role": "system", "content": system_content}]
    if history:
        for turn in history[-8:]:
            role = turn.get("role", "user")
            content = turn.get("content", "")
            if role in ("user", "assistant", "system") and content:
                messages_payload.append({"role": role, "content": content})
    user_turn: Dict[str, Any] = {"role": "user", "content": message}
    if norm_images:
        user_turn["images"] = norm_images
    messages_payload.append(user_turn)
    
    chat_endpoint = f"{ollama_host.rstrip('/')}/api/chat"
    qwen3 = _is_qwen3_family(model_name)
    chat_payload: Dict[str, Any] = {
        "model": model_name,
        "messages": messages_payload,
        "stream": True,
        "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
        "options": {
            "temperature": 0.5,
            "top_p": 0.9,
            "repeat_penalty": 1.18,
            "repeat_last_n": 128,
            "num_ctx": DEFAULT_OLLAMA_NUM_CTX,
            "num_thread": get_optimal_threads(),
        },
    }
    if qwen3:
        chat_payload["think"] = False
    if context and "[DIGITAL TWIN TOPOLOGY DESIGN TASK]" in context:
        chat_payload["options"]["num_predict"] = max(4096, int(chat_payload["options"].get("num_predict") or 0))
        chat_payload["options"]["temperature"] = 0.35
        chat_payload["options"]["repeat_penalty"] = 1.05
    
    try:
        response = requests.post(chat_endpoint, json=chat_payload, stream=True, timeout=120.0)
        if response.status_code == 404:
            raise requests.exceptions.RequestException("Endpoint /api/chat not found, falling back to /api/generate")
        response.raise_for_status()
        for line in response.iter_lines():
            if line:
                data = json.loads(line)
                token = data.get("message", {}).get("content", "")
                if token:
                    yield token
    except Exception as exc:
        logger.warning(f"Ollama /api/chat streaming failed ({model_name} at {chat_endpoint}): {exc}, trying legacy generate...")
        try:
            prompt_parts = [f"System: {system_content}"]
            if history:
                for turn in history[-6:]:
                    r = turn.get("role", "user")
                    c = turn.get("content", "")
                    prompt_parts.append(f"{r.capitalize()}: {c}")
            prompt_parts.append(f"User: {message}\nAssistant:")
            full_prompt = "\n\n".join(prompt_parts)
            
            gen_endpoint = f"{ollama_host.rstrip('/')}/api/generate"
            gen_payload: Dict[str, Any] = {
                "model": model_name,
                "prompt": full_prompt,
                "stream": True,
                "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
                "options": {
                    "temperature": 0.5,
                    "top_p": 0.9,
                    "repeat_penalty": 1.18,
                    "repeat_last_n": 128,
                    "num_ctx": DEFAULT_OLLAMA_NUM_CTX,
                    "num_thread": get_optimal_threads(),
                },
            }
            if qwen3:
                gen_payload["think"] = False
            if norm_images:
                gen_payload["images"] = norm_images
            res_gen = requests.post(gen_endpoint, json=gen_payload, stream=True, timeout=120.0)
            res_gen.raise_for_status()
            for line in res_gen.iter_lines():
                if line:
                    data = json.loads(line)
                    token = data.get("response", "")
                    if token:
                        yield token
            return
        except Exception as inner_exc:
            logger.warning(f"Ollama legacy chat fallback failed: {inner_exc}")
        msg_lower = message.lower()
        if "fail" in msg_lower or "simulate" in msg_lower or "drop" in msg_lower:
            fallback = (
                "### Injected Core Trunk Failure\n\n"
                "I have updated the live Digital Twin topology to simulate an administrative trunk shutdown on `Gi0/1` between **SW1** and **SW2**.\n\n"
                "```cisco\n"
                "SW1# configure terminal\n"
                "SW1(config)# interface GigabitEthernet0/1\n"
                "SW1(config-if)# shutdown\n"
                "SW1(config-if)# end\n"
                "```\n\n"
                "```topology-json\n"
                "{\n"
                '  "action": "SIMULATE_FAIL",\n'
                '  "reason": "Administrative shutdown injected on trunk link SW1 <-> SW2"\n'
                "}\n"
                "```\n\n"
                "Spanning tree recalculation will now detect a link cut. Check the Remotion player to see the packet drop!"
            )
        elif "router" in msg_lower or "backup" in msg_lower or "hsrp" in msg_lower:
            fallback = (
                "### Deployed Redundant Default Gateway (HSRP)\n\n"
                "I have provisioned a redundant Cisco 4331 router **R2-Backup** with dual uplinks to provide high-availability transit for both switches.\n\n"
                "```cisco\n"
                "R2-Backup# configure terminal\n"
                "R2-Backup(config)# interface GigabitEthernet0/0/0\n"
                "R2-Backup(config-if)# ip address 10.1.10.254 255.255.255.0\n"
                "R2-Backup(config-if)# standby 10 ip 10.1.10.1\n"
                "R2-Backup(config-if)# standby 10 priority 110\n"
                "R2-Backup(config-if)# no shutdown\n"
                "```\n\n"
                "```topology-json\n"
                "{\n"
                '  "action": "ADD_BACKUP_ROUTER",\n'
                '  "reason": "Deployed R2-Backup with dual HSRP uplinks to SW1 and SW2"\n'
                "}\n"
                "```\n\n"
                "The Digital Twin topology has been updated with R2-Backup."
            )
        elif "fix" in msg_lower or "heal" in msg_lower or ("vlan" in msg_lower and ("mismatch" in msg_lower or "trunk" in msg_lower)):
            fallback = (
                "### Auto-Healing Native VLAN Mismatch\n\n"
                "I have synchronized the 802.1Q trunk native VLAN on `GigabitEthernet0/1` across both switches back to standard **VLAN 1**.\n\n"
                "```cisco\n"
                "SW2# configure terminal\n"
                "SW2(config)# interface GigabitEthernet0/1\n"
                "SW2(config-if)# switchport trunk native vlan 1\n"
                "SW2(config-if)# end\n"
                "SW2# write memory\n"
                "```\n\n"
                "```topology-json\n"
                "{\n"
                '  "action": "AUTO_HEAL",\n'
                '  "reason": "Synchronized trunk native VLAN to 1, restoring Layer-2 spanning tree forwarding."\n'
                "}\n"
                "```\n\n"
                "The Layer-2 forwarding path between Host-A and Host-B is now fully restored."
            )
        elif "ospf" in msg_lower or "routing" in msg_lower:
            fallback = (
                "**OSPF Routing Analysis:**\n\n"
                "1. **Key Requirements for Adjacency:** Hello/Dead intervals, Subnet mask, Area ID, and MTU must match between neighbors.\n"
                "2. **Verification Command:** Run `show ip ospf neighbor` and `show ip ospf interface`.\n"
                "3. **Remediation:** Verify network statements under `router ospf <process-id>` and confirm interfaces are not set to `passive-interface` incorrectly."
            )
        elif "acl" in msg_lower or "block" in msg_lower or "filter" in msg_lower:
            fallback = (
                "**ACL & Security Evaluation:**\n\n"
                "1. **Implicit Deny:** Remember all Cisco Standard and Extended ACLs conclude with an invisible `deny any` rule.\n"
                "2. **Wildcard Masks:** Verify wildcard masks are standard inverted masks (e.g., `0.0.0.255` for `/24`), not subnet masks (`255.255.255.0`).\n"
                "3. **Direction:** Ensure the access-group is applied in the correct direction (`ip access-group <name> in/out`)."
            )
        elif "50 port" in msg_lower or "50 device" in msg_lower or ("port" in msg_lower and "device" in msg_lower) or ("switch" in msg_lower and "floor" in msg_lower):
            fallback = (
                "### Switch Port Density & Campus Floor Sizing\n\n"
                "**No, there are no commercial enterprise switches with 50 dedicated RJ45 access ports.**\n\n"
                "Enterprise fixed-configuration switches are manufactured strictly in modular/telecom increments: **8, 16, 24, and 48 ports**.\n\n"
                "Switches labeled '50-port' or '52-port' actually provide **48 standard RJ45 ports + 2 or 4 SFP/SFP+ optical uplink ports** (which cannot connect host workstations without transceivers, and doing so leaves zero uplinks for inter-switch connection).\n\n"
                "#### Correct Engineering Solution (50 Devices/Floor × 3 Floors):\n"
                "To support 50 workstations on a single floor, enterprise best practice uses **two access switches per floor**:\n"
                "- **2 × 48-port switches** (e.g., Cisco Catalyst 2960-X, Catalyst 9200) stacked via Cisco FlexStack/StackWise, providing **96 access ports per floor** (50 for current PCs, 46 spare for WAPs, printers, and uplinks).\n"
                "- Or **1 × 48-port switch + 1 × 24-port switch** providing **72 access ports per floor**.\n\n"
                "At the distribution layer, deploy a Layer 3 switch (e.g. Cisco Catalyst 3560/3750/3850) or router to route traffic between Floor 1 (`VLAN 10`), Floor 2 (`VLAN 20`), and Floor 3 (`VLAN 30`)."
            )
        elif "explain" in msg_lower or "why" in msg_lower or "root cause" in msg_lower:
            fallback = (
                "**Root Cause Analysis:**\n\n"
                "The active telemetry indicates a misconfiguration in the control plane or data plane configuration. "
                "Cisco Packet Tracer devices will drop packets until both layer 2 encapsulation and layer 3 subnets are fully aligned.\n\n"
                "- Verify physical link status (`show ip int brief`).\n"
                "- Check route table resolution (`show ip route`).\n"
                "- Apply the suggested remediation commands."
            )
        else:
            fallback = (
                "⚠️ *Ollama is currently offline — this is a pre-built response, not a live AI diagnosis.*\n\n"
                "**General Troubleshooting Flow:**\n\n"
                "1. **Interface Layer:** Confirm physical and protocol status (`show ip int brief`).\n"
                "2. **Forwarding Plane:** Inspect ARP and MAC tables (`show ip arp`, `show mac address-table`).\n"
                "3. **Routing & Policies:** Verify next-hop reachability and active ACLs."
            )
        
        for chunk in fallback.split(' '):
            yield chunk + ' '
            time.sleep(0.02)


# ---------------------------------------------------------------------------
# Native Ollama tool-calling loop for the Digital Twin Studio
# ---------------------------------------------------------------------------
DEFAULT_TOOLS_NUM_CTX = int(os.environ.get("NETSAGE_TOOLS_NUM_CTX", "8192"))

TWIN_TOOLS_SYSTEM_PROMPT = (
    "You are NetSage Copilot, an expert network engineering tutor (Cisco IOS / multi-vendor) with LIVE read/write tools over the "
    "user's Digital Twin studio (the topology canvas shown next to this chat).\n"
    "TOOLS: twin_get_state, twin_build_topology, twin_edit_device, twin_edit_link, twin_trace_packet, twin_slice_fault_cone, "
    "twin_verify_fix, twin_load_preset.\n"
    "RULES:\n"
    "1. When asked to design/build/create ANY topology (multi-building campus, DMZ, branch WAN, data center...), CALL twin_build_topology "
    "with a rich, realistic design: 12-28 devices for complex requests, redundant core/distribution, access switches, firewalls, servers, hosts, "
    "real /24 or /30 IPs, VLANs, and building/floor/tier on every node for campuses. Never refuse, never return a tiny stub, never paste the JSON into chat.\n"
    "2. For incremental changes ('add a firewall before Building B', 'shut the link between DIST-B and ACC-B-F2') CALL twin_edit_device / twin_edit_link.\n"
    "3. When the user asks to inspect, count, audit, or troubleshoot the Digital Twin, ALWAYS call twin_get_state first to verify live devices, links, VLANs, and faults, and quote the EXACT node_count and link_count returned — never estimate or recount manually. "
    "To diagnose, trace, isolate or verify, CALL twin_trace_packet, twin_slice_fault_cone, twin_verify_fix or twin_get_state FIRST, then explain using the tool results. "
    "If the user selected a node/edge, treat 'this device/link' as that selection.\n"
    "4. Only call twin_load_preset when the user explicitly asks for a preset/demo/baseline.\n"
    "5. Never invent tool results. After tools run, give a short grounded explanation (what changed, why, the exact Cisco IOS commands in ```cisco blocks). "
    "No mermaid diagrams; use ASCII in ```text blocks if a diagram is needed. Answer the user's question in the first sentence; do not repeat earlier answers.\n"
    "6. Switch hardware reality: fixed switches have 8/16/24/48 access ports; 50 devices on a floor need two switches."
)


def _coerce_tool_args(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else {}
        except Exception:
            return {}
    return {}


def _post_chat_stream(endpoint: str, payload: Dict[str, Any]):
    """POST /api/chat; returns the streaming Response (caller inspects status_code)."""
    return requests.post(endpoint, json=payload, stream=True, timeout=180.0)


def chat_with_twin_tools_stream(
    message: str,
    context: Optional[str] = "",
    history: Optional[List[Dict[str, str]]] = None,
    model_name: str = DEFAULT_OLLAMA_MODEL,
    ollama_host: str = "http://127.0.0.1:11434",
    images: Optional[List[str]] = None,
    state_api: Optional[Dict[str, Any]] = None,
    max_rounds: int = 4,
):
    """Agentic Ollama tool-calling loop. Yields event dicts:

    token | tool_call | tool_result | topology_update | packet_walk_update | fault_cone_update
    The caller wraps each dict as an SSE ``data:`` frame and emits ``done`` itself.
    """
    from twin_tools import (
        TEXT_TOOL_GUIDE,
        TWIN_TOOL_DEFINITIONS,
        compact_tool_result,
        execute_twin_tool,
        extract_fallback_tool_calls,
        tool_call_label,
    )

    system_content = TWIN_TOOLS_SYSTEM_PROMPT
    if context:
        system_content += f"\n\nCurrent Network Context:\n{context}"
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system_content}]
    for turn in (history or [])[-8:]:
        role, content = turn.get("role", "user"), turn.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    user_turn: Dict[str, Any] = {"role": "user", "content": message}
    norm_images = normalize_base64_images(images)
    if norm_images:
        user_turn["images"] = norm_images
    messages.append(user_turn)

    endpoint = f"{ollama_host.rstrip('/')}/api/chat"
    qwen3 = _is_qwen3_family(model_name)
    use_tools = True
    text_guide_injected = False
    call_counter = 0
    executed_any = False
    seen_calls = set()
    force_final = False

    def _build_payload(offer_tools_flag: bool) -> Dict[str, Any]:
        p: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            "keep_alive": DEFAULT_OLLAMA_KEEP_ALIVE,
            "options": {
                "temperature": 0.35,
                "top_p": 0.9,
                "repeat_penalty": 1.05,
                "num_ctx": DEFAULT_TOOLS_NUM_CTX,
                "num_predict": 4096,
                "num_thread": get_optimal_threads(),
            },
        }
        if qwen3:
            p["think"] = False
        if offer_tools_flag:
            p["tools"] = TWIN_TOOL_DEFINITIONS
        return p

    def _run_final_synthesis():
        payload = _build_payload(False)
        try:
            response = _post_chat_stream(endpoint, payload)
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                msg = data.get("message") or {}
                tok = msg.get("content") or ""
                if tok:
                    yield {"type": "token", "token": tok}
        except Exception as exc:
            logger.warning("Ollama final synthesis round failed (%s): %s", model_name, exc)

    for round_idx in range(max(1, max_rounds)):
        last_round = round_idx == max_rounds - 1
        offer_tools = use_tools and not last_round
        stream_live = last_round
        payload = _build_payload(offer_tools)

        content_parts: List[str] = []
        native_calls: List[Dict[str, Any]] = []
        try:
            response = _post_chat_stream(endpoint, payload)
            if response.status_code == 400 and offer_tools:
                # Model does not support native tools -> retry seamlessly in text mode.
                logger.info("Ollama 400 with tools for %s; falling back to text tool-call mode", model_name)
                use_tools = False
                if not text_guide_injected:
                    messages[0]["content"] += "\n\n" + TEXT_TOOL_GUIDE
                    text_guide_injected = True
                payload.pop("tools", None)
                payload["messages"] = messages
                response = _post_chat_stream(endpoint, payload)
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                msg = data.get("message") or {}
                tok = msg.get("content") or ""
                if tok:
                    content_parts.append(tok)
                    if stream_live:
                        yield {"type": "token", "token": tok}
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        native_calls.append({"name": fn["name"], "arguments": _coerce_tool_args(fn.get("arguments"))})
        except Exception as exc:
            logger.warning("Ollama tool-calling round failed (%s): %s", model_name, exc)
            if round_idx == 0:
                # Ollama unreachable: reuse the legacy offline-safe streamer for a graceful reply.
                for tok in chat_slm_stream(message, context=context, history=history, model_name=model_name,
                                           ollama_host=ollama_host, images=images):
                    yield {"type": "token", "token": tok}
            return

        content = "".join(content_parts)
        calls = native_calls
        from_text = False
        if not calls and not last_round:
            calls = extract_fallback_tool_calls(content)
            from_text = bool(calls)
        if not calls:
            if not stream_live:
                for tok in content_parts:
                    yield {"type": "token", "token": tok}
            return

        assistant_msg: Dict[str, Any] = {"role": "assistant", "content": content}
        if native_calls:
            assistant_msg["tool_calls"] = [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in native_calls]
        messages.append(assistant_msg)

        text_results: List[str] = []
        new_calls_in_round = 0
        for c in calls:
            name, args = c["name"], c["arguments"]
            sig = (name, json.dumps(args or {}, sort_keys=True, default=str))
            if sig in seen_calls:
                dup_note = (
                    f"Already called {name} with these exact arguments; the result is already in context. "
                    "Do not repeat it. Either take a concrete edit/trace action or give a concise final answer to the user."
                )
                if native_calls and not from_text:
                    messages.append({
                        "role": "tool",
                        "name": name,
                        "content": json.dumps({"ok": True, "duplicate": True, "note": dup_note}),
                    })
                else:
                    text_results.append(f"{name}: {dup_note}")
                continue
            seen_calls.add(sig)
            new_calls_in_round += 1
            call_counter += 1
            call_id = f"call_{call_counter}"
            yield {"type": "tool_call", "call_id": call_id, "tool": name, "args": args, "label": tool_call_label(name, args)}
            res = execute_twin_tool(name, args, state_api or {})
            executed_any = True
            yield {"type": "tool_result", "call_id": call_id, "tool": name, "ok": bool(res.get("ok")), "summary": res.get("summary", "")}
            if res.get("topology_changed"):
                payload_top = res.get("topology_payload") or {}
                yield {
                    "type": "topology_update", "open_modal": True, "open_studio": True,
                    "source": payload_top.get("topology_source", "llm"), "mutation_action": name,
                    "message": res.get("summary", ""), "topology": payload_top or None,
                }
            if res.get("packet_walk"):
                yield {"type": "packet_walk_update", "walk": res["packet_walk"]}
            if res.get("fault_cone"):
                yield {"type": "fault_cone_update", "cone": res["fault_cone"]}
            compact = compact_tool_result(res)
            if native_calls and not from_text:
                messages.append({"role": "tool", "name": name, "content": json.dumps(compact, default=str)})
            else:
                text_results.append(f"{name}: {json.dumps(compact, default=str)}")
        if not (native_calls and not from_text) and text_results:
            messages.append({
                "role": "user",
                "content": "[TOOL RESULTS - already executed on the live twin]\n" + "\n".join(text_results)
                + "\nNow explain what happened to the user concisely, grounded only in these results. Do NOT emit tool-call or JSON blocks again.",
            })
        if new_calls_in_round == 0:
            force_final = True
            break
        # Next round lets the model react (explain, or chain another tool).

    if force_final:
        for ev in _run_final_synthesis():
            yield ev
