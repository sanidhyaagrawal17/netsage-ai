# NetSage AI — Empirical Benchmark Results

## Executive Summary
- **Deterministic Engine (`NetSage-Bench`, 30 cases)**: **`100.00%`** pass rate, **`0.54 ms`** mean latency, **`0 MB`** VRAM, **`0.00%`** false positive rate on healthy controls.
- **Custom Distilled Edge SLM (`NetSage-Gemma4-E4B v2`, 100 held-out cases)**: **`86.0%`** (BF16) vs **`60.0%`** base Gemma-4-E4B (**`+26.0 pp`**, *p* < 0.0001). Edge **`Q4_K_M`**: **`73.0%`** (vs `Q3_K_S` collapse at `3.0%`).
- **Multi-Building Campus Fault-Cone v2 + CEGIS (`21` devices, `3` buildings × `4` floors)**: **`100.0%`** (`20/20`, `0` collateral regressions) vs Raw `15.0%` and Bounded CoT `80.0%`.
- **Zero-VRAM Multi-Vendor Offline RAG (`SQLite FTS5`, `1.84 ms` CPU, `0 MB` VRAM)**: CLI remediation coverage **`58.8%` → `83.3%`** (`+24.6 pp`); unseen non-Cisco vendors **`53.3%` → `73.3%`**.
- **Multimodal Vision vs Dual-PSM OCR (20 captures)**: Native Vision **`40.0%`** vs OCR **`25.0%`** (degraded captures: **`40.0%` vs `0.0%`**).

> **Model & Recipe Privacy Note:** `NetSage-Gemma4-E4B v2` was trained via proprietary multi-stage domain distillation from a frontier teacher model and verifier-guided post-training on synthetic network fault scenarios. Model weights, distillation scripts, training datasets, and reward schedules are kept private and are not published. The open-source repository provides the full application, Digital Twin Studio, deterministic engine, Fault-Cone v2, CEGIS verifier, Zero-VRAM RAG, and pluggable Ollama/GGUF runtime (`NETSAGE_LLM_MODEL`).

---

## 1. Deterministic Engine (`NetSage-Bench`, 30 Scenarios)

| OSI Layer | Scenarios | Correctly Localized | Precision / Accuracy | Mean Latency |
| :--- | :--- | :--- | :--- | :--- |
| **Physical** | 1 | 1 | 100.0% | < 2.0 ms |
| **Data Link** | 8 | 8 | 100.0% | < 2.0 ms |
| **Network** | 9 | 9 | 100.0% | < 2.0 ms |
| **Transport** | 6 | 6 | 100.0% | < 2.0 ms |
| **Application** | 6 | 6 | 100.0% | < 2.0 ms |
| **OVERALL** | **30** | **30** | **100.00%** | **0.54 ms** |

### Negative-Control & Classification Metrics (No-Leakage Evaluation)

| Metric | Value | Notes |
| :--- | :--- | :--- |
| **Healthy Negative Controls** | 6 | Clean Cisco IOS baselines (IP, Trunk, OSPF, DHCP, ACL, NAT) |
| **True Negatives (TN) / False Positives (FP)** | 6 / 0 | **False Positive Rate (FPR): 0.00%** |
| **Precision / Recall / F1** | 100.00% / 100.00% / 100.00% | Measured with strict semantic token matching |

### Neuro-Symbolic Guard & BCNF Storage Benchmarks

| Subsystem Benchmark | Measured Result | Methodology |
| :--- | :--- | :--- |
| **RemediationConstraintGuard** | **100.0% (4/4)** | Deterministic `ipaddress` RFC 1812 disjointness, CIDR bounds, IOS syntax, & ACL order checks |
| **BCNF SQLite Storage Footprint** | **61.02% reduction** | 236.0 KB flat log vs 92.0 KB BCNF (50 snapshots × 24 ports) |
| **Deterministic Engine Mean Latency** | **0.54 ms** | Offline regex/graph/IP checks across 6 clean + benchmark fault cases (`0 MB` VRAM) |

---

## 2. Custom Distilled Edge SLM (`NetSage-Gemma4-E4B v2`, Held-Out 100 Cases)

Evaluated on 100 held-out diagnostic and copilot cases comparing our personally trained `NetSage-Gemma4-E4B v2` (domain-distilled 4B multimodal SLM built on Gemma-4-E4B) against the untuned base model and edge quantization tiers:

