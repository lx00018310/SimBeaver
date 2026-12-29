"""Frozen Experiment Service: content-addressed snapshots, config provenance, candidate ledger, and isolated execution."""

from __future__ import annotations

import copy
import hashlib
import math
import os
import re
import shutil
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema

from cad2sim import __version__
from cad2sim.core import model
from cad2sim.core.ir import deep_merge
from cad2sim.core.project_git import version as tool_runtime_version
from cad2sim.core.validator import validate_document
from cad2sim.quality.experiments import audit_experiment_run, diagnose_trace

_EXP_ID_RE = re.compile(r"^exp-[a-z0-9][a-z0-9._-]{2,63}$")
_CAND_ID_RE = re.compile(r"^cand-[a-z0-9_-]{3,48}$")

# Fields that are strictly immutable across all optimization layers (demand, deadlines, audit gates)
FORBIDDEN_PARAM_PREFIXES = (
    "demand",
    "shift_hours",
    "version",
)
FORBIDDEN_RULE_KEYS = (
    "scheduler",
    "window_hours",
    "batch",
)

# Layer A (strategy-only) may ONLY touch policy/scheduling rule knobs, NEVER physical resources
ALLOWED_LAYER_A_RULE_KEYS = {
    "slice_minutes",
    "dispatch_buffer_target",
    "enable_wip_buffer",
    "wip_idle_seconds",
    "return_to_dispatch_if_needed",
    # P4 pluggable scheduling decision rules
    "admission_policy",
    "batch_policy",
    "sku_policy",
    "palletizer_policy",
    "agv_dispatch_policy",
    "lane_release_policy",
    "lane_release_kit_ratio",
    "lane_release_max_wait_s",
    "spread_by_batch",
    "custom_strategy_spec",
}

# Known physical resource fields permitted ONLY in Layer B with explicit bounds
KNOWN_RESOURCE_FIELDS = {
    "params.agv.count",
    "params.agv.speed_mps",
    "params.agv.dock_seconds",
    "params.equipment.palletizer_bpm",
    "params.equipment.depalletizer_bpm",
    "params.equipment.order_slots_per_palletizer",
    "params.equipment.depalletizer_pick_positions",
    "params.equipment.empty_pallet_swap_s",
    "params.physical.conveyor_speed_mps",
    "rules.loading_fleet",
    "rules.direct_fleet",
    "rules.source_buffer_pallets_per_side",
    "rules.dispatch_buffer_target",
}

DEFAULT_BUDGET = {
    "max_candidates": 24,
    "max_solves": 48,
    "max_wall_seconds": 600.0,
    "per_attempt_timeout_s": 300.0,
    "max_workers": 1,
    "max_storage_mb": 512.0,
    "reserve_verification_solves": 2,
    "patience_rounds": 3,
    "min_improvement": 0.005,
    "stop_on_first_feasible": False,
}


