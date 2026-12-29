"""Verify CAD2Sim authoritative JSON Schemas, examples, and generic-boundary contracts."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad2sim.core.validator import load_schema, validate_document

REQUIRED_SCHEMAS = (
    "layout",
    "process",
    "params",
    "trace",
    "plugin",
    "tool",
    "change",
    "check",
    "run",
    "recipe",
    "exchange",
    "exchange_map",
    "experiment",
    "process_template",
)

FORBIDDEN_FACTORY_TERMS = ("CUSTOMER_PRIVATE_PLANT", "FACTORY_HARDCODED_ID", "client_private_project")


def sample_query_conveyors_tool() -> dict[str, Any]:
    return {
        "tool_id": "query_conveyors",
        "version": "1.0.0",
        "provider": "cad2sim.core",
        "kind": "standard",
        "title_zh": "查询输送段",
        "description_zh": "按条件分页查询当前工程中的输送段几何、长度、端口与绑定状态。",
        "aliases": ["查询输送线", "list_conveyors"],
        "applicable_when": ["需要查看已有输送段编号、长度、方向或端口连接时"],
        "anti_examples": ["不要用于修改输送段方向或参数"],
        "scope": "project",
        "side_effect": "read_only",
        "min_api_version": "0.1.0",
        "requires_capabilities": ["project.read"],
        "input_schema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        "output_schema": {
            "type": "object",
            "required": ["total", "items"],
            "properties": {
                "total": {"type": "integer"},
                "items": {"type": "array"},
            },
        },
    }


def sample_edit_station_time_change() -> dict[str, Any]:
    return {
        "tool_id": "change_propose",
        "project_id": "line-a",
        "base_revision": "r12",
        "request_id": "edit-001",
        "changes": [
            {
                "op": "set",
                "target": "op-scan-01",
                "field": "seconds",
                "old": 2,
                "value": 4,
                "unit": "s",
            }
        ],
        "allowed_changes": ["op-scan-01.seconds"],
    }


def sample_plugin_manifest() -> dict[str, Any]:
    return {
        "id": "openflow3d-engine",
        "name": "OpenFlow3D Adapter",
        "kind": "engine",
        "version": "1.0.0",
        "entrypoint": "cad2sim.plugins.engines.openflow3d:OpenFlow3DEnginePlugin",
        "api_range": ">=0.1.0,<2.0.0",
        "provides": ["engine.conveyor", "engine.station", "export.html3d"],
        "requires": ["runtime.node"],
        "tools": ["engine_capabilities", "compile_scenario", "run_simulation"],
        "builtin": True,
        "trusted": True,
    }


def sample_recipe() -> dict[str, Any]:
    return {
        "recipe_id": "audit_order_handover",
        "version": "0.1.0",
        "title_zh": "复核订单交接与必经工序",
        "state": "candidate",
        "requires_tools": ["get_events", "run_checks"],
        "parameters": {
            "project_id": {"type": "string", "required": True},
            "run_id": {"type": "string", "required": True},
        },
        "max_iterations": 10,
        "steps": [
            {
                "step_id": "fetch_events",
                "tool_id": "get_events",
                "args": {"project_id": "$project_id", "run_id": "$run_id"},
                "on_failure": "stop",
            },
            {
                "step_id": "run_quality_checks",
                "tool_id": "run_checks",
                "args": {"project_id": "$project_id", "run_id": "$run_id", "groups": ["Q04", "Q06"]},
                "on_failure": "report_unverified",
            },
        ],
        "checks": ["Q04.required_sequence", "Q06.order_tail_closure"],
        "outputs": ["audit_report"],
    }


def sample_experiment() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "experiment_id": "exp-sample-001",
        "project_id": "line-a",
        "name": "脱敏对照实验",
        "base_revision": "rev-abcdef123456",
        "source_key": "0123456789abcdef",
        "snapshot_digest": "0123456789abcdef0123456789abcdef",
        "workload_digest": "fedcba9876543210fedcba9876543210",
        "scenarios": [{"scenario_id": "baseline", "profile": "baseline", "service_noise": 0.0, "weight": 1.0}],
        "seeds": [1],
        "verification_seeds": [101],
        "baseline": {"strategy": "fifo-default", "profile": "baseline", "strategy_params": {}, "rule_overrides": {}, "run_id": None},
        "goal_constraints": [{"metric_id": "system_clear_s", "op": "<=", "value": 3600.0, "unit": "s", "hard": True}],
        "objectives": [{"metric_id": "system_clear_s", "direction": "min", "unit": "s", "priority": 1}],
        "allowed_changes": {
            "layer_a_strategy": {"strategies": ["fifo-default"], "hooks": ["admission"], "rule_fields": [], "allow_batch_rebalance": True},
            "layer_b_resources": {"enabled": False, "fields": [], "constraints": [], "cost_model": None, "energy_model": None},
        },
        "budget": {
            "max_candidates": 16,
            "max_solves": 32,
            "max_wall_seconds": 300.0,
            "per_attempt_timeout_s": 120.0,
            "max_workers": 2,
            "max_storage_mb": 256.0,
            "reserve_verification_solves": 2,
            "patience_rounds": 3,
            "min_improvement": 0.005,
            "stop_on_first_feasible": False,
        },
        "searcher_id": "deterministic-layered-v1",
        "searcher_version": "1.0.0",
        "created_at": "2026-12-29T10:00:00+00:00",
    }


def run_contract_checks() -> dict[str, Any]:
    errors: list[str] = []
    checked_schemas: list[str] = []

    for kind in REQUIRED_SCHEMAS:
        schema = load_schema(kind)
        Draft202012Validator.check_schema(schema)
        checked_schemas.append(kind)
        raw = json.dumps(schema, ensure_ascii=False)
        for term in FORBIDDEN_FACTORY_TERMS:
            if term in raw:
                errors.append(f"Schema '{kind}' contains factory-specific term: {term}")

    for std_path in sorted((ROOT / "docs" / "standards").glob("*.md")):
        content = std_path.read_text(encoding="utf-8")
        for term in FORBIDDEN_FACTORY_TERMS:
            if term in content:
                errors.append(f"Standard '{std_path.name}' contains factory-specific term: {term}")

    # Positive contract examples
    for kind, sample in (
        ("tool", sample_query_conveyors_tool()),
        ("change", sample_edit_station_time_change()),
        ("plugin", sample_plugin_manifest()),
        ("recipe", sample_recipe()),
        ("experiment", sample_experiment()),
    ):
        issues = validate_document(kind, sample)
        if issues:
            errors.append(f"Valid {kind} sample failed: {[i.to_dict() for i in issues]}")

    # Validate all bundled process templates against process_template.schema.json
    tpl_dir = ROOT / "cad2sim" / "templates" / "process"
    if tpl_dir.exists():
        for tpl_path in sorted(tpl_dir.glob("*.json")):
            tpl_data = json.loads(tpl_path.read_text(encoding="utf-8"))
            issues = validate_document("process_template", tpl_data)
            if issues:
                errors.append(f"Process template '{tpl_path.name}' failed: {[i.to_dict() for i in issues]}")
            raw_tpl = json.dumps(tpl_data, ensure_ascii=False)
            for term in FORBIDDEN_FACTORY_TERMS:
                if term in raw_tpl:
                    errors.append(f"Process template '{tpl_path.name}' contains factory-specific term: {term}")

    return {"ok": not errors, "schemas": checked_schemas, "errors": errors}


def main() -> int:
    report = run_contract_checks()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
