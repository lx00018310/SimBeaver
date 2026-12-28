"""JSON Schema validation for Canonical IR and Plugin Manifests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


SPEC_DIR = Path(__file__).resolve().parents[1] / "spec"


class ValidationIssue:
    def __init__(self, path: str, message: str, severity: str = "error"):
        self.path = path
        self.message = message
        self.severity = severity

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "message": self.message, "severity": self.severity}


def load_schema(kind: str) -> dict[str, Any]:
    schema_path = SPEC_DIR / f"{kind}.schema.json"
    if not schema_path.exists():
        raise FileNotFoundError(f"Unknown schema kind: {kind}")
    return json.loads(schema_path.read_text(encoding="utf-8"))


def validate_document(kind: str, data: dict[str, Any]) -> list[ValidationIssue]:
    """Validate an IR or manifest dict against its JSON Schema."""
    schema = load_schema(kind)
    validator = Draft202012Validator(schema)
    issues: list[ValidationIssue] = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
        path = ".".join(str(p) for p in err.path) or "$"
        issues.append(ValidationIssue(path=path, message=err.message, severity="error"))
    return issues