| Model / Precision | Held-Out Overall Score | Gain vs Base | Notes |
| :--- | :--- | :--- | :--- |
| **Base Gemma-4-E4B** (BF16) | `60.0%` | — | Untuned baseline |
| **NetSage-Gemma4-E4B v2** (BF16) | **`86.0%`** | **`+26.0 pp`** (*p* < 0.0001) | Proprietary multi-stage distillation + verifier-guided post-training |
| **NetSage-Gemma4-E4B v2** (`Q4_K_M`, Ollama/GGUF) | **`73.0%`** | `+13.0 pp` | Recommended local edge deployment (fits in 6 GB VRAM budget) |
| **NetSage-Gemma4-E4B v2** (`Q3_K_S`) | `3.0%` | `-57.0 pp` | Severe quantization collapse on structured CLI/JSON output |

### Sub-Category Breakdown (`NetSage-Gemma4-E4B v2`, BF16)

| Metric | Score |
| :--- | :--- |
| **Copilot Mode** | **`90.0%`** |
| **Multi-Fault Diagnostics** | **`88.5%`** |
| **Constraint-Guard Compliance** | **`98.8%`** |
| **Reasoning Quality** | **`4.83 / 5.0`** |

---

## 3. Multi-Building Campus Fault-Cone v2 + CEGIS (21 Devices, 3 Buildings × 4 Floors)

Evaluated across 20 held-out multi-building campus fault scenarios (21 devices each: core routers, distribution switches, 12 floor access switches, and representative hosts):

| Pipeline Configuration | Resolution Rate | Key Telemetry |
| :--- | :--- | :--- |
| **Raw Full-Campus Dump** (no slicing) | `15.0%` | Severe 4,096-token edge context overflow |
| **Fault-Cone v1** | `85.0%` | **`87.7%`** prompt token reduction, **`14.9 ms`** CPU |
| **Fault-Cone v1 + Bounded CoT** | `80.0%` | Token overhead without formal counterexample feedback |
| **Fault-Cone v1 + CEGIS** | `90.0%` | Iterative formal verification loop |
| **Fault-Cone v2 + CEGIS** | **`100.0%` (`20/20`)** | **`0` collateral regressions** |

---

## 4. Zero-VRAM Multi-Vendor Offline RAG (`SQLite FTS5`)

Evaluated offline on CPU (`1.84 ms` mean lookup latency, `0 MB` VRAM):

| Evaluation Slice | Without RAG | With Zero-VRAM RAG | Delta |
| :--- | :--- | :--- | :--- |
| **Overall CLI Remediation Coverage** | `58.8%` | **`83.3%`** | **`+24.6 pp`** |
| **Unseen Non-Cisco Vendors** (Arista EOS, Juniper Junos, MikroTik RouterOS) | `53.3%` | **`73.3%`** | **`+20.0 pp`** |

---

## 5. Multimodal Vision vs Dual-PSM OCR (20 Captures)

| Capture Condition | Dual-PSM OCR (Tesseract) | Native Multimodal Vision |
| :--- | :--- | :--- |
| **Overall (20 captures)** | `25.0%` | **`40.0%`** |
| **Degraded Captures** | `0.0%` | **`40.0%`** |

---

## Per-Case Deterministic Trace (Excerpt — `NetSage-Bench`)

| Case ID | OSI Layer | Expected Fault | Deterministic Invariants Triggered | Status |
| :--- | :--- | :--- | :--- | :--- |
| `CASE-001` | Data Link | access vlan mismatch between host-a (vlan 10)... | 1 findings | `PASS` |
| `CASE-002` | Data Link | native vlan mismatch across 802.1q trunk link... | 2 findings | `PASS` |
| `CASE-003` | Data Link | vlan 30 is pruned/omitted from the allowed vl... | 1 findings | `PASS` |
| `CASE-004` | Data Link | port gi0/5 entered err-disabled state due to ... | 4 findings | `PASS` |
| `CASE-005` | Data Link | duplex mismatch on gi0/10 (switch is full-dup... | 1 findings | `PASS` |
| `CASE-006` | Data Link | etherchannel protocol mismatch: sw1 configure... | 1 findings | `PASS` |
| `CASE-007` | Data Link | layer 2 switching loop causing mac address fl... | 2 findings | `PASS` |
| `CASE-008` | Data Link | both switchports configured in 'dynamic auto'... | 1 findings | `PASS` |
| `CASE-009` | Physical | gigabitethernet0/1 interface is shutdown (adm... | 2 findings | `PASS` |
| `CASE-010` | Network | incorrect default gateway configured on pc-1 ... | 1 findings | `PASS` |
