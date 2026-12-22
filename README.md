# NetSage AI

<div align="center">

[![FastAPI](https://img.shields.io/badge/Backend-FastAPI_0.104+-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![React](https://img.shields.io/badge/Frontend-React_18_+_Vite-61DAFB.svg?logo=react&logoColor=black)](https://react.dev)
[![NetworkX](https://img.shields.io/badge/Graph-NetworkX_3.4+-blue.svg?logo=python&logoColor=white)](https://networkx.org)
[![Edge SLM](https://img.shields.io/badge/Edge_SLM-NetSage--Gemma4--E4B_v2_(Q4__K__M)-FF6F00.svg?logo=ollama&logoColor=white)](#custom-distilled-edge-slm-netsage-gemma4-e4b-v2)
[![Tesseract OCR](https://img.shields.io/badge/Vision-Tesseract_5.4+-yellow.svg)](https://github.com/tesseract-ocr/tesseract)
[![Tests](https://img.shields.io/badge/Tests-110%2F110_Passing-success.svg?logo=pytest&logoColor=white)](test_checker.py)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**A Multimodal Neuro-Symbolic AIOps & Network Digital Twin System for Enterprise & Campus Troubleshooting**

*Formally Verified Troubleshooting • Multi-Building Fault-Cone v2 + CEGIS • Zero-VRAM Multi-Vendor Offline RAG • Custom Distilled 4B Edge SLM*

[Empirical Benchmark](docs/benchmark_results.md) • [Custom Distilled SLM](#custom-distilled-edge-slm-netsage-gemma4-e4b-v2) • [System Architecture](#system-architecture) • [Quickstart](#quickstart--installation)

</div>

---

## Overview

**NetSage AI** is a zero-privilege, offline-first neuro-symbolic AIOps diagnostic framework designed for computer networking education, Cisco Packet Tracer labs, and multi-building campus simulation. Closed lab environments and locked `.pka` files block programmatic CLI extraction, while generic cloud LLMs suffer from CIDR subnet hallucinations, shadowed ACL mistakes, and privacy risks.

NetSage AI solves this through a five-stage neuro-symbolic pipeline:
1. **Multimodal Ingestion & Vision-to-Graph (V2G)**: Accepts pasted CLI outputs, multi-device configs, or canvas/terminal screenshots via native multimodal vision or dual-PSM super-resolution OCR, reconstructing a NetworkX property graph $G = (V, E, \Phi)$ in the **Digital Twin Studio**.
2. **Multi-Building Fault-Cone v2 Context Slicing (`campus_engine.py`)**: Compresses 21-device (`3 buildings × 4 floors`) campus topology dumps down to the exact fault-relevant subgraph (`87.7%` prompt token reduction in `14.9 ms` CPU), preventing 4,096-token edge context overflow.
3. **Zero-VRAM Multi-Vendor Offline RAG (`rag_engine.py`)**: Retrieves verified CLI remediation references via local SQLite FTS5 (`1.84 ms` CPU, `0 MB` VRAM) across Cisco IOS, Arista EOS, Juniper Junos, and MikroTik RouterOS.
4. **Custom Distilled Edge SLM (`NetSage-Gemma4-E4B v2`)**: Personally trained, domain-distilled multimodal 4B edge SLM built on Gemma-4-E4B, deployed locally via Ollama/GGUF in `Q4_K_M` within a 6 GB VRAM budget. The runtime is pluggable and supports any local Ollama/GGUF model via `NETSAGE_LLM_MODEL`.
5. **Deterministic Engine & CEGIS Constraint Guard (`checker.py`, `constraint_guard.py`)**: Verifies L1–L7 semantic invariants (`0.54 ms`, `0 MB` VRAM) and formally proves candidate remediations satisfy RFC 1812 subnet disjointness, ACL ordering, and zero collateral regressions.

---

## Custom Distilled Edge SLM (`NetSage-Gemma4-E4B v2`)

**NetSage-Gemma4-E4B v2** is our personally trained, domain-distilled multimodal 4B edge Small Language Model built on **Gemma-4-E4B** and served locally in `Q4_K_M` quantization within a 6 GB VRAM budget via Ollama/GGUF.

- **High-Level Methodology**: Trained via proprietary multi-stage domain distillation and verifier-guided post-training on synthetic network fault scenarios, paired with Multi-Building Fault-Cone v2 context slicing, CEGIS verification, and Zero-VRAM Multi-Vendor Offline RAG.

### Reproducibility & IP Scope

- **100% Open & Reproducible Today:** Full FastAPI REST/SSE backend, React 18/Vite Digital Twin Studio, NetworkX Multi-Building Fault-Cone v2 + CEGIS (`campus_engine.py`), deterministic L1–L7 semantic verifier (`checker.py`), RFC 1812 constraint guard (`constraint_guard.py`), zero-VRAM SQLite FTS5 multi-vendor RAG (`rag_engine.py`), strict JSON-schema prompt contracts (`training/prompts.py`), `models/Modelfile`, and all `110/110` fresh-clone-safe `pytest` tests — runnable end-to-end with any local Ollama model via `NETSAGE_LLM_MODEL`.
- **Intentionally Private:** Custom distilled weights (`NetSage-Gemma4-E4B v2`), synthetic dataset generation, and the multi-stage distillation/post-training pipeline.

### Key Measured Performance

| Evaluation Suite | Metric / Comparison | Result |
| :--- | :--- | :--- |
| **Deterministic Engine** (`NetSage-Bench`, 30 cases) | Pass rate / Mean latency / VRAM | **`100.0%`** / **`0.54 ms`** / **`0 MB`** |
| **Held-Out 100-Case SLM Eval** (BF16) | `NetSage-Gemma4-E4B v2` vs base Gemma-4-E4B | **`86.0%`** vs `60.0%` (**`+26.0 pp`**, *p* < 0.0001) |
| **SLM Sub-Metrics** (Held-Out 100 cases) | Copilot / Multi-Fault / Constraint-Guard / Reasoning | **`90.0%`** / **`88.5%`** / **`98.8%`** / **`4.83/5.0`** |
| **Quantized Edge Deployment** (6 GB VRAM budget) | `Q4_K_M` vs `Q3_K_S` | **`73.0%`** vs `3.0%` (`Q3_K_S` collapse) |
| **Campus Fault-Cone v2 + CEGIS** (21 devices, 3×4) | Raw → v1 → v1+CEGIS → **v2+CEGIS** (vs Bounded CoT) | `15.0%` → `85.0%` → `90.0%` → **`100.0%` (20/20, 0 regressions)** vs `80.0%` |
| **Zero-VRAM Multi-Vendor RAG** (SQLite FTS5) | CLI coverage / Unseen non-Cisco vendors | `58.8%` → **`83.3%`** (`+24.6 pp`) / `53.3%` → **`73.3%`** |
| **Vision vs Dual-PSM OCR** (20 captures) | Overall / Degraded captures | **`40.0%`** vs `25.0%` / **`40.0%`** vs `0.0%` |

> **Why Quantization Safety Matters (`Q4_K_M` vs `Q3_K_S`):** Under a 6 GB VRAM budget, `Q4_K_M` achieves **`73.0%`** overall (`100.0%` diagnosis JSON/schema pass, `97.5%` `RemediationConstraintGuard` pass, `88.5%` mean CLI coverage), whereas `Q3_K_S` collapses to **`3.0%`**.
> Across the 100 held-out cases, `Q3_K_S` produced `40/100` empty outputs (premature EOS), `20/100` JSON/fenced-block parse failures, and `19/100` hallucinated/prose CLI commands blocked by `RemediationConstraintGuard` — maintaining `80/80` zero collateral regressions.
> See the full mutually exclusive breakdown and sanitized side-by-side examples in [docs/benchmark_results.md](docs/benchmark_results.md#quantization-failure-mode-analysis-q4_k_m-vs-q3_k_s).

---

## System Architecture

```
+-------------------------------------------------------------------------------+
|                             NetSage AI Web UI                                 |
|    (React 18 + Vite + Digital Twin Studio + Copilot Drawer + Audit View)      |
+---------------------------------------+---------------------------------------+
                                        |
                   HTTP / REST & SSE    |  Port 8001
                                        v
+-------------------------------------------------------------------------------+
|                             FastAPI Backend Core                              |
|                              (Python 3.10+)                                   |
+---------------------------------------+---------------------------------------+
        |                               |                               |
        v                               v                               v
+-------------------+       +--------------------+      +-----------------------+
| 1. Vision / OCR   |       | 2. V2G Graph &     |      | 3. Zero-VRAM Offline  |
| - Native Vision   |       | Fault-Cone v2      |      |    Multi-Vendor RAG   |
| - Tesseract 5.4+  |       | - campus_engine.py |      | - rag_engine.py       |
| - Dual PSM 11/6   |       | - 87.7% token cut  |      | - SQLite FTS5 (1.84ms)|
+-------------------+       +--------------------+      +-----------------------+
        |                               |                               |
        v                               v                               v
+-------------------------------------------------------------------------------+
|         4. Pluggable Local Edge SLM Runtime (Ollama / GGUF)                   |
|     Default: NetSage-Gemma4-E4B v2 (Q4_K_M, 6 GB VRAM) via NETSAGE_LLM_MODEL  |
+-------------------------------------------------------------------------------+
                                        |
                                        v
+-------------------------------------------------------------------------------+
|         5. Deterministic Engine & CEGIS Remediation Constraint Guard          |
|   (checker.py 0.54 ms • RFC 1812 Disjointness • ACL Order • 0 Regressions)    |
+-------------------------------------------------------------------------------+
                                        |
                                        v
+-------------------------------------------------------------------------------+
|                    6. Responsible AI Audit & Governance                       |
|           (Human-in-the-Loop Review Gate • Immutable BCNF Audit DB)           |
+-------------------------------------------------------------------------------+
```

---

## Key Features

- **Digital Twin Studio**: Interactive multi-building campus topology graph (`topology_graph.py`, `campus_engine.py`) with fault injection, live reachability simulation, and automated healing actions.
- **Multi-Building Fault-Cone v2 + CEGIS**: Isolates root-cause subgraphs across `21`-device (`3 buildings × 4 floors`) campuses with `87.7%` prompt token reduction (`14.9 ms` CPU) and iterative counterexample-guided verification achieving `20/20` (`100.0%`) with `0` collateral regressions.
- **Zero-VRAM Multi-Vendor Offline RAG (`rag_engine.py`)**: Fast SQLite FTS5 retrieval (`1.84 ms` CPU, `0 MB` VRAM) supporting Cisco IOS, Arista EOS, Juniper Junos, and MikroTik RouterOS.
- **Deterministic Semantic Invariants (`checker.py`)**: `0.54 ms` mathematical validation of VLAN tags, trunking encapsulation, OSPF adjacencies, NAT, DHCP, and ACL rules (`100.0%` on 30-case NetSage-Bench, `0` false positives on healthy controls).
- **Formal Constraint Guard (`constraint_guard.py`)**: Proves candidate CLI remediations maintain RFC 1812 subnet disjointness, valid CIDR host bounds, and non-shadowed ACL ordering.
- **Pluggable Local SLM Runtime (`llm_engine.py`)**: Runs `NetSage-Gemma4-E4B v2` in `Q4_K_M` locally via Ollama with strict JSON schema decoding and streaming SSE — or any compatible local Ollama/GGUF model via `NETSAGE_LLM_MODEL`.
- **BCNF Audit Storage & HITL Review**: Human-in-the-Loop review (`Accept`, `Edit`, `Reject`) backed by normalized SQLite storage (`61.02%` smaller than flat logs).

---

## Empirical Benchmark Summary

For full breakdown tables across NetSage-Bench, `NetSage-Gemma4-E4B v2`, Campus Fault-Cone v2 + CEGIS, Zero-VRAM Multi-Vendor RAG, and Multimodal Vision vs OCR, see [docs/benchmark_results.md](docs/benchmark_results.md).

---

## Quickstart & Installation

### Verify Without GPU / Custom Weights (<60 Seconds)
```bash
pytest -q test_campus_and_rag.py test_checker.py test_constraint_guard.py test_db_and_guard.py test_digital_twin_upgrade.py test_topology_graph.py test_twin_tools.py
python evaluate_benchmark.py
python server.py   # Opens offline Digital Twin Studio & deterministic verifier at http://127.0.0.1:8001
```

### 1. Prerequisites
- **Python 3.10+**
- **Node.js v18+**
- **Ollama** installed locally (optional override via `NETSAGE_LLM_MODEL`)
- **Tesseract OCR 5.4+** (optional fallback for text-only OCR mode; add to system PATH)

### 2. Backend Setup
```bash
# Clone the repository
git clone https://github.com/sanidhyaagrawal17/netsage-ai.git
cd netsage-ai

# Install Python dependencies
pip install -r requirements.txt

# Configure your local Ollama/GGUF model (private custom weights are not bundled;
# substitute any locally available Ollama model tag or GGUF model name)
set NETSAGE_LLM_MODEL=netsage-gemma4-e4b-v2   # or any local Ollama model

# Launch FastAPI backend (runs on http://127.0.0.1:8001)
python server.py
```

### 3. Frontend Setup
```bash
cd frontend
npm install
npm run dev
```

### 4. Running Automated Tests & Benchmark
```bash
# Run the complete 7-module automated test suite (110 passing tests)
pytest -q test_campus_and_rag.py test_checker.py test_constraint_guard.py test_db_and_guard.py test_digital_twin_upgrade.py test_topology_graph.py test_twin_tools.py

# Execute deterministic NetSage-Bench benchmark suite
python evaluate_benchmark.py
```

---

## Project Structure

```
netsage-ai/
├── campus_engine.py           # Multi-building campus graph, Fault-Cone v2 & CEGIS verifier
├── checker.py                 # Deterministic Layer 1-7 semantic invariant engine
├── constraint_guard.py        # Formal RFC 1812 remediation constraint guard
├── rag_engine.py              # Zero-VRAM SQLite FTS5 multi-vendor offline RAG
├── topology_graph.py          # Vision-to-Graph (V2G) Network Property Graph engine
├── twin_tools.py              # Digital Twin simulation & mutation tools
├── llm_engine.py              # Pluggable Ollama/GGUF local SLM runtime (NETSAGE_LLM_MODEL)
├── ocr_engine.py              # Dual-PSM super-resolution OCR fallback pipeline
├── evaluate_benchmark.py      # NetSage-Bench deterministic evaluation runner
├── server.py                  # FastAPI REST API & SSE streaming server
├── cases.csv                  # 30-case ground-truth NetSage-Bench dataset
├── training/                  # Public runtime JSON schema & deterministic test fixtures only
│   ├── prompts.py             # DIAGNOSIS_JSON_SCHEMA & runtime validation constants
│   └── build_campus_and_rag_benchmarks.py  # Deterministic campus & RAG test fixtures
├── models/
│   └── Modelfile              # Generic Ollama Modelfile template (weights not published)
├── test_*.py                  # 7-module automated test suite (110/110 passing)
├── frontend/                  # React 18 + Vite + TailwindCSS Digital Twin Studio UI
└── docs/                      # Technical documentation & empirical benchmark report
    ├── benchmark_results.md   # Full verified benchmark results
    ├── SYNOPSIS.md            # System architecture specification
    └── System_Architecture_Table.csv
```

> **Note:** Private distillation scripts, synthetic dataset generation, and custom `NetSage-Gemma4-E4B v2` weights are intentionally excluded from this repository.

---

## License
This project is open-source under the [MIT License](LICENSE).
