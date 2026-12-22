"""Runtime JSON schema and validation constants for NetSage AI structured inference."""

from __future__ import annotations

from typing import Any, Dict

VALID_OSI_LAYERS = {
    "Physical",
    "Data Link",
    "Network",
    "Transport",
    "Session",
    "Presentation",
    "Application",
}

VALID_TOPOLOGY_ACTIONS = {
    "BUILD_TOPOLOGY",
    "AUTO_HEAL",
    "SIMULATE_FAIL",
    "ADD_BACKUP_ROUTER",
    "RESET",
}

# Strict JSON Schema usable directly with Ollama `"format": DIAGNOSIS_JSON_SCHEMA`.
DIAGNOSIS_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": [
        "case_id",
        "root_cause",
        "osi_layer",
        "confidence_score",
        "cli_evidence_quote",
        "fix_steps",
        "verification_commands",
        "deterministic_agreement",
    ],
    "properties": {
        "case_id": {"type": "string"},
        "root_cause": {"type": "string"},
        "osi_layer": {
            "type": "string",
            "enum": sorted(VALID_OSI_LAYERS),
        },
        "confidence_score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "cli_evidence_quote": {"type": "string"},
        "fix_steps": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 2,
        },
        "verification_commands": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
        },
        "deterministic_agreement": {"type": "boolean"},
    },
    "additionalProperties": False,
}