class ExperimentError(ValueError):
    """Structured experiment error carrying a standard CAD2Sim status/code."""

    def __init__(self, message: str, *, status: str = "failed", code: str = "experiment_error", data: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.data = data or {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _flatten_dict(obj: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in obj.items():
        path = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict) and v:
            out.update(_flatten_dict(v, path))
        else:
            out[path] = v
    return out


def _set_dotted(target: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = target
    for p in parts[:-1]:
        if p not in cur or not isinstance(cur[p], dict):
            cur[p] = {}
        cur = cur[p]
    cur[parts[-1]] = copy.deepcopy(value)


def _get_dotted(obj: dict[str, Any], dotted: str, default: Any = None) -> Any:
    cur: Any = obj
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


def experiment_dir(ws, experiment_id: str) -> Path:
    if not isinstance(experiment_id, str) or not _EXP_ID_RE.fullmatch(experiment_id):
        raise ExperimentError(f"无效实验编号: {experiment_id!r}", status="failed", code="invalid_input")
    base = ws.experiments_dir
    if base.exists() and base.resolve() != base:
        raise ExperimentError("实验目录不能通过链接重定向", status="conflict", code="invalid_path")
    p = base / experiment_id
    if p.exists() and p.is_symlink():
        raise ExperimentError("实验子目录不能是符号链接", status="conflict", code="invalid_path")
    if not p.resolve().is_relative_to(ws.root):
        raise ExperimentError("实验目录越界", status="failed", code="invalid_input")
    return p


def list_experiments(ws) -> list[dict[str, Any]]:
    if not ws.experiments_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(ws.experiments_dir.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        spec = ws.read_json(child / "spec.json")
        state = ws.read_json(child / "checkpoints" / "state.json")
        if spec:
            out.append(
                {
                    "experiment_id": spec["experiment_id"],
                    "name": spec.get("name", spec["experiment_id"]),
                    "base_revision": spec["base_revision"],
                    "status": (state or {}).get("status", "created"),
                    "version": (state or {}).get("version", 1),
                    "candidates_count": len((state or {}).get("candidates", {})),
                    "stop_reason": (state or {}).get("stop_reason"),
                    "created_at": spec.get("created_at"),
                }
            )
    return out


def compute_param_provenance(
    base_params: dict[str, Any],
    confirmed_design_params: dict[str, Any],
    profile_override: dict[str, Any],
    candidate_override: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Resolve parameters in strict precedence: source -> confirmed_design -> profile -> candidate_override.

    Returns (effective_params, provenance_map_by_dotted_key).
    """
    effective = copy.deepcopy(base_params)
    prov: dict[str, dict[str, Any]] = {}
    for k, v in _flatten_dict(base_params).items():
        if k.startswith("demand.orders") or k.startswith("demand.sku_profiles") or k.startswith("demand.shipping_manifest") or k == "assumptions":
            continue
        prov[k] = {"value": v, "source": "source_or_confirmed"}

    # Overlay confirmed design tags (base_params already includes confirmed design from IR, tag explicitly)
    for k, v in _flatten_dict(confirmed_design_params or {}).items():
        if k.startswith("demand.") or k == "assumptions":
            continue
        prov[k] = {"value": v, "source": "confirmed_design"}

    if profile_override:
        effective = deep_merge(effective, profile_override)
        for k, v in _flatten_dict(profile_override).items():
            prov[k] = {"value": v, "source": "profile"}

    if candidate_override:
        effective = deep_merge(effective, candidate_override)
        for k, v in _flatten_dict(candidate_override).items():
            prov[k] = {"value": v, "source": "candidate_override"}

    return effective, prov


def build_frozen_snapshot(hub, scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    """Capture a read-only, content-addressed snapshot of confirmed inputs so candidates never re-parse CAD."""
    ws = hub.ws
    if not hub.current() or not model.reviewed(ws):
        raise ExperimentError("工程模型尚未确认或资料已变动，请先核对并确认后再冻结实验", status="needs_input", code="unconfirmed_model")
    layout = ws.read_ir("layout")
    process = ws.read_ir("process")
    base_params = ws.read_ir("params") or {}
    build = ws.read_ir("build") or {}
    if not layout or not process or not base_params:
        raise ExperimentError("工程缺少已解析的 layout/process/params IR", status="needs_input", code="missing_ir")

    gate = hub.verify(scenarios[0]["profile"])
    if not gate["ok"]:
        raise ExperimentError(gate.get("error") or "实验基准未通过工程核验", status="needs_input", code="unconfirmed_model")
    geometry = hub.geometry_check(layout)
    ledger = hub.ledger()
    conf = model.saved_design(ws)
    confirmed_rev = conf.get("revision") or "reviewed"
    source_key = model.source_key(ws)
    manifest = ws.load_manifest()

    profiles_frozen: dict[str, dict[str, Any]] = {}
    for sc in scenarios:
        pname = sc["profile"]
        if pname == "baseline" and pname not in ws.list_profiles():
            profiles_frozen[pname] = {}
        else:
            profiles_frozen[pname] = ws.profile_overrides(pname)

    first_prof = scenarios[0]["profile"]
    eff_params, prov = compute_param_provenance(
        base_params,
        (conf.get("design") or {}).get("params") or {},
        profiles_frozen.get(first_prof, {}),
        {},
    )
    rt = tool_runtime_version()
    input_refs = []
    for entry, path in model.sources(ws):
        input_refs.append(
            {
                "path": entry["path"],
                "plugin": entry.get("plugin"),
                "role": entry.get("role", "primary"),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size_bytes": path.stat().st_size,
            }
        )

    body = {
        "source_key": source_key,
        "confirmed_revision": confirmed_rev,
        "layout_digest": model.digest(layout),
        "process_digest": model.digest(process),
        "params_digest": model.digest(base_params),
        "base_params": base_params,
        "package_sha256": rt["package_sha256"],
        "effective_params": eff_params,
        "param_provenance": prov,
        "tool_version": __version__,
        "engine_version": "2.2.0",
        "dependencies": rt.get("dependencies", {}),
        "input_refs": input_refs,
        "layout": layout,
        "process": process,
        "profiles": profiles_frozen,
        "strategies": {p.stem: ws.read_json(p) for p in sorted((ws.experiments_dir / "_strategies").glob("*.json"))
                       if p.is_file() and not p.is_symlink()},
        "ledger": ledger,
        "geometry_check": geometry,
        "warnings": list(build.get("warnings", [])),
    }
    body["snapshot_digest"] = model.digest(body)
    return body


def _default_objectives(process: dict[str, Any]) -> list[dict[str, Any]]:
    rules = process.get("rules") or {}
    if rules.get("loading_fleet"):
        return [
            {"metric_id": "system_clear_s", "direction": "min", "unit": "s", "priority": 1},
            {"metric_id": "max_batch_overtime_s", "direction": "min", "unit": "s", "priority": 2},
            {"metric_id": "in_shift_complete_truck_boxes", "direction": "max", "unit": "boxes", "priority": 3},
            {"metric_id": "dispatch_overflow_count", "direction": "min", "unit": "pallets", "priority": 4},
        ]
    return [
        {"metric_id": "system_clear_s", "direction": "min", "unit": "s", "priority": 1},
        {"metric_id": "in_shift_handover_boxes", "direction": "max", "unit": "boxes", "priority": 2},
    ]


def check_experiment_freshness(hub, exp_id: str) -> dict[str, Any]:
    """Compare frozen experiment spec against current project revision, source key, and profiles."""
    ws = hub.ws
    edir = experiment_dir(ws, exp_id)
    spec = ws.read_json(edir / "spec.json")
    if not spec:
        raise ExperimentError(f"未找到实验 {exp_id}", status="failed", code="experiment_not_found")
    snap = load_snapshot(ws, exp_id, spec["snapshot_digest"])
    reasons: list[str] = []
    cur_rev = model.saved_design(ws).get("revision") or "reviewed"
    if cur_rev != spec["base_revision"]:
        reasons.append(f"确认版本已变更为 {cur_rev}（实验冻结于 {spec['base_revision']}）")
    cur_src = model.source_key(ws)
    if cur_src != spec.get("source_key"):
        reasons.append("原始资料或清单已发生变化")
    for sc in spec.get("scenarios", []):
        pname = sc["profile"]
        frozen_p = (snap.get("profiles") or {}).get(pname, {})
        cur_p = ws.profile_overrides(pname) if pname == "baseline" or pname in ws.list_profiles() else None
        if cur_p != frozen_p:
            reasons.append(f"工况 {pname} 内容已变化")
    if hub.ledger() != (snap.get("ledger") or {}):
        reasons.append("需求台账或待确认问题已变化")
    return {
        "experiment_id": exp_id,
        "stale": bool(reasons),
        "reasons": reasons,
        "current_revision": cur_rev,
        "frozen_revision": spec["base_revision"],
    }


def load_snapshot(ws, exp_id: str, snapshot_digest: str) -> dict[str, Any]:
    edir = experiment_dir(ws, exp_id)
    p = edir / "snapshots" / f"{snapshot_digest}.json"
    snap = ws.read_json(p)
    if not snap:
        raise ExperimentError(f"实验快照缺失: {snapshot_digest}", status="failed", code="missing_snapshot")
    if "base_params" in snap:
        actual = model.digest({k: v for k, v in snap.items() if k != "snapshot_digest"})
    else:
        # Legacy snapshots only covered a projection. Preserve access to history.
        actual = model.digest([snap[k] for k in (
            "source_key", "confirmed_revision", "layout_digest", "process_digest",
            "params_digest", "profiles", "ledger", "geometry_check",
        )])
        if any(model.digest(snap[k]) != snap[k + "_digest"] for k in ("layout", "process")):
            actual = None
    if actual != snapshot_digest or snap.get("snapshot_digest") != snapshot_digest:
        raise ExperimentError("冻结快照内容与摘要不一致", status="conflict", code="snapshot_corrupt")
    return snap


def require_current_engine(snapshot):
    if snapshot.get("package_sha256") != tool_runtime_version()["package_sha256"]:
        raise ExperimentError("实验使用旧版工具，请重新冻结后运行", status="conflict", code="stale_engine")


def _mutable(state):
    if state["status"] == "archived":
        raise ExperimentError("实验已归档，仅允许读取", status="conflict", code="experiment_archived")


def load_experiment_spec(ws, exp_id: str) -> dict[str, Any]:
    edir = experiment_dir(ws, exp_id)
    spec = ws.read_json(edir / "spec.json")
    if not spec:
        raise ExperimentError(f"未找到实验: {exp_id}", status="failed", code="experiment_not_found")
    return spec


def load_experiment_state(ws, exp_id: str) -> dict[str, Any]:
    edir = experiment_dir(ws, exp_id)
    state = ws.read_json(edir / "checkpoints" / "state.json")
    if not state:
        raise ExperimentError(f"实验状态台账缺失: {exp_id}", status="failed", code="missing_checkpoint")
    return state


def _save_experiment_state_unlocked(ws, edir: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = _now_iso()
    ws.write_json(edir / "checkpoints" / "state.json", state)


def _check_storage_budget(ws, budget: dict[str, Any]) -> None:
    max_mb = float(budget.get("max_storage_mb", 512.0))
    usage = shutil.disk_usage(ws.root)
    free_mb = usage.free / 1048576.0
    if free_mb < max(32.0, min(64.0, max_mb * 0.1)):
        raise ExperimentError(
            f"磁盘可用空间不足（剩余 {free_mb:.1f} MB），已中止实验写入",
            status="failed",
            code="insufficient_storage",
        )


def _canonical_candidate_digest(
    snapshot_digest: str,
    layer: str,
    strategy: str,
    strategy_version: str,
    strategy_params: dict[str, Any],
    rule_overrides: dict[str, Any],
    resource_overrides: dict[str, Any],
    scenarios: list[str],
    seeds: list[int],
) -> str:
    return model.digest(
        {
            "snapshot_digest": snapshot_digest,
            "layer": layer,
            "strategy": strategy,
            "strategy_version": strategy_version,
            "strategy_params": strategy_params,
            "rule_overrides": rule_overrides,
            "resource_overrides": resource_overrides,
            "scenarios": sorted(scenarios),
            "seeds": sorted(seeds),
        }
    )


def validate_candidate_proposal(
    hub,
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
) -> tuple[bool, str | None, dict[str, Any]]:
    """Strictly validate a candidate proposal against frozen demand, Layer A/B bounds, and strategy support."""
    layer = proposal.get("layer", "A_strategy")
    if layer not in ("baseline", "A_strategy", "B_resource"):
        return False, f"非法优化层级: {layer}", {}

    strategy_id = str(proposal.get("strategy") or spec["baseline"]["strategy"])
    strategy_params = copy.deepcopy(proposal.get("strategy_params") or {})
    rule_overrides = copy.deepcopy(proposal.get("rule_overrides") or {})
    resource_overrides = copy.deepcopy(proposal.get("resource_overrides") or {})

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", strategy_id):
        return False, "非法策略编号", {}
    # Check strategy availability (builtin or custom declarative/registered strategy)
    st_info = hub.registry.plugin_status(strategy_id)
    if st_info["status"] != "ready":
        # Allow experiment-local strategy definitions validated in P8
        from cad2sim.plugins.strategies.policies import is_registered_strategy_or_extension

        if strategy_id not in snapshot.get("strategies", {}):
            return False, f"策略不可用或未注册: {strategy_id} ({st_info.get('status')})", {}
        local = snapshot["strategies"][strategy_id]
        strat_version = local.get("version", "1.0.0")
        strat_digest = model.digest([local, strategy_params])
    else:
        cls = hub.registry._plugins[strategy_id]
        if cls.manifest.kind != "strategy":
            return False, f"插件 {strategy_id} 不是策略插件", {}
        if strategy_params and cls.manifest.settings_schema:
            try:
                jsonschema.validate(instance=strategy_params, schema=cls.manifest.settings_schema)
            except jsonschema.ValidationError as exc:
                return False, f"策略参数不符合契约（{strategy_id}）: {exc.message}", {}
        strat_version = cls.manifest.version
        from cad2sim.plugins.strategies.policies import strategy_code_digest
        strat_digest = model.digest([strategy_code_digest(cls), strategy_params])

    from cad2sim.plugins.strategies.policies import resolve_strategy_instance, infer_engine_mode
    try:
        inst = resolve_strategy_instance(hub, strategy_id, strategy_params, frozen=snapshot.get("strategies"))
        mode = infer_engine_mode(snapshot["process"])
        if mode not in getattr(inst, "supported_engines", (mode,)):
            return False, f"策略 {strategy_id} 不支持 {mode}", {}
        if rule_overrides.get("lane_release_max_wait_s") is not None and rule_overrides["lane_release_max_wait_s"] <= 0:
            return False, "放行等待时间必须为正数", {}
    except (ValueError, TypeError) as exc:
        return False, str(exc), {}

    # Validate forbidden rule keys
    for rk in rule_overrides:
        if rk in FORBIDDEN_RULE_KEYS:
            return False, f"禁止通过候选覆盖修改冻结业务规则字段: rules.{rk}", {}
        if rk == "batch_count":
            return False, "禁止篡改冻结批次数 rules.batch_count", {}

    # Validate Layer A (strategy-only) strictly blocks resource mutations
    layer_a = spec["allowed_changes"]["layer_a_strategy"]
    if layer != "baseline" and layer_a.get("strategies") and strategy_id not in layer_a["strategies"]:
        return False, f"当前实验未授权策略 {strategy_id}", {}
    if layer != "baseline":
        settings = {}
        if st_info["status"] != "ready":
            settings.update(local.get("policies") or {})
        settings.update(strategy_params)
        settings.update(rule_overrides)
        for hook in ("batch", "admission", "sku", "palletizer", "agv_dispatch", "lane_release"):
            default = {"batch": "volume_split", "lane_release": "immediate"}.get(hook, "default")
            if settings.get(hook + "_policy", default) != default:
                if hook not in layer_a["hooks"] or (hook == "batch" and not layer_a["allow_batch_rebalance"]):
                    return False, f"当前实验未授权调整 {hook} 策略", {}
    if layer in ("baseline", "A_strategy"):
        if resource_overrides:
            return False, f"Layer A 固定资源层禁止修改资源参数: {sorted(resource_overrides)}", {}
        allowed_a_rules = set(ALLOWED_LAYER_A_RULE_KEYS)
        extra_a = set((spec.get("allowed_changes") or {}).get("layer_a_strategy", {}).get("rule_fields") or [])
        allowed_a_rules |= extra_a - {k.removeprefix("rules.") for k in KNOWN_RESOURCE_FIELDS}
        for rk in rule_overrides:
            if rk not in allowed_a_rules:
                return False, f"Layer A 不允许修改规则字段: rules.{rk}", {}
        if rule_overrides.get("batch_policy") and rule_overrides.get("batch_policy") != "volume_split":
            if not (spec.get("allowed_changes") or {}).get("layer_a_strategy", {}).get("allow_batch_rebalance", True):
                return False, "当前实验未授权调整分批策略（需要业务确认）", {}
    elif layer == "B_resource":
        lb = (spec.get("allowed_changes") or {}).get("layer_b_resources") or {}
        if not lb.get("enabled", False):
            return False, "当前实验未授权进入 Layer B 资源调整层", {}
        bounds_by_field = {b["field"]: b for b in (lb.get("fields") or [])}
        if not resource_overrides:
            return False, "Layer B 候选必须显式声明至少一项资源覆盖 resource_overrides", {}
        for rk in rule_overrides:
            if f"rules.{rk}" in bounds_by_field:
                return False, f"有界资源 rules.{rk} 必须通过 resource_overrides 校验范围", {}
            if rk not in ALLOWED_LAYER_A_RULE_KEYS:
                return False, f"Layer B 不允许修改未授权规则字段: rules.{rk}", {}
        for field, val in resource_overrides.items():
            # Block forbidden prefixes
            clean_p = field.removeprefix("params.")
            if any(clean_p == pref or clean_p.startswith(pref + ".") for pref in FORBIDDEN_PARAM_PREFIXES):
                return False, f"禁止篡改冻结业务字段: {field}", {}
            if field not in KNOWN_RESOURCE_FIELDS or field not in bounds_by_field:
                return False, f"资源字段 {field} 不在用户获准范围 allowed_changes.layer_b_resources 内", {}
            b = bounds_by_field[field]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                return False, f"资源字段 {field} 取值必须为有限数值: {val!r}", {}
            if b["value_type"] == "integer":
                if not isinstance(val, int) and not float(val).is_integer():
                    return False, f"整数资源字段 {field} 不允许连续小数值: {val}", {}
                val = int(val)
                resource_overrides[field] = val
            if val < float(b["min"]) - 1e-9 or val > float(b["max"]) + 1e-9:
                return False, f"资源字段 {field}={val} 超出授权范围 [{b['min']}, {b['max']}]", {}
            if b.get("allowed_values") and val not in b["allowed_values"]:
                return False, f"资源字段 {field}={val} 不在允许离散值 {b['allowed_values']} 中", {}
            step = float(b["step"])
            if step > 0:
                rem = abs((val - float(b["min"])) / step - round((val - float(b["min"])) / step))
                if rem > 1e-6:
                    return False, f"资源字段 {field}={val} 不符合离散步长 {step}", {}

        # Physical resource sum & fleet consistency checks for dual-line shipping
        base_params = snapshot.get("effective_params") or {}
        base_rules = (snapshot.get("process") or {}).get("rules") or {}
        eff_agv = int(resource_overrides.get("params.agv.count", _get_dotted(base_params, "agv.count", 0) or 0))
        eff_load = resource_overrides.get("rules.loading_fleet", base_rules.get("loading_fleet"))
        eff_dir = resource_overrides.get("rules.direct_fleet", base_rules.get("direct_fleet"))
        if eff_load is not None and eff_dir is not None:
            if int(eff_load) < 1 or int(eff_dir) < 1 or eff_agv <= int(eff_load) + int(eff_dir):
                return (
                    False,
                    f"三组专职车队配置非法：agv.count={eff_agv} 必须大于 loading_fleet({eff_load}) + direct_fleet({eff_dir}) 且配零区至少 1 台",
                    {},
                )
            # Verify road network has enough unique starting nodes for agv.count!
            road_nodes = (snapshot.get("layout") or {}).get("road_network", {}).get("nodes") or []
            homes = [n["id"] for n in road_nodes if n.get("home")]
            extra = list(base_rules.get("extra_starts") or [])
            non_leaf = [n["id"] for n in road_nodes if not n.get("leaf") and n["id"] not in set(homes) | set(extra)]
            if len(homes) + len(extra) + len(non_leaf) < eff_agv:
                return False, f"路网可用起点不足以承载 agv.count={eff_agv}", {}

    scenarios = list(proposal.get("scenarios") or [s["scenario_id"] for s in spec["scenarios"]])
    valid_sc = {s["scenario_id"] for s in spec["scenarios"]}
    unknown_sc = [s for s in scenarios if s not in valid_sc]
    if unknown_sc:
        return False, f"未知工况编号: {unknown_sc}", {}
    seeds = [int(s) for s in (proposal.get("seeds") or spec["seeds"])]
    if not seeds:
        return False, "候选必须指定至少一个随机种子", {}

    if len(set(seeds)) != len(seeds) or len(set(scenarios)) != len(scenarios):
        return False, "候选工况或种子重复", {}
    # Compute changed fields vs baseline
    changed: list[str] = []
    if strategy_id != spec["baseline"]["strategy"]:
        changed.append(f"strategy={strategy_id}")
    for k, v in sorted(strategy_params.items()):
        changed.append(f"strategy_params.{k}={v}")
    for k, v in sorted(rule_overrides.items()):
        changed.append(f"rules.{k}={v}")
    for k, v in sorted(resource_overrides.items()):
        changed.append(f"{k}={v}")

    canonical_digest = _canonical_candidate_digest(
        spec["snapshot_digest"],
        layer,
        strategy_id,
        strat_version,
        strategy_params,
        rule_overrides,
        resource_overrides,
        scenarios,
        seeds,
    )
    normalized = {
        "layer": layer,
        "strategy": strategy_id,
        "strategy_version": strat_version,
        "strategy_digest": strat_digest,
        "strategy_params": strategy_params,
        "rule_overrides": rule_overrides,
        "resource_overrides": resource_overrides,
        "scenarios": scenarios,
        "seeds": seeds,
        "canonical_config_digest": canonical_digest,
        "changed_fields": changed,
        "parent_candidate_id": proposal.get("parent_candidate_id"),
        "round": int(proposal.get("round", 0)),
        "hypothesis": str(proposal.get("hypothesis") or ""),
        "rationale": str(proposal.get("rationale") or ""),
    }
    return True, None, normalized


def create_experiment(
    hub,
    *,
    name: str = "",
    base_revision: str | None = None,
    scenarios: list[dict[str, Any]] | None = None,
    seeds: list[int] | None = None,
    verification_seeds: list[int] | None = None,
    baseline_strategy: str | None = None,
    baseline_profile: str | None = None,
    goal_constraints: list[dict[str, Any]] | None = None,
    objectives: list[dict[str, Any]] | None = None,
    allowed_changes: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    searcher_id: str = "deterministic-layered-v1",
    searcher_version: str = "1.0.0",
    experiment_id: str | None = None,
) -> dict[str, Any]:
    """Freeze confirmed project state and create an isolated experiment ledger."""
    ws = hub.ws
    if not hub.current() or not model.reviewed(ws):
        raise ExperimentError("工程尚未确认，请先 confirm_design 后再创建冻结实验", status="needs_input", code="unconfirmed_model")
    conf = model.saved_design(ws)
    cur_rev = conf.get("revision") or "reviewed"
    if base_revision and base_revision != cur_rev:
        raise ExperimentError(
            f"基线版本不匹配：请求 {base_revision}，当前确认版本为 {cur_rev}",
            status="conflict",
            code="stale_base_revision",
            data={"expected_revision": cur_rev, "provided_revision": base_revision},
        )
    manifest = ws.load_manifest()
    prof = baseline_profile or manifest.get("active_profile", "baseline")
    strat = baseline_strategy or manifest.get("strategy", "fifo-default")
    sc_list = list(scenarios or [{"scenario_id": prof, "profile": prof, "service_noise": 0.0, "weight": 1.0}])
    seed_list = [int(s) for s in (seeds or [int((ws.read_ir("params") or {}).get("seed", 1))])]
    ver_seeds = [int(s) for s in (verification_seeds or [])]
    if set(seed_list) & set(ver_seeds) or len(set(ver_seeds)) != len(ver_seeds):
        raise ExperimentError("复核种子不得重复或与搜索种子重叠", code="duplicate_input")
    merged_budget = dict(DEFAULT_BUDGET, **(budget or {}))
    _check_storage_budget(ws, merged_budget)

    if len(set(seed_list)) != len(seed_list) or len({s.get("scenario_id") for s in sc_list}) != len(sc_list):
        raise ExperimentError("工况编号和种子各自必须唯一", code="duplicate_input")
    snapshot = build_frozen_snapshot(hub, sc_list)
    process = snapshot["process"]
    eff_params = snapshot["effective_params"]
    workload_digest = model.digest(
        {
            "demand": eff_params.get("demand", {}),
            "shift_hours": eff_params.get("shift_hours"),
            "window_hours": (process.get("rules") or {}).get("window_hours"),
            "batch_count": (process.get("rules") or {}).get("batch_count"),
        }
    )

    eff_allowed = {
        "layer_a_strategy": {
            "strategies": [],
            "hooks": ["admission", "batch", "sku", "palletizer", "agv_dispatch", "lane_release"],
            "rule_fields": [],
            "allow_batch_rebalance": True,
        },
        "layer_b_resources": {
            "enabled": False,
            "fields": [],
            "constraints": [],
            "cost_model": None,
            "energy_model": None,
        },
    }
    if allowed_changes:
        if "layer_a_strategy" in allowed_changes:
            eff_allowed["layer_a_strategy"].update(allowed_changes["layer_a_strategy"] or {})
        if "layer_b_resources" in allowed_changes:
            eff_allowed["layer_b_resources"].update(allowed_changes["layer_b_resources"] or {})

    for bound in eff_allowed["layer_b_resources"]["fields"]:
        if bound["min"] > bound["max"]:
            raise ExperimentError("资源范围下限不得大于上限", code="invalid_input")
    if eff_allowed["layer_b_resources"].get("constraints"):
        raise ExperimentError("尚不支持额外资源约束，请使用字段边界与目标约束", status="unsupported")
    created_at = _now_iso()
    exp_id = experiment_id or (
        "exp-"
        + model.digest(
            [ws.root.name, cur_rev, snapshot["snapshot_digest"], sc_list, seed_list, created_at, os.getpid()]
        )[:12]
    )
    edir = experiment_dir(ws, exp_id)

    spec = {
        "schema_version": "1.0.0",
        "experiment_id": exp_id,
        "project_id": ws.root.name,
        "name": name or f"实验 {exp_id}",
        "base_revision": cur_rev,
        "source_key": snapshot["source_key"],
        "snapshot_digest": snapshot["snapshot_digest"],
        "workload_digest": workload_digest,
        "scenarios": sc_list,
        "seeds": seed_list,
        "verification_seeds": ver_seeds,
        "baseline": {
            "strategy": strat,
            "profile": prof,
            "strategy_params": manifest.get("strategy_params", {}) if strat == manifest.get("strategy") else {},
            "rule_overrides": {},
            "run_id": None,
        },
        "goal_constraints": list(goal_constraints or []),
        "objectives": list(objectives or _default_objectives(process)),
        "allowed_changes": eff_allowed,
        "budget": merged_budget,
        "searcher_id": searcher_id,
        "searcher_version": searcher_version,
        "created_at": created_at,
    }
    issues = validate_document("experiment", spec)
    if issues:
        raise ExperimentError(
            f"实验契约校验失败: {issues[0].path} {issues[0].message}",
            status="failed",
            code="invalid_input",
        )

    # Create baseline candidate automatically (round=0, layer='baseline')
    ok_b, err_b, norm_b = validate_candidate_proposal(
        hub,
        spec,
        snapshot,
        {
            "layer": "baseline",
            "strategy": strat,
            "strategy_params": spec["baseline"]["strategy_params"],
            "round": 0,
            "hypothesis": "冻结当前已确认配置作为固定对照基准",
            "rationale": "统一执行器与口径基准复算",
        },
    )
    if not ok_b:
        raise ExperimentError(f"基准配置校验失败: {err_b}", status="failed", code="invalid_baseline")

    base_cand_id = "cand-baseline"
    base_cand = {
        "candidate_id": base_cand_id,
        "canonical_config_digest": norm_b["canonical_config_digest"],
        "proposal_ids": ["prop-baseline"],
        "parent_candidate_id": None,
        "round": 0,
        "layer": "baseline",
        "scenarios": norm_b["scenarios"],
        "seeds": norm_b["seeds"],
        "strategy": norm_b["strategy"],
        "strategy_version": norm_b["strategy_version"],
        "strategy_digest": norm_b["strategy_digest"],
        "strategy_params": norm_b["strategy_params"],
        "rule_overrides": norm_b["rule_overrides"],
        "resource_overrides": norm_b["resource_overrides"],
        "hypothesis": norm_b["hypothesis"],
        "rationale": norm_b["rationale"],
        "changed_fields": [],
        "unchanged_summary": {
            "base_revision": cur_rev,
            "workload_digest": workload_digest[:16],
        },
        "status": "queued",
        "rejection_reason": None,
    }

    with ws.write_lock():
        if edir.exists():
            raise ExperimentError(f"实验编号已存在: {exp_id}", status="conflict", code="duplicate_experiment")
        for sub in ("snapshots", "candidates", "checkpoints", "artifacts"):
            (edir / sub).mkdir(parents=True, exist_ok=True)
        ws.write_json(edir / "snapshots" / f"{snapshot['snapshot_digest']}.json", snapshot)
        ws.write_json(edir / "spec.json", spec)
        ws.write_json(edir / "candidates" / f"{base_cand_id}.json", base_cand)
        state = {
            "experiment_id": exp_id,
            "version": 1,
            "status": "created",
            "round": 0,
            "baseline_candidate_id": base_cand_id,
            "candidates": {base_cand_id: base_cand},
            "canonical_index": {norm_b["canonical_config_digest"]: base_cand_id},
            "proposals": [
                {
                    "proposal_id": "prop-baseline",
                    "candidate_id": base_cand_id,
                    "status": "accepted",
                    "deduplicated": False,
                    "round": 0,
                    "layer": "baseline",
                    "hypothesis": base_cand["hypothesis"],
                }
            ],
            "attempts": {},
            "pending_candidates": [base_cand_id],
            "finished_candidates": [],
            "budget_used": {
                "candidates_evaluated": 0,
                "solves": 0,
                "wall_seconds": 0.0,
            },
            "searcher_state": {
                "round": 0,
                "no_improve_rounds": 0,
                "best_primary": None,
                "explored_digests": [],
                "explored_space_exhausted": False,
                "round_history": [],
                "seed_state": {"search_seeds": seed_list, "verification_seeds": ver_seeds},
            },
            "stop_reason": None,
            "selected_candidate_id": None,
            "adoption_draft_id": None,
            "request_ids": {},
            "created_at": created_at,
            "updated_at": created_at,
        }
        _save_experiment_state_unlocked(ws, edir, state)

    return {
        "experiment_id": exp_id,
        "base_revision": cur_rev,
        "snapshot_digest": snapshot["snapshot_digest"],
        "workload_digest": workload_digest,
        "baseline_candidate_id": base_cand_id,
        "version": 1,
        "spec": spec,
    }


def propose_candidates(
    hub,
    experiment_id: str,
    proposals: list[dict[str, Any]],
    *,
    expected_version: int | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Validate, canonicalize, deduplicate, and record candidate proposals without executing them."""
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)
    snapshot = load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    require_current_engine(snapshot)
    req_hash = model.digest([experiment_id, proposals])

    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        _mutable(state)
        if state["status"] in ("running", "paused"):
            raise ExperimentError("实验运行中或已暂停，不能追加候选", status="conflict", code="experiment_busy")
        if request_id and request_id in state.get("request_ids", {}):
            prev = state["request_ids"][request_id]
            if prev["payload_hash"] == req_hash:
                return dict(prev["result"], idempotent_replay=True)
            raise ExperimentError(
                f"重复 request_id={request_id} 携带不同提案内容",
                status="conflict",
                code="request_id_conflict",
            )
        if expected_version is not None and state["version"] != expected_version:
            raise ExperimentError(
                f"实验版本冲突：期望 {expected_version}，当前 {state['version']}",
                status="conflict",
                code="version_conflict",
                data={"expected_version": expected_version, "current_version": state["version"]},
            )

        accepted: list[dict[str, Any]] = []
        deduplicated: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        for idx, prop in enumerate(proposals):
            prop_id = f"prop-{state['version']}-{len(state['proposals']) + 1}"
            ok, reason, norm = validate_candidate_proposal(hub, spec, snapshot, prop)
            if not ok:
                cand_id = f"cand-rej-{len(state['candidates']) + 1:03d}"
                rej_rec = {
                    "candidate_id": cand_id,
                    "canonical_config_digest": model.digest(["invalid", prop, prop_id]),
                    "proposal_ids": [prop_id],
                    "parent_candidate_id": prop.get("parent_candidate_id"),
                    "round": int(prop.get("round", state["round"])),
                    "layer": prop.get("layer", "A_strategy") if prop.get("layer") in ("baseline", "A_strategy", "B_resource") else "A_strategy",
                    "scenarios": [s["scenario_id"] for s in spec["scenarios"]],
                    "seeds": list(spec["seeds"]),
                    "strategy": str(prop.get("strategy") or spec["baseline"]["strategy"]),
                    "strategy_params": prop.get("strategy_params") or {},
                    "rule_overrides": prop.get("rule_overrides") or {},
                    "resource_overrides": prop.get("resource_overrides") or {},
                    "hypothesis": str(prop.get("hypothesis") or ""),
                    "rationale": str(prop.get("rationale") or ""),
                    "changed_fields": [],
                    "status": "invalid",
                    "rejection_reason": reason,
                }
                state["candidates"][cand_id] = rej_rec
                ws.write_json(edir / "candidates" / f"{cand_id}.json", rej_rec)
                state["proposals"].append(
                    {
                        "proposal_id": prop_id,
                        "candidate_id": cand_id,
                        "status": "rejected",
                        "deduplicated": False,
                        "reason": reason,
                        "round": rej_rec["round"],
                        "layer": rej_rec["layer"],
                    }
                )
                rejected.append({"proposal_id": prop_id, "candidate_id": cand_id, "reason": reason})
                continue

            cdig = norm["canonical_config_digest"]
            existing_id = state["canonical_index"].get(cdig)
            if existing_id:
                existing = state["candidates"][existing_id]
                existing.setdefault("proposal_ids", []).append(prop_id)
                ws.write_json(edir / "candidates" / f"{existing_id}.json", existing)
                state["proposals"].append(
                    {
                        "proposal_id": prop_id,
                        "candidate_id": existing_id,
                        "status": "deduplicated",
                        "deduplicated": True,
                        "round": norm["round"],
                        "layer": norm["layer"],
                        "hypothesis": norm["hypothesis"],
                    }
                )
                deduplicated.append(
                    {
                        "proposal_id": prop_id,
                        "candidate_id": existing_id,
                        "canonical_config_digest": cdig,
                    }
                )
                continue

            cand_id = f"cand-{cdig[:12]}"
            cand_rec = {
                "candidate_id": cand_id,
                "canonical_config_digest": cdig,
                "proposal_ids": [prop_id],
                "parent_candidate_id": norm["parent_candidate_id"] or state["baseline_candidate_id"],
                "round": norm["round"],
                "layer": norm["layer"],
                "scenarios": norm["scenarios"],
                "seeds": norm["seeds"],
                "strategy": norm["strategy"],
                "strategy_version": norm["strategy_version"],
                "strategy_digest": norm["strategy_digest"],
                "strategy_params": norm["strategy_params"],
                "rule_overrides": norm["rule_overrides"],
                "resource_overrides": norm["resource_overrides"],
                "hypothesis": norm["hypothesis"],
                "rationale": norm["rationale"],
                "changed_fields": norm["changed_fields"],
                "unchanged_summary": {
                    "base_revision": spec["base_revision"],
                    "workload_digest": spec["workload_digest"][:16],
                    "resources_locked": norm["layer"] in ("baseline", "A_strategy"),
                },
                "status": "queued",
                "rejection_reason": None,
            }
            state["candidates"][cand_id] = cand_rec
            state["canonical_index"][cdig] = cand_id
            state["pending_candidates"].append(cand_id)
            ws.write_json(edir / "candidates" / f"{cand_id}.json", cand_rec)
            state["proposals"].append(
                {
                    "proposal_id": prop_id,
                    "candidate_id": cand_id,
                    "status": "accepted",
                    "deduplicated": False,
                    "round": norm["round"],
                    "layer": norm["layer"],
                    "hypothesis": norm["hypothesis"],
                }
            )
            accepted.append(
                {
                    "proposal_id": prop_id,
                    "candidate_id": cand_id,
                    "layer": norm["layer"],
                    "changed_fields": norm["changed_fields"],
                    "canonical_config_digest": cdig,
                }
            )

        state["version"] += 1
        result = {
            "experiment_id": experiment_id,
            "version": state["version"],
            "accepted": accepted,
            "deduplicated": deduplicated,
            "rejected": rejected,
            "pending_count": len(state["pending_candidates"]),
        }
        if request_id:
            state.setdefault("request_ids", {})[request_id] = {
                "payload_hash": req_hash,
                "result": result,
            }
        _save_experiment_state_unlocked(ws, edir, state)
        return result


def _prepare_candidate_inputs(
    snapshot: dict[str, Any],
    spec: dict[str, Any],
    candidate: dict[str, Any],
    scenario_id: str,
    seed: int,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], float]:
    """Assemble isolated (layout, process, params, provenance, service_noise) from frozen snapshot + candidate."""
    sc = next(s for s in spec["scenarios"] if s["scenario_id"] == scenario_id)
    prof_name = sc["profile"]
    prof_override = (snapshot.get("profiles") or {}).get(prof_name, {})

    layout = copy.deepcopy(snapshot["layout"])
    process = copy.deepcopy(snapshot["process"])
    if "base_params" not in snapshot and prof_name != spec["scenarios"][0]["profile"]:
        raise ExperimentError("旧实验没有独立工况基准，请重新冻结后执行多工况对比")
    base_params = copy.deepcopy(snapshot.get("base_params", snapshot["effective_params"]))
    param_ov: dict[str, Any] = {"seed": int(seed)}
    rule_ov: dict[str, Any] = copy.deepcopy(candidate.get("rule_overrides") or {})

    for dotted, val in (candidate.get("resource_overrides") or {}).items():
        if dotted.startswith("params."):
            _set_dotted(param_ov, dotted.removeprefix("params."), val)
        elif dotted.startswith("rules."):
            rule_ov[dotted.removeprefix("rules.")] = copy.deepcopy(val)

    eff_params, prov = compute_param_provenance(
        base_params,
        {},
        prof_override,
        param_ov,
    )

    if rule_ov:
        process.setdefault("rules", {}).update(rule_ov)

    # Auto-assign unique extra_starts from non-leaf road nodes if Layer B increased agv.count
    if candidate.get("layer") == "B_resource" and (process.get("rules") or {}).get("loading_fleet"):
        rules = process["rules"]
        agv_n = int(_get_dotted(eff_params, "agv.count", 0))
        road_nodes = layout.get("road_network", {}).get("nodes") or []
        homes = [n["id"] for n in road_nodes if n.get("home")]
        extra = list(rules.get("extra_starts") or [])
        used = set(homes) | set(extra)
        if len(homes) + len(extra) < agv_n:
            for n in road_nodes:
                if len(homes) + len(extra) >= agv_n:
                    break
                if not n.get("leaf") and n["id"] not in used:
                    extra.append(n["id"])
                    used.add(n["id"])
            rules["extra_starts"] = extra

    return layout, process, eff_params, prov, float(sc.get("service_noise", 0.0))


def _local_strategy_changed(hub, candidate):
    sid = candidate["strategy"]
    if sid in hub.registry._plugins:
        return False
    local = hub.ws.read_json(hub.ws.experiments_dir / "_strategies" / f"{sid}.json")
    return model.digest([local, candidate.get("strategy_params") or {}]) != candidate["strategy_digest"]


def execute_single_attempt_pure(
    hub,
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    candidate: dict[str, Any],
    scenario_id: str,
    seed: int,
    *,
    retry_of: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Execute one isolated (candidate, scenario, seed) simulation + independent audit + diagnosis.

    NEVER writes to project IR, runs/, cache/verification.html, or root HTML!
    Returns (attempt_record, trace_with_snapshot_or_none, audit_report_or_none, diagnosis_or_none).
    """
    attempt_id = f"att-{candidate['candidate_id']}-{scenario_id}-s{seed}"
    started_at = _now_iso()
    t0 = time.perf_counter()

    try:
        layout, process, eff_params, provenance, noise = _prepare_candidate_inputs(
            snapshot, spec, candidate, scenario_id, seed
        )
        # Resolve strategy (builtin or controlled experiment strategy)
        from cad2sim.plugins.strategies.policies import (
            check_rule_hook_support,
            resolve_strategy_instance,
        )

        rule_ok, rule_unsup = check_rule_hook_support(process)
        if not rule_ok:
            wall = round(time.perf_counter() - t0, 4)
            return (
                {
                    "attempt_id": attempt_id,
                    "candidate_id": candidate["candidate_id"],
                    "scenario_id": scenario_id,
                    "seed": int(seed),
                    "run_id": None,
                    "status": "unsupported",
                    "wall_seconds": wall,
                    "internal_solves": 0,
                    "trace_digest": None,
                    "audit_ref": None,
                    "physically_valid": None,
                    "business_feasible": None,
                    "evidence_sufficient": None,
                    "metrics": {},
                    "hook_stats": {},
                    "error": rule_unsup,
                    "retry_of": retry_of,
                    "started_at": started_at,
                    "finished_at": _now_iso(),
                },
                None,
                None,
                None,
            )

        if "strategies" not in snapshot and snapshot.get("package_sha256") and _local_strategy_changed(hub, candidate):
            raise ExperimentError("工程策略内容与冻结候选不一致，请重新提案", code="strategy_changed")
        strat_obj = resolve_strategy_instance(
            hub,
            candidate["strategy"],
            candidate.get("strategy_params") or {},
            process=process,
            frozen=snapshot.get("strategies"),
        )
        # Check engine/hook support explicitly (never silently fall back!)
        if hasattr(strat_obj, "check_support"):
            supported, unsup_reason = strat_obj.check_support(layout, process, eff_params)
            if not supported:
                wall = round(time.perf_counter() - t0, 4)
                return (
                    {
                        "attempt_id": attempt_id,
                        "candidate_id": candidate["candidate_id"],
                        "scenario_id": scenario_id,
                        "seed": int(seed),
                        "run_id": None,
                        "status": "unsupported",
                        "wall_seconds": wall,
                        "internal_solves": 0,
                        "trace_digest": None,
                        "audit_ref": None,
                        "physically_valid": None,
                        "business_feasible": None,
                        "evidence_sufficient": None,
                        "metrics": {},
                        "hook_stats": {},
                        "error": unsup_reason,
                        "retry_of": retry_of,
                        "started_at": started_at,
                        "finished_at": _now_iso(),
                    },
                    None,
                    None,
                    None,
                )

        run_id = "exp-" + model.digest([spec["experiment_id"], attempt_id, candidate["canonical_config_digest"]])[:12]
        trace, snap_used = hub.evaluate_bundle(
            layout=layout,
            process=process,
            params=eff_params,
            geometry_check=snapshot.get("geometry_check"),
            ledger=snapshot.get("ledger") or {"requirements": [], "questions": []},
            strategy_id=candidate["strategy"],
            strategy_obj=strat_obj,
            profile_name=next(s["profile"] for s in spec["scenarios"] if s["scenario_id"] == scenario_id),
            service_noise=noise,
            run_id=run_id,
            model_revision=spec["base_revision"],
            overrides=candidate.get("resource_overrides") or {},
            build_key=snapshot["snapshot_digest"],
            warnings=snapshot.get("warnings") or [],
            write_verification_html=False,
        )
        trace_with_snap = dict(trace, snapshot=snap_used)
        audit = audit_experiment_run(
            trace_with_snap,
            baseline_snapshot=dict(snapshot, effective_params=deep_merge(
                snapshot.get("base_params", snapshot["effective_params"]),
                snapshot["profiles"][next(s["profile"] for s in spec["scenarios"] if s["scenario_id"] == scenario_id)],
            )),
            spec=spec,
            candidate_layer=candidate["layer"],
        )
        diag = diagnose_trace(trace_with_snap, snapshot=snap_used)
        wall = round(time.perf_counter() - t0, 4)
        trace_digest = model.digest([trace_with_snap, audit, diag])
        hook_stats = (trace.get("dispatch") or {}).get("hook_stats") or trace.get("hook_stats") or {}
        internal_solves = int((trace.get("dispatch") or {}).get("internal_solves", 1))
        status = "ok" if audit["physically_valid"] == "pass" else "failed"
        err_msg = None
        if status != "ok":
            fails = [c["check_id"] for c in audit["checks"] if c["status"] == "fail"]
            err_msg = f"独立实验审查未通过: {', '.join(fails)}"

        # Compute optional cost & energy metrics strictly when authorized models are supplied
        metrics_out = dict(diag["metrics"])
        _attach_cost_and_energy_metrics(metrics_out, spec, eff_params, process, trace_with_snap, f"attempt:{attempt_id}")

        attempt_rec = {
            "attempt_id": attempt_id,
            "candidate_id": candidate["candidate_id"],
            "scenario_id": scenario_id,
            "seed": int(seed),
            "run_id": run_id,
            "status": status,
            "wall_seconds": wall,
            "internal_solves": internal_solves,
            "trace_digest": trace_digest,
            "audit_ref": f"attempts/{attempt_id}.audit.json",
            "physically_valid": audit["physically_valid"],
            "business_feasible": audit["business_feasible"],
            "evidence_sufficient": audit["evidence_sufficient"],
            "metrics": metrics_out,
            "hook_stats": hook_stats,
            "param_provenance": provenance,
            "error": err_msg,
            "retry_of": retry_of,
            "started_at": started_at,
            "finished_at": _now_iso(),
        }
        return attempt_rec, trace_with_snap, audit, diag
    except Exception as exc:
        wall = round(time.perf_counter() - t0, 4)
        return (
            {
                "attempt_id": attempt_id,
                "candidate_id": candidate["candidate_id"],
                "scenario_id": scenario_id,
                "seed": int(seed),
                "run_id": None,
                "status": "failed",
                "wall_seconds": wall,
                "internal_solves": 1,
                "trace_digest": None,
                "audit_ref": None,
                "physically_valid": "fail",
                "business_feasible": "fail",
                "evidence_sufficient": "unverified",
                "metrics": {},
                "hook_stats": {},
                "error": str(exc),
                "retry_of": retry_of,
                "started_at": started_at,
                "finished_at": _now_iso(),
            },
            None,
            None,
            None,
        )


def _attach_cost_and_energy_metrics(
    metrics: dict[str, dict[str, Any]],
    spec: dict[str, Any],
    eff_params: dict[str, Any],
    process: dict[str, Any],
    trace: dict[str, Any],
    source_ref: str,
) -> None:
    """Attach resource count, optional cost, and optional energy metrics. Never fabricates 0 when models are absent!"""
    from cad2sim.quality.experiments import make_metric

    agv_n = len(trace.get("vehicles") or [])
    metrics["total_agv_count"] = make_metric(
        "total_agv_count",
        agv_n,
        unit="count",
        direction="min",
        time_window="static",
        source_ref=source_ref,
    )
    lb = (spec.get("allowed_changes") or {}).get("layer_b_resources") or {}
    cost_model = lb.get("cost_model")
    if isinstance(cost_model, dict) and cost_model.get("unit_costs"):
        unit_costs = cost_model["unit_costs"]
        currency = str(cost_model.get("currency", "CNY"))
        total_cost = 0.0
        missing_parts: list[str] = []
        rules = process.get("rules") or {}
        field_vals = {
            "params.agv.count": agv_n,
            "rules.loading_fleet": rules.get("loading_fleet", 0),
            "rules.direct_fleet": rules.get("direct_fleet", 0),
            "params.equipment.palletizer_bpm": _get_dotted(eff_params, "equipment.palletizer_bpm", 0),
            "params.equipment.depalletizer_bpm": _get_dotted(eff_params, "equipment.depalletizer_bpm", 0),
        }
        for k, uc in unit_costs.items():
            qty = field_vals.get(k, _get_dotted({"params": eff_params, "rules": rules}, k))
            if uc is None or not isinstance(qty, (int, float)):
                missing_parts.append(k)
            else:
                total_cost += float(qty) * float(uc)
        if missing_parts:
            metrics["total_cost"] = make_metric(
                "total_cost",
                None,
                unit=currency,
                direction="min",
                time_window=str(cost_model.get("period", "capital")),
                source_ref=source_ref,
                evidence_coverage="unverified",
                missing_reason=f"缺少成本单价: {', '.join(missing_parts)}",
            )
        else:
            metrics["total_cost"] = make_metric(
                "total_cost",
                round(total_cost, 2),
                unit=currency,
                direction="min",
                time_window=str(cost_model.get("period", "capital")),
                source_ref=source_ref,
            )
    else:
        metrics["total_cost"] = make_metric(
            "total_cost",
            None,
            unit="unknown",
            direction="min",
            time_window="unknown",
            source_ref=source_ref,
            evidence_coverage="unverified",
            missing_reason="未提供设备/运营单价模型，成本标为未知（不填零）",
        )

    energy_model = lb.get("energy_model")
    clear = (metrics.get("system_clear_s") or {}).get("value")
    if isinstance(energy_model, dict) and energy_model.get("agv_kw") is not None and clear is not None:
        agv_kw = float(energy_model["agv_kw"])
        idle_kw = float(energy_model.get("agv_idle_kw", 0.0))
        busy_s = sum(
            max(0.0, float(j["end"]) - float(j["start"]))
            for v in (trace.get("vehicles") or [])
            for j in (v.get("trips") or [])
        )
        clear_s = float((metrics.get("system_clear_s") or {}).get("value") or 0.0)
        idle_s = max(0.0, agv_n * clear_s - busy_s)
        kwh = (busy_s * agv_kw + idle_s * idle_kw) / 3600.0
        metrics["energy_kwh"] = make_metric(
            "energy_kwh",
            round(kwh, 4),
            unit="kWh",
            direction="min",
            time_window=f"clear:0..{round(clear_s, 2)}s",
            source_ref=source_ref,
        )
    else:
        metrics["energy_kwh"] = make_metric(
            "energy_kwh",
            None,
            unit="kWh",
            direction="min",
            time_window="unknown",
            source_ref=source_ref,
            evidence_coverage="unverified",
            missing_reason="未提供功率与能耗模型依据，能耗标为未知（不填零）",
        )


def commit_attempt_result(
    ws,
    experiment_id: str,
    attempt_rec: dict[str, Any],
    trace_with_snap: dict[str, Any] | None,
    audit_report: dict[str, Any] | None,
    diagnosis: dict[str, Any] | None,
) -> dict[str, Any]:
    """Atomically persist one attempt's evidence and update experiment checkpoint under short write lock."""
    edir = experiment_dir(ws, experiment_id)
    att_id = attempt_rec["attempt_id"]
    cand_id = attempt_rec["candidate_id"]
    att_dir = edir / "candidates" / "attempts"
    att_dir.mkdir(parents=True, exist_ok=True)

    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        _mutable(state)
        if state["attempts"].get(att_id, {}).get("status") == "ok":
            return state
        for kind, payload in (("trace", trace_with_snap), ("audit", audit_report),
                              ("diag", diagnosis), ("meta", attempt_rec)):
            if payload is not None:
                ws.write_json(att_dir / f"{att_id}.{kind}.json", payload)
        state["attempts"][att_id] = {
            k: v for k, v in attempt_rec.items() if k != "param_provenance"
        }
        state["budget_used"]["solves"] = int(state["budget_used"].get("solves", 0)) + int(
            attempt_rec.get("internal_solves", 0)
        )
        if not state.get("runner_pid"):
            state["budget_used"]["wall_seconds"] = round(
                float(state["budget_used"].get("wall_seconds", 0.0)) + float(attempt_rec.get("wall_seconds", 0.0)), 4
            )

        # Update candidate aggregate status once all its (scenario, seed) attempts are recorded
        cand = state["candidates"].get(cand_id)
        if cand:
            expected_ids = [
                f"att-{cand_id}-{sc}-s{sd}"
                for sc in cand["scenarios"]
                for sd in cand["seeds"]
            ]
            done_atts = [state["attempts"][aid] for aid in expected_ids if aid in state["attempts"]]
            if len(done_atts) == len(expected_ids):
                if all(a["status"] == "ok" for a in done_atts):
                    cand["status"] = "completed"
                elif all(a["status"] == "unsupported" for a in done_atts):
                    cand["status"] = "unsupported"
                    cand["rejection_reason"] = done_atts[0].get("error")
                else:
                    cand["status"] = "failed"
                    errs = [a["error"] for a in done_atts if a.get("error")]
                    cand["rejection_reason"] = "；".join(errs[:2]) if errs else "部分尝试失败"
                ws.write_json(edir / "candidates" / f"{cand_id}.json", cand)
                if cand_id in state["pending_candidates"]:
                    state["pending_candidates"].remove(cand_id)
                if cand_id not in state["finished_candidates"]:
                    state["finished_candidates"].append(cand_id)
                    state["budget_used"]["candidates_evaluated"] = int(
                        state["budget_used"].get("candidates_evaluated", 0)
                    ) + 1
        state["version"] += 1
        _save_experiment_state_unlocked(ws, edir, state)
        return state


def solve_bound(snapshot, candidate, scenario):
    if snapshot["process"].get("rules", {}).get("scheduler") != "dual_line":
        return 1
    local = snapshot.get("strategies", {}).get(candidate["strategy"], {})
    settings = {**local.get("policies", {}), **candidate.get("strategy_params", {})}
    return 4 if settings.get("base_algorithm", candidate["strategy"]) == "continuous" else 1


def run_experiment_queue(
    hub,
    experiment_id: str,
    *,
    candidate_ids: list[str] | None = None,
    max_workers: int | None = None,
    max_wall_seconds: float | None = None,
    reserve_solves: int = 0,
) -> dict[str, Any]:
    """Execute pending candidates sequentially (or bounded parallel via Windows spawn pool), honoring budget & pause."""
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)
    snapshot = load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    state = load_experiment_state(ws, experiment_id)
    budget = spec["budget"]
    _check_storage_budget(ws, budget)

    workers = max(1, min(int(max_workers or budget.get("max_workers", 1)), int(budget.get("max_workers", 1))))
    wall_limit = float(max_wall_seconds if max_wall_seconds is not None else budget["max_wall_seconds"])
    start = time.perf_counter()
    require_current_engine(snapshot)
    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        _mutable(state)
        if state["status"] == "paused":
            raise ExperimentError("实验当前处于暂停状态", status="conflict", code="experiment_paused")
        if state["status"] == "running" or state.get("runner_pid"):
            raise ExperimentError("实验正在运行或已暂停，请先核查状态", status="conflict", code="experiment_busy")
        pending = state["pending_candidates"]
        queue = list(dict.fromkeys(candidate_ids if candidate_ids is not None else pending))
        if set(queue) - state["candidates"].keys():
            raise ExperimentError("候选编号不存在", code="candidate_not_found")
        queue = [cid for cid in queue if cid in pending]
        baseline = state["baseline_candidate_id"]
        if queue and baseline in pending:
            queue = [baseline] + [cid for cid in queue if cid != baseline]
        if queue and state["candidates"][baseline]["status"] in ("failed", "unsupported") and baseline not in queue:
            raise ExperimentError("基准无效，请先重排基准", code="baseline_invalid")
        initial_wall = float(state["budget_used"].get("wall_seconds", 0.0))
        deadline = start + min(wall_limit, float(budget["max_wall_seconds"]) - initial_wall)
        state.update(status="running", runner_pid=os.getpid(), stop_reason=None)
        state["version"] += 1
        _save_experiment_state_unlocked(ws, edir, state)

    stop_reason = None
    pools = {}
    try:
        from multiprocessing import TimeoutError as PoolTimeout, get_context

        # Each slot owns one spawn worker. Kill only the timed-out worker, never
        # wait for an unbounded as_completed() or submit the entire queue at once.
        tasks = [(cid, sc, seed) for cid in queue for sc in state["candidates"][cid]["scenarios"]
                 for seed in state["candidates"][cid]["seeds"]
                 if f"att-{cid}-{sc}-s{seed}" not in state["attempts"]]
        while tasks:
            state = load_experiment_state(ws, experiment_id)
            if state["status"] == "paused":
                stop_reason = "user_paused"
                break
            left = int(budget["max_solves"]) - reserve_solves - state["budget_used"]["solves"]
            slots = int(budget["max_candidates"]) - state["budget_used"]["candidates_evaluated"]
            if time.perf_counter() >= deadline or min(slots, left) <= 0:
                stop_reason = "budget_exhausted"
                break
            _check_storage_budget(ws, budget)
            if sum(p.stat().st_size for p in edir.rglob("*") if p.is_file()) >= budget["max_storage_mb"] * 1048576:
                stop_reason = "budget_exhausted"
                break
            batch = []
            for cid, sc, seed in tasks[:workers]:
                if batch and cid != baseline and batch[0][0] == baseline:
                    break
                if len({cid, *(job[0] for job in batch)}) > slots:
                    break
                cand = state["candidates"][cid]
                # continuous can solve spread, compact and a mixed schedule.
                solves = solve_bound(snapshot, cand, sc)
                if solves > left:
                    break
                left -= solves
                slot = len(batch)
                if slot not in pools:
                    pools[slot] = get_context("spawn").Pool(1)
                launched = time.perf_counter()
                job = pools[slot].apply_async(_worker_execute_attempt,
                    (str(ws.root), spec, snapshot, cand, sc, seed, hub.allow_external))
                batch.append((cid, sc, seed, job, launched, _now_iso()))
            if not batch:
                stop_reason = "budget_exhausted"
                break
            del tasks[:len(batch)]
            for slot, (cid, sc, seed, job, launched, started_at) in enumerate(batch):
                limit = min(deadline, launched + float(budget["per_attempt_timeout_s"]))
                try:
                    outcome = job.get(timeout=max(0, limit - time.perf_counter()))
                except Exception as exc:
                    timeout = isinstance(exc, PoolTimeout)
                    pool = pools.pop(slot)
                    pool.terminate()
                    pool.join()
                    if timeout and deadline < launched + float(budget["per_attempt_timeout_s"]):
                        stop_reason = "budget_exhausted"
                        continue
                    outcome = (dict(
                        attempt_id=f"att-{cid}-{sc}-s{seed}", candidate_id=cid, scenario_id=sc, seed=seed,
                        run_id=None, status="timeout" if timeout else "failed",
                        wall_seconds=time.perf_counter() - launched, internal_solves=1, trace_digest=None,
                        audit_ref=None, physically_valid="fail", business_feasible="fail",
                        evidence_sufficient="unverified", metrics={}, hook_stats={},
                        error="单次求解超时" if timeout else str(exc), retry_of=None,
                        started_at=started_at, finished_at=_now_iso(),
                    ), None, None, None)
                state = commit_attempt_result(ws, experiment_id, *outcome)
                if cid == baseline and outcome[0]["status"] != "ok":
                    stop_reason = "baseline_invalid"
            if stop_reason:
                break
    except BaseException:
        stop_reason = "interrupted"
        raise
    finally:
        for pool in pools.values():
            pool.terminate()
            pool.join()
        with ws.write_lock():
            state = load_experiment_state(ws, experiment_id)
            state.pop("runner_pid", None)
            state["budget_used"]["wall_seconds"] = round(initial_wall + (time.perf_counter() - start), 4)
            if state["status"] != "paused":
                state["stop_reason"] = stop_reason
                if stop_reason == "baseline_invalid":
                    state["status"] = "failed"
                else:
                    state["status"] = "partial" if state["pending_candidates"] else "completed"
            state["version"] += 1
            _save_experiment_state_unlocked(ws, edir, state)
    return get_experiment_status(hub, experiment_id)


def _worker_execute_attempt(
    project_root: str,
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    candidate: dict[str, Any],
    scenario_id: str,
    seed: int,
    allow_external=False,
):
    """Top-level spawn-safe worker entrypoint for Windows multiprocessing."""
    from cad2sim.pipeline import Cad2SimHub

    hub = Cad2SimHub(Path(project_root), allow_external=allow_external)
    return execute_single_attempt_pure(hub, spec, snapshot, candidate, scenario_id, seed)


def requeue_failed_candidates(
    hub,
    experiment_id: str,
    candidate_ids: list[str],
    *,
    reason: str,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Explicitly requeue FAILED candidates (e.g. after infrastructure aborts) while archiving every old attempt.

    Old attempts are never deleted: they move to ``attempt_history`` with the stated reason. Only candidates whose
    status is ``failed`` may be requeued; completed / unsupported / invalid candidates are refused. The candidate
    budget is refunded for the requeued candidates (they will be re-counted on completion); consumed solves stay charged.
    """
    if not reason or not reason.strip():
        raise ExperimentError("重排失败候选必须说明理由", status="failed", code="invalid_input")
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    require_current_engine(load_snapshot(ws, experiment_id, load_experiment_spec(ws, experiment_id)["snapshot_digest"]))
    requeued: list[str] = []
    refused: list[dict[str, str]] = []
    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        if expected_version is not None and state["version"] != expected_version:
            raise ExperimentError("实验版本冲突", status="conflict", code="version_conflict")
        if state["status"] in ("paused", "archived", "running"):
            raise ExperimentError(
                f"实验当前状态 {state['status']} 不允许重排候选",
                status="conflict",
                code="experiment_not_runnable",
            )
        history = state.setdefault("attempt_history", [])
        for cid in candidate_ids:
            cand = state["candidates"].get(cid)
            if cand is None:
                refused.append({"candidate_id": cid, "reason": "候选不存在"})
                continue
            if cand.get("status") != "failed":
                refused.append({"candidate_id": cid, "reason": f"仅允许重排 failed 候选，当前为 {cand.get('status')}"})
                continue
            for aid, att in list(state["attempts"].items()):
                if att["candidate_id"] == cid:
                    archive = edir / "artifacts" / "retries" / f"{len(history):06d}"
                    archive.mkdir(parents=True, exist_ok=True)
                    for artifact in (edir / "candidates" / "attempts").glob(f"{aid}.*.json"):
                        shutil.copyfile(artifact, archive / artifact.name)
                    history.append(dict(att, archived_reason=reason.strip(), archived_at=_now_iso(),
                                        archive=archive.relative_to(edir).as_posix()))
                    del state["attempts"][aid]
            cand["status"] = "queued"
            cand["rejection_reason"] = None
            ws.write_json(edir / "candidates" / f"{cid}.json", cand)
            if cid in state["finished_candidates"]:
                state["finished_candidates"].remove(cid)
                state["budget_used"]["candidates_evaluated"] = max(
                    0, int(state["budget_used"].get("candidates_evaluated", 0)) - 1
                )
            if cid not in state["pending_candidates"]:
                state["pending_candidates"].append(cid)
            requeued.append(cid)
        if requeued:
            if state.get("stop_reason") in ("budget_exhausted", "baseline_invalid"):
                state["stop_reason"] = None
            state["status"] = "partial"
            state["version"] += 1
            _save_experiment_state_unlocked(ws, edir, state)
    return {
        "experiment_id": experiment_id,
        "requeued": requeued,
        "refused": refused,
        "reason": reason.strip(),
        "archived_attempts_total": len(state.get("attempt_history", [])),
    }


def get_experiment_status(hub, experiment_id: str) -> dict[str, Any]:
    """Read-only status summary with queue breakdown, remaining budget, freshness, and next steps."""
    ws = hub.ws
    spec = load_experiment_spec(ws, experiment_id)
    state = load_experiment_state(ws, experiment_id)
    freshness = check_experiment_freshness(hub, experiment_id)
    budget = spec["budget"]
    used = state["budget_used"]

    counts = Counter(c["status"] for c in state["candidates"].values())
    att_counts = Counter(a["status"] for a in state["attempts"].values())
    return {
        "experiment_id": experiment_id,
        "name": spec.get("name"),
        "status": state["status"],
        "version": state["version"],
        "round": state["round"],
        "stop_reason": state.get("stop_reason"),
        "stale": freshness["stale"],
        "stale_reasons": freshness["reasons"],
        "counts": {
            "total_candidates": len(state["candidates"]),
            "queued": counts.get("queued", 0),
            "running": counts.get("running", 0),
            "completed": counts.get("completed", 0),
            "failed": counts.get("failed", 0),
            "unsupported": counts.get("unsupported", 0),
            "invalid": counts.get("invalid", 0),
            "skipped": counts.get("skipped", 0),
            "attempts_by_status": dict(att_counts),
        },
        "budget": budget,
        "budget_used": used,
        "budget_remaining": {
            "candidates": max(0, int(budget["max_candidates"]) - int(used.get("candidates_evaluated", 0))),
            "solves": max(0, int(budget["max_solves"]) - int(used.get("solves", 0))),
            "wall_seconds": round(max(0.0, float(budget["max_wall_seconds"]) - float(used.get("wall_seconds", 0.0))), 2),
        },
        "selected_candidate_id": state.get("selected_candidate_id"),
        "adoption_draft_id": state.get("adoption_draft_id"),
        "pending_candidates": list(state["pending_candidates"]),
        "finished_candidates": list(state["finished_candidates"]),
    }


def pause_experiment(hub, experiment_id: str, *, expected_version: int | None = None, reason: str = "user_paused") -> dict[str, Any]:
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        if expected_version is not None and state["version"] != expected_version:
            raise ExperimentError("实验版本冲突", status="conflict", code="version_conflict")
        _mutable(state)
        if state["status"] in ("completed", "failed") and state.get("stop_reason") != "max_rounds":
            raise ExperimentError("实验已结束，无法暂停", status="conflict")
        state["status"] = "paused"
        state["stop_reason"] = reason
        state["version"] += 1
        _save_experiment_state_unlocked(ws, edir, state)
    return get_experiment_status(hub, experiment_id)


def verify_attempt_files(ws, edir, att):
    directory = edir / "candidates" / "attempts"
    aid = att["attempt_id"]
    try:
        tr, audit, diag = (ws.read_json(directory / f"{aid}.{suffix}.json")
                           for suffix in ("trace", "audit", "diag"))
        if not tr or not audit or not diag or model.digest([tr, audit, diag]) != att.get("trace_digest"):
            raise ExperimentError(f"尝试 {aid} 轨迹摘要不匹配或旧版证据不完整，请复算", code="attempt_corrupt")
        if tr.get("run_id") != att.get("run_id") or audit.get("physically_valid") != "pass":
            raise ExperimentError(f"尝试 {aid} 身份或审查无效", code="attempt_corrupt")
        return tr, audit, diag
    except (OSError, KeyError, TypeError) as exc:
        raise ExperimentError(f"尝试 {aid} 证据缺失", code="attempt_corrupt") from exc


def resume_experiment(hub, experiment_id: str, *, expected_version: int | None = None) -> dict[str, Any]:
    """Verify frozen snapshot and integrity of completed attempts before resuming pending work."""
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)
    # Verify snapshot exists and digest intact
    snap = load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    require_current_engine(snap)
    if snap.get("snapshot_digest") != spec["snapshot_digest"]:
        raise ExperimentError("冻结快照摘要损坏，无法恢复实验", status="conflict", code="corrupt_snapshot")

    quarantined: list[str] = []
    requeued: list[str] = []
    att_dir = edir / "candidates" / "attempts"

    with ws.write_lock():
        state = load_experiment_state(ws, experiment_id)
        if expected_version is not None and state["version"] != expected_version:
            raise ExperimentError("实验版本冲突", status="conflict", code="version_conflict")

        _mutable(state)
        if state.get("runner_pid"):
            from multiprocessing.connection import wait
            pid = state["runner_pid"]
            if os.name == "nt":
                import _winapi
                try:
                    handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
                except OSError as exc:
                    if exc.winerror == 5:
                        raise ExperimentError("无法确认执行进程已退出", status="conflict", code="experiment_busy") from exc
                    if exc.winerror != 87:
                        raise
                else:
                    try:
                        if not wait([handle], timeout=0):
                            raise ExperimentError("执行进程尚未退出", status="conflict", code="experiment_busy")
                    finally:
                        _winapi.CloseHandle(handle)
            else:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    raise ExperimentError("执行进程尚未退出", status="conflict", code="experiment_busy")
            state.pop("runner_pid")
        # Verify all completed attempts have intact trace/audit files; quarantine corrupted ones!
        for aid, att in list(state["attempts"].items()):
            if att.get("status") != "ok":
                continue
            tr_p = att_dir / f"{aid}.trace.json"
            aud_p = att_dir / f"{aid}.audit.json"
            if not tr_p.is_file() or not aud_p.is_file():
                quarantined.append(aid)
                del state["attempts"][aid]
                cid = att["candidate_id"]
                if cid in state["candidates"]:
                    state["candidates"][cid]["status"] = "queued"
                    if cid in state["finished_candidates"]:
                        state["finished_candidates"].remove(cid)
                    if cid not in state["pending_candidates"]:
                        state["pending_candidates"].append(cid)
                    requeued.append(cid)
                continue
            try:
                verify_attempt_files(ws, edir, att)
            except Exception:
                # Isolate corrupted files
                q_dir = edir / "artifacts" / "quarantine"
                q_dir.mkdir(parents=True, exist_ok=True)
                for p in (tr_p, aud_p, att_dir / f"{aid}.diag.json"):
                    if p.exists():
                        p.replace(q_dir / f"{p.name}.corrupt")
                quarantined.append(aid)
                del state["attempts"][aid]
                cid = att["candidate_id"]
                if cid in state["candidates"]:
                    state["candidates"][cid]["status"] = "queued"
                    if cid in state["finished_candidates"]:
                        state["finished_candidates"].remove(cid)
                    if cid not in state["pending_candidates"]:
                        state["pending_candidates"].append(cid)
                    requeued.append(cid)

        if not requeued and state["status"] in ("completed", "failed"):
            raise ExperimentError("实验已结束，无待恢复任务", status="conflict")
        for cid in set(requeued):
            ws.write_json(edir / "candidates" / f"{cid}.json", state["candidates"][cid])
        state["budget_used"]["candidates_evaluated"] = len(state["finished_candidates"])
        state["status"] = "ready"
        if state.get("stop_reason") == "user_paused":
            state["stop_reason"] = None
        state["version"] += 1
        _save_experiment_state_unlocked(ws, edir, state)

    st = get_experiment_status(hub, experiment_id)
    st["quarantined_attempts"] = quarantined
    st["requeued_candidates"] = sorted(set(requeued))
    return st


# --- P10 Candidate Adoption, Formal Re-Verification, Reproduction, and Protected Archival ---

_UNIT_BY_PARAM_LEAF = {
    "count": "count",
    "speed_mps": "m/s",
    "dock_seconds": "s",
    "conveyor_speed_mps": "m/s",
    "item_pitch_m": "m",
    "palletizer_bpm": "bpm",
    "depalletizer_bpm": "bpm",
    "empty_pallet_swap_s": "s",
    "finished_pallet_boxes": "boxes",
    "source_pallet_boxes": "boxes",
    "shift_hours": "h",
}


def propose_adoption(
    hub,
    experiment_id: str,
    candidate_id: str,
    *,
    reason: str = "",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Generate a standard core/changes.py draft for adopting a verified candidate WITHOUT mutating confirmed files!"""
    from cad2sim.core import changes as changes_mod
    from cad2sim.plugins.strategies.policies import is_registered_strategy_or_extension

    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)
    state = load_experiment_state(ws, experiment_id)
    freshness = check_experiment_freshness(hub, experiment_id)

    if freshness["stale"]:
        raise ExperimentError(
            "所属实验已过期（当前确认工程或资料已变动），禁止直接采纳，请先重新冻结基准并复算实验："
            + "；".join(freshness["reasons"]),
            status="conflict",
            code="stale_experiment",
            data=freshness,
        )

    if candidate_id not in state["candidates"]:
        raise ExperimentError(f"实验中不存在候选 {candidate_id}", status="failed", code="candidate_not_found")
    cand = state["candidates"][candidate_id]
    _mutable(state)
    if cand.get("status") != "completed":
        raise ExperimentError(
            f"候选 {candidate_id} 尚未通过完整独立审查（status={cand.get('status')}），严禁采纳",
            status="failed",
            code="candidate_not_verified",
        )
    cand_atts = [a for a in state["attempts"].values() if a["candidate_id"] == candidate_id]
    if not cand_atts or any(a.get("status") != "ok" or a.get("physically_valid") != "pass" for a in cand_atts):
        raise ExperimentError(
            f"候选 {candidate_id} 存在未通过物理审查的尝试，严禁采纳",
            status="failed",
            code="audit_failed",
        )

    primary_att = _primary_attempt(state, candidate_id)
    for record in cand_atts:
        verify_attempt_files(ws, edir, record)

    # Check strategy availability
    if _local_strategy_changed(hub, cand) or not is_registered_strategy_or_extension(hub, cand["strategy"]):
        raise ExperimentError(
            f"候选所需策略 {cand['strategy']} 当前不可用或已缺失，无法采纳",
            status="failed",
            code="missing_strategy",
        )

    if reproduce_candidate(hub, experiment_id, candidate_id, persist=False)["reproducibility_level"] != "exact_same_version":
        raise ExperimentError("工具或策略版本已变化，需重新验证后再采纳", status="conflict", code="strategy_changed")
    # Check if any Layer B resource requires layout confirmation first
    lb_fields = {
        b["field"]: b
        for b in ((spec.get("allowed_changes") or {}).get("layer_b_resources", {}).get("fields") or [])
    }
    layout_confirm_needed = [
        f
        for f in (cand.get("resource_overrides") or {})
        if lb_fields.get(f, {}).get("requires_layout_confirm")
    ]
    if layout_confirm_needed:
        raise ExperimentError(
            f"候选涉及需布局/几何确认的资源项 {', '.join(layout_confirm_needed)}，请先经 propose_design / confirm_design 完成布局核图确认",
            status="needs_input",
            code="requires_layout_confirm",
            data={"fields": layout_confirm_needed},
        )

    # Build minimal object-level change list against current confirmed design & manifest
    cur_design = model.current_design(ws)
    cur_rules = ((ws.read_ir("process") or {}).get("rules") or {}) | (cur_design.get("rules") or {})
    cur_params = ws.resolve_params()
    cur_manifest = ws.load_manifest()
    cur_strategy = cur_manifest.get("strategy", "fifo-default")
    cur_rev = model.saved_design(ws).get("revision") or "reviewed"

    change_items: list[dict[str, Any]] = []
    allowed_keys: list[str] = []

    # 1. Strategy change
    if cand["strategy"] != cur_strategy:
        change_items.append(
            {
                "op": "set",
                "target": "strategy",
                "field": "id",
                "old": cur_strategy,
                "value": cand["strategy"],
                "unit": "none",
            }
        )
        allowed_keys.append("strategy.id")

    settings = cand.get("strategy_params") or {}
    old_settings = cur_manifest.get("strategy_params", {}) if cand["strategy"] == cur_strategy else {}
    if settings != old_settings:
        change_items.append(dict(op="set", target="strategy", field="params", old=old_settings, value=settings, unit="none"))
        allowed_keys.append("strategy.params")
    effective_rule_updates: dict[str, Any] = {}
    for k, v in (cand.get("rule_overrides") or {}).items():
        effective_rule_updates[k] = copy.deepcopy(v)

    # 3. Resource overrides (split params.* vs rules.*)
    for dotted, val in (cand.get("resource_overrides") or {}).items():
        if dotted.startswith("rules."):
            effective_rule_updates[dotted.removeprefix("rules.")] = copy.deepcopy(val)
        elif dotted.startswith("params."):
            rel = dotted.removeprefix("params.")
            parts = rel.split(".")
            target_str = "params." + ".".join(parts[:-1]) if len(parts) > 1 else "params"
            field_str = parts[-1]
            old_v = _get_dotted(cur_params, rel)
            unit_str = _UNIT_BY_PARAM_LEAF.get(field_str, "none")
            change_items.append(
                {
                    "op": "set",
                    "target": target_str,
                    "field": field_str,
                    "old": old_v,
                    "value": val,
                    "unit": unit_str,
                }
            )
            allowed_keys.append(f"{target_str}.{field_str}")

    # Auto-assign extra_starts if agv.count increased on dual-line shipping
    if cand.get("layer") == "B_resource" and cur_rules.get("loading_fleet") and "params.agv.count" in (cand.get("resource_overrides") or {}):
        new_agv = int(cand["resource_overrides"]["params.agv.count"])
        layout = ws.read_ir("layout") or {}
        road_nodes = layout.get("road_network", {}).get("nodes") or []
        homes = [n["id"] for n in road_nodes if n.get("home")]
        extra = list(cur_rules.get("extra_starts") or [])
        used = set(homes) | set(extra)
        if len(homes) + len(extra) < new_agv:
            for n in road_nodes:
                if len(homes) + len(extra) >= new_agv:
                    break
                if not n.get("leaf") and n["id"] not in used:
                    extra.append(n["id"])
                    used.add(n["id"])
            effective_rule_updates["extra_starts"] = extra

    for rfield, rval in sorted(effective_rule_updates.items()):
        old_r = cur_rules.get(rfield)
        if old_r == rval:
            continue
        change_items.append(
            {
                "op": "set",
                "target": "rules",
                "field": rfield,
                "old": old_r,
                "value": rval,
                "unit": "none",
            }
        )
        allowed_keys.append(f"rules.{rfield}")

    if not change_items:
        return {
            "experiment_id": experiment_id,
            "candidate_id": candidate_id,
            "no_op": True,
            "draft_id": None,
            "summary": "选中候选与当前已确认配置一致，无需生成变更草稿",
            "base_revision": cur_rev,
        }

    req_id = request_id or f"adopt-{experiment_id}-{candidate_id}-{cur_rev[:8]}"
    payload = {
        "tool_id": "change_propose",
        "project_id": ws.root.name,
        "base_revision": cur_rev,
        "request_id": req_id,
        "reason": reason or f"采纳冻结实验 {experiment_id} 候选 {candidate_id}（{cand.get('layer')} / {cand.get('strategy')}）",
        "allowed_changes": sorted(set(allowed_keys)),
        "changes": change_items,
    }
    draft_resp = changes_mod.propose_change(hub, payload)
    if draft_resp.get("status") != "ok":
        raise ExperimentError(
            f"生成采纳变更草稿失败：{draft_resp.get('summary')}",
            status=draft_resp.get("status", "failed"),
            code=(draft_resp.get("issues") or [{}])[0].get("code", "adoption_draft_failed"),
            data=draft_resp.get("data"),
        )

    draft_id = draft_resp["data"]["draft_id"]
    with ws.write_lock():
        st = load_experiment_state(ws, experiment_id)
        st["selected_candidate_id"] = candidate_id
        st["adoption_draft_id"] = draft_id
        st["version"] += 1
        _save_experiment_state_unlocked(ws, edir, st)

    # Summarize expected KPIs from primary verified attempt
    expected_kpis = {
        k: v.get("value")
        for k, v in (primary_att.get("metrics") or {}).items()
        if k in ("system_clear_s", "in_shift_handover_boxes", "in_shift_complete_truck_boxes", "max_batch_overtime_s", "dispatch_overflow_count")
    }
    return {
        "experiment_id": experiment_id,
        "candidate_id": candidate_id,
        "layer": cand["layer"],
        "strategy": cand["strategy"],
        "strategy_version": cand.get("strategy_version"),
        "base_revision": cur_rev,
        "draft_id": draft_id,
        "no_op": False,
        "diff": draft_resp["data"]["diff"],
        "expected_kpis": expected_kpis,
        "verified_run_ids": [a.get("run_id") for a in cand_atts if a.get("run_id")],
        "confirmed_mutated": False,
        "next_steps": [
            f"1. 人工审核草稿差异后调用 confirm_change(draft_id='{draft_id}') 原子确认新版本",
            "2. 调用 run_simulation 执行正式仿真并运行 audit_run 独立复核（与 expected_kpis 核对一致）",
            "3. 复核通过后调用 deliver_run(output_format='html-bundle') 更新工程根目录 cad2sim_offline.html",
            f"4. 如需回退，调用 restore_revision(target_revision='{cur_rev}') 显式恢复（不破坏历史）",
        ],
    }


def _primary_attempt(state, candidate_id):
    cand = state["candidates"][candidate_id]
    aid = f"att-{candidate_id}-{cand['scenarios'][0]}-s{cand['seeds'][0]}"
    record = state["attempts"].get(aid)
    if not record or record["status"] != "ok" or record.get("physically_valid") != "pass":
        raise ExperimentError("首工况首种子没有通过审查的运行", code="missing_candidate_attempt")
    return record


def verify_adopted_run(
    hub,
    experiment_id: str,
    candidate_id: str,
    formal_run_id: str,
    *,
    rel_tol: float = 1e-4,
) -> dict[str, Any]:
    """Compare a formal post-adoption run against the original experiment candidate KPIs and audit."""
    ws = hub.ws
    state = load_experiment_state(ws, experiment_id)
    if candidate_id not in state["candidates"]:
        raise ExperimentError(f"实验中不存在候选 {candidate_id}", status="failed", code="candidate_not_found")
    formal_trace = ws.load_run_trace(formal_run_id)
    if formal_trace is None:
        raise ExperimentError(f"未找到正式运行轨迹 {formal_run_id}", status="failed", code="missing_run")

    primary = _primary_attempt(state, candidate_id)
    _, _, reference = verify_attempt_files(ws, experiment_dir(ws, experiment_id), primary)
    formal_diag = diagnose_trace(formal_trace, snapshot=formal_trace.get("snapshot"))
    ref_metrics = reference["metrics"]
    new_metrics = formal_diag.get("metrics") or {}

    mismatches: list[dict[str, Any]] = []
    compared: dict[str, dict[str, Any]] = {}
    for mid in ("system_clear_s", "in_shift_handover_boxes", "in_shift_complete_truck_boxes", "dispatch_overflow_count"):
        ev = (ref_metrics.get(mid) or {}).get("value")
        av = (new_metrics.get(mid) or {}).get("value")
        if ev is None and av is None:
            continue
        if ev is None or av is None:
            mismatches.append({"metric_id": mid, "expected": ev, "actual": av})
            continue
        diff = abs(float(av) - float(ev))
        ok = diff <= max(1e-6, abs(float(ev)) * rel_tol)
        compared[mid] = {"expected": ev, "actual": av, "abs_diff": round(diff, 6), "match": ok}
        if not ok:
            mismatches.append({"metric_id": mid, "expected": ev, "actual": av, "abs_diff": round(diff, 6)})

    return {
        "ok": bool(compared) and not mismatches,
        "experiment_id": experiment_id,
        "candidate_id": candidate_id,
        "formal_run_id": formal_run_id,
        "compared": compared,
        "mismatches": mismatches,
    }


def reproduce_candidate(
    hub,
    experiment_id: str,
    candidate_id: str,
    *,
    execute: bool = False,
    persist: bool = True,
    scenario_id: str | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Build (and persist) a reproduction manifest and optionally re-execute within budget for parity check."""
    from cad2sim.plugins.strategies.policies import (
        is_registered_strategy_or_extension,
        resolve_strategy_instance,
        strategy_code_digest,
    )

    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)
    state = load_experiment_state(ws, experiment_id)

    if candidate_id not in state["candidates"]:
        raise ExperimentError(f"实验中不存在候选 {candidate_id}", status="failed", code="candidate_not_found")
    cand = state["candidates"][candidate_id]
    sc = scenario_id or cand["scenarios"][0]
    sd = int(seed if seed is not None else cand["seeds"][0])
    aid = f"att-{candidate_id}-{sc}-s{sd}"
    if sc not in cand["scenarios"] or sd not in cand["seeds"]:
        raise ExperimentError("该候选没有指定工况或种子", code="invalid_input")
    orig_att = state["attempts"].get(aid)
    if orig_att and orig_att.get("status") == "ok":
        verify_attempt_files(ws, edir, orig_att)

    missing_items: list[str] = []
    warnings: list[str] = []
    snap_path = edir / "snapshots" / f"{spec['snapshot_digest']}.json"
    snapshot = None
    if not snap_path.is_file():
        missing_items.append(f"冻结快照缺失: snapshots/{spec['snapshot_digest']}.json")
    else:
        try:
            snapshot = load_snapshot(ws, experiment_id, spec["snapshot_digest"])
            if snapshot.get("snapshot_digest") != spec["snapshot_digest"]:
                missing_items.append("冻结快照摘要校验失败（文件已损坏）")
                snapshot = None
        except Exception as exc:
            missing_items.append(f"冻结快照损坏: {exc}")

    # Check strategy existence & version/code_digest match
    frozen = (snapshot or {}).get("strategies")
    strat_available = (cand["strategy"] in frozen if frozen is not None and cand["strategy"] not in hub.registry._plugins
                       else is_registered_strategy_or_extension(hub, cand["strategy"]))
    cur_strat_digest = None
    cur_strat_version = None
    if not strat_available:
        missing_items.append(f"策略插件缺失或未注册: {cand['strategy']}")
    else:
        try:
            inst = resolve_strategy_instance(hub, cand["strategy"], cand.get("strategy_params") or {}, frozen=frozen)
            cur_strat_version = inst.manifest.version
            cur_strat_digest = strategy_code_digest(inst)
            if cand.get("strategy_version") and cur_strat_version != cand["strategy_version"]:
                warnings.append(f"策略版本变化: 原 {cand['strategy_version']} -> 当前 {cur_strat_version}")
        except Exception as exc:
            missing_items.append(f"策略实例化失败: {exc}")

    if snapshot and "base_params" not in snapshot:
        missing_items.append("旧实验未冻结独立底稿和完整证据摘要")
    if snapshot and snapshot.get("package_sha256") and cur_strat_digest:
        metadata = hub.registry._plugins.get(cand["strategy"])
        implementation = (cur_strat_digest if metadata else frozen.get(cand["strategy"]) if frozen is not None else
                          ws.read_json(ws.experiments_dir / "_strategies" / (cand["strategy"] + ".json")))
        if model.digest([implementation, cand.get("strategy_params") or {}]) != cand.get("strategy_digest"):
            warnings.append("策略实现或参数摘要发生变化")
    if snapshot and snapshot.get("package_sha256") != tool_runtime_version()["package_sha256"]:
        warnings.append("工具实现已变化或旧版未记录代码摘要")
    if snapshot and snapshot.get("tool_version") != __version__:
        warnings.append(f"工具版本变化: 原 {snapshot.get('tool_version')} -> 当前 {__version__}")

    if missing_items:
        level = "historical_read_only"
        recovery_steps = [
            "无法在当前环境精确复算该历史候选（缺失项见 missing_items）",
            "仅可只读查阅已持久化的 comparison.json 与历史审计记录",
            "如需继续分析，请先补齐缺失策略/快照或基于最新确认工程新建实验",
        ]
    elif warnings:
        level = "comparable_cross_version"
        recovery_steps = [
            f"环境或策略版本与原实验有差异（{'; '.join(warnings)}），可按同口径复算但结果需跨版本核对",
            f"调用 reproduce_candidate(experiment_id='{experiment_id}', candidate_id='{candidate_id}', execute=True) 触发预算内复算",
        ]
    else:
        level = "exact_same_version"
        recovery_steps = [
            f"快照、工具与策略版本均一致，支持同版本精确复算",
            f"调用 reproduce_candidate(experiment_id='{experiment_id}', candidate_id='{candidate_id}', execute=True) 触发预算内复算",
        ]

    manifest_doc: dict[str, Any] = {
        "schema_version": "1.0.0",
        "experiment_id": experiment_id,
        "candidate_id": candidate_id,
        "attempt_id": aid,
        "scenario_id": sc,
        "seed": sd,
        "base_revision": spec["base_revision"],
        "snapshot_digest": spec["snapshot_digest"],
        "workload_digest": spec["workload_digest"],
        "canonical_config_digest": cand.get("canonical_config_digest"),
        "tool_version_recorded": snapshot.get("tool_version") if snapshot else None,
        "tool_version_current": __version__,
        "strategy": {
            "id": cand["strategy"],
            "recorded_version": cand.get("strategy_version"),
            "current_version": cur_strat_version,
            "recorded_digest": cand.get("strategy_digest"),
            "current_code_digest": cur_strat_digest,
            "params": cand.get("strategy_params") or {},
        },
        "rule_overrides": cand.get("rule_overrides") or {},
        "resource_overrides": cand.get("resource_overrides") or {},
        "original_attempt_ref": {
            "run_id": orig_att.get("run_id") if orig_att else None,
            "status": orig_att.get("status") if orig_att else None,
            "trace_digest": orig_att.get("trace_digest") if orig_att else None,
            "audit_ref": orig_att.get("audit_ref") if orig_att else None,
        },
        "reproducibility_level": level,
        "missing_items": missing_items,
        "warnings": warnings,
        "recovery_steps": recovery_steps,
        "generated_at": _now_iso(),
        "live_verification": None,
    }

    if execute:
        _mutable(state)
        if level == "historical_read_only":
            raise ExperimentError(
                f"当前复现等级为 historical_read_only，拒绝承诺精确复算；缺失项：{'; '.join(missing_items)}",
                status="unsupported",
                code="historical_read_only",
                data=manifest_doc,
            )
        if "base_params" not in snapshot:
            raise ExperimentError("旧实验缺少独立底稿，仅允许查阅", status="unsupported", code="historical_read_only")
        # Explicit budget consumption check
        budget = spec["budget"]
        if int(state["budget_used"].get("solves", 0)) + solve_bound(snapshot, cand, sc) > int(budget["max_solves"]):
            raise ExperimentError(
                "实验求解预算已耗尽，无法执行在线复算（如需查询清单请设 execute=False）",
                status="failed",
                code="budget_exhausted",
                data=manifest_doc,
            )
        re_att, _tr, _aud, _diag = execute_single_attempt_pure(hub, spec, snapshot, cand, sc, sd, retry_of=aid)
        # Charge solve budget transparently without overwriting original attempt
        with ws.write_lock():
            st = load_experiment_state(ws, experiment_id)
            st["budget_used"]["solves"] = int(st["budget_used"].get("solves", 0)) + int(re_att.get("internal_solves", 1))
            st["budget_used"]["wall_seconds"] = round(
                float(st["budget_used"].get("wall_seconds", 0.0)) + float(re_att.get("wall_seconds", 0.0)), 4
            )
            st["version"] += 1
            _save_experiment_state_unlocked(ws, edir, st)

        exact_digest_match = bool(orig_att and orig_att.get("trace_digest") == re_att.get("trace_digest"))
        kpi_diffs = {}
        if orig_att and orig_att.get("status") == "ok" and re_att.get("status") == "ok":
            for mid in ("system_clear_s", "in_shift_handover_boxes", "dispatch_overflow_count"):
                v0 = (orig_att.get("metrics") or {}).get(mid, {}).get("value")
                v1 = (re_att.get("metrics") or {}).get(mid, {}).get("value")
                if v0 is not None and v1 is not None:
                    kpi_diffs[mid] = {"original": v0, "reproduced": v1, "diff": round(float(v1) - float(v0), 6)}
        manifest_doc["live_verification"] = {
            "executed": True,
            "status": re_att["status"],
            "reproduced_trace_digest": re_att.get("trace_digest"),
            "exact_digest_match": exact_digest_match,
            "kpi_diffs": kpi_diffs,
            "wall_seconds": re_att.get("wall_seconds"),
            "error": re_att.get("error"),
        }

    if persist and state["status"] != "archived":
        with ws.write_lock():
            _mutable(load_experiment_state(ws, experiment_id))
            ws.write_json(edir / "artifacts" / f"reproduction-{aid}.json", manifest_doc)
            ws.write_json(edir / "reproduction.json", manifest_doc)
    return manifest_doc


def archive_experiment(
    hub,
    experiment_id: str,
    *,
    expected_version: int | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Safely archive an experiment while protecting all unique evidence and root-delivery references."""
    ws = hub.ws
    edir = experiment_dir(ws, experiment_id)
    spec = load_experiment_spec(ws, experiment_id)

    with ws.write_lock():
        deliveries = ws.load_deliveries()
        referenced_deliveries = [
            fname
            for fname, rec in deliveries.items()
            if any(page.get("experiment_id") == experiment_id for page in rec.get("pages", {"single": rec}).values())
        ]
        has_repro = (edir / "reproduction.json").is_file()

        state = load_experiment_state(ws, experiment_id)
        if expected_version is not None and state["version"] != expected_version:
            raise ExperimentError("实验版本冲突", status="conflict", code="version_conflict")
        if state["status"] == "running" or state.get("runner_pid"):
            raise ExperimentError("实验正在运行中，请先暂停后再归档", status="conflict", code="experiment_running")
        state["status"] = "archived"
        state["archived_at"] = _now_iso()
        state["archive_reason"] = reason or "explicit_archive"
        state["version"] += 1
        _save_experiment_state_unlocked(ws, edir, state)

    return {
        "experiment_id": experiment_id,
        "status": "archived",
        "version": state["version"],
        "evidence_preserved": True,
        "referenced_root_deliveries": referenced_deliveries,
        "has_reproduction_manifest": has_repro,
        "note": "归档仅将实验标记为只读历史状态，所有冻结快照、尝试证据、审计记录及根目录引用交付物均完整保留。",
    }
