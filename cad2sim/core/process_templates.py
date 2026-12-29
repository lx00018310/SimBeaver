"""Process rule template loader, composer, unit normalizer, and layout pre-check diagnostics."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from cad2sim.core.validator import validate_document

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates" / "process"


def _flatten_leaves(obj: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    leaves: dict[str, Any] = {}
    for k, v in obj.items():
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict) and v:
            leaves.update(_flatten_leaves(v, path))
        else:
            leaves[path] = v
    return leaves


def _deep_merge_defaults(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(dst)
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_defaults(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def _unique_preserve(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def load_template_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    issues = validate_document("process_template", data)
    if issues:
        msgs = "; ".join(f"{i.path}: {i.message}" for i in issues)
        raise ValueError(f"工艺模板 {path.name} 不符合 process_template.schema.json：{msgs}")
    return data


def list_process_templates(
    *,
    kind: str | None = None,
    mode: str | None = None,
    templates_dir: Path | None = None,
) -> list[dict[str, Any]]:
    root = templates_dir or TEMPLATES_DIR
    if not root.exists():
        return []
    results: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        tpl = load_template_file(path)
        if kind and tpl["kind"] != kind:
            continue
        if mode:
            if tpl["kind"] == "base" and tpl["mode"] != mode:
                continue
            if tpl["kind"] == "mixin":
                compat = tpl.get("compatible_modes", ["*"])
                if "*" not in compat and mode not in compat:
                    continue
        results.append(
            {
                "template_id": tpl["template_id"],
                "kind": tpl["kind"],
                "version": tpl["version"],
                "mode": tpl["mode"],
                "compatible_modes": tpl.get("compatible_modes", []),
                "title_zh": tpl["title_zh"],
                "description_zh": tpl["description_zh"],
                "tags": tpl.get("tags", []),
                "required_question_count": len(tpl["required_questions"]),
                "blocking_question_count": sum(1 for q in tpl["required_questions"] if q.get("blocking")),
                "required_roles": tpl["layout_requirements"]["required_roles"],
                "check_groups": tpl["audit_bindings"]["check_groups"],
            }
        )
    return results


def load_process_template(template_id: str, *, templates_dir: Path | None = None) -> dict[str, Any]:
    root = templates_dir or TEMPLATES_DIR
    if not re.fullmatch(r"[a-z][a-z0-9_]*", template_id):
        raise ValueError("工艺模板编号无效")
    candidate = root / f"{template_id}.json"
    if candidate.exists():
        return load_template_file(candidate)
    if root.exists():
        for path in sorted(root.glob("*.json")):
            tpl = load_template_file(path)
            if tpl["template_id"] == template_id:
                return tpl
    raise ValueError(f"未找到工艺模板：{template_id}")


def compose_templates(
    base_id: str,
    mixin_ids: list[str] | None = None,
    *,
    templates_dir: Path | None = None,
    extra_templates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compose 1 base scenario template with N cross-cutting rule mixins deterministically."""

    def _get(tid: str) -> dict[str, Any]:
        if extra_templates and tid in extra_templates:
            tpl = deepcopy(extra_templates[tid])
            issues = validate_document("process_template", tpl)
            if issues:
                raise ValueError(f"工艺模板 {tid} 校验失败：{issues[0].path} {issues[0].message}")
            return tpl
        return load_process_template(tid, templates_dir=templates_dir)

    base = _get(base_id)
    if base["kind"] != "base":
        raise ValueError(f"基础模板 {base_id} 的 kind 必须为 base，当前为 {base['kind']}")

    mixins: list[dict[str, Any]] = []
    seen_ids: set[str] = {base["template_id"]}
    for mid in mixin_ids or []:
        if mid in seen_ids:
            raise ValueError(f"重复叠加工艺积木：{mid}")
        mixin = _get(mid)
        if mixin["kind"] != "mixin":
            raise ValueError(f"积木 {mid} 的 kind 必须为 mixin，当前为 {mixin['kind']}")
        compat = mixin.get("compatible_modes", ["*"])
        if "*" not in compat and base["mode"] not in compat:
            raise ValueError(
                f"积木 {mid} 不兼容基础模板 {base_id}（模式 {base['mode']}，允许：{', '.join(compat)}）"
            )
        seen_ids.add(mid)
        mixins.append(mixin)

    # Check explicit conflicts_with symmetrically
    all_tpls = [base, *mixins]
    all_ids = {t["template_id"] for t in all_tpls}
    for tpl in all_tpls:
        for conflict_id in tpl.get("conflicts_with", []):
            if conflict_id in all_ids:
                raise ValueError(f"工艺模板冲突：{tpl['template_id']} 与 {conflict_id} 不能同时启用")

    merged_params = deepcopy(base["defaults"]["params"])
    merged_rules = deepcopy(base["defaults"]["rules"])

    # Track leaf paths set by mixins to detect cross-mixin default conflicts
    mixin_param_leaves: dict[str, tuple[str, Any]] = {}
    mixin_rule_leaves: dict[str, tuple[str, Any]] = {}

    for mixin in mixins:
        mid = mixin["template_id"]
        for leaf_path, val in _flatten_leaves(mixin["defaults"]["params"]).items():
            if leaf_path in mixin_param_leaves and mixin_param_leaves[leaf_path][1] != val:
                other_id, other_val = mixin_param_leaves[leaf_path]
                raise ValueError(
                    f"积木参数冲突：params.{leaf_path} 在 {other_id}({other_val!r}) 与 {mid}({val!r}) 中取值矛盾"
                )
            mixin_param_leaves[leaf_path] = (mid, val)
        for leaf_path, val in _flatten_leaves(mixin["defaults"]["rules"]).items():
            if leaf_path in mixin_rule_leaves and mixin_rule_leaves[leaf_path][1] != val:
                other_id, other_val = mixin_rule_leaves[leaf_path]
                raise ValueError(
                    f"积木规则冲突：rules.{leaf_path} 在 {other_id}({other_val!r}) 与 {mid}({val!r}) 中取值矛盾"
                )
            mixin_rule_leaves[leaf_path] = (mid, val)

        merged_params = _deep_merge_defaults(merged_params, mixin["defaults"]["params"])
        merged_rules = _deep_merge_defaults(merged_rules, mixin["defaults"]["rules"])

    questions: list[dict[str, Any]] = []
    seen_qids: set[str] = set()
    required_roles: list[str] = []
    optional_roles: list[str] = []
    topology_checks: list[str] = []
    check_groups: list[str] = []
    required_checks: list[str] = []
    extra_auditors: list[str] = []

    for tpl in all_tpls:
        for q in tpl["required_questions"]:
            qid = q["question_id"]
            if qid not in seen_qids:
                seen_qids.add(qid)
                questions.append(dict(q, source_template=tpl["template_id"]))
        lr = tpl["layout_requirements"]
        required_roles.extend(lr.get("required_roles", []))
        optional_roles.extend(lr.get("optional_roles", []))
        topology_checks.extend(lr.get("topology_checks", []))
        ab = tpl["audit_bindings"]
        check_groups.extend(ab.get("check_groups", []))
        required_checks.extend(ab.get("required_checks", []))
        extra_auditors.extend(ab.get("extra_auditors", []))

    return {
        "template_id": base["template_id"],
        "mixins": [m["template_id"] for m in mixins],
        "mode": base["mode"],
        "title_zh": base["title_zh"],
        "defaults": {
            "source": "template_default",
            "params": merged_params,
            "rules": merged_rules,
        },
        "required_questions": questions,
        "layout_requirements": {
            "required_roles": _unique_preserve(required_roles),
            "optional_roles": _unique_preserve(optional_roles),
            "topology_checks": _unique_preserve(topology_checks),
        },
        "audit_bindings": {
            "check_groups": _unique_preserve(check_groups),
            "required_checks": _unique_preserve(required_checks),
            "extra_auditors": _unique_preserve(extra_auditors),
        },
    }


def normalize_patch_value(target_path: str, value: Any, unit: str | None = None) -> Any:
    """Normalize numeric patch values using deterministic unit conversion."""
    if not unit or not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    u = unit.strip().lower()
    path = target_path.lower()

    # Validate dimensions before converting. Reject incompatible units instead of
    # silently treating a length as a speed (or a time as a number of vehicles).
    units = {
        "speed": {"m/min", "米/分钟", "米/分", "mm/s", "毫米/秒", "m/s", "米/秒"},
        "length": {"mm", "毫米", "cm", "厘米", "m", "米"},
        "time": {"ms", "毫秒", "s", "sec", "second", "seconds", "秒", "min", "minute", "minutes",
                 "分钟", "分", "h", "hr", "hour", "hours", "小时"},
        "ratio": {"ratio", "%", "pct", "percent", "百分比"},
    }
    kind = next((k for k, suffixes in (
        ("speed", ("_mps",)), ("length", ("_m",)), ("time", ("_hours", "_s", "_seconds")),
        ("ratio", ("_pct", "_rate", "_ratio", "margin")),
    ) if path.endswith(suffixes)), None)
    if (kind and u not in units[kind]) or (not kind and any(u in group for group in units.values())):
        raise ValueError(f"{target_path} 与单位 {unit} 不匹配")

    # Speed -> m/s
    if u in ("m/min", "米/分钟", "米/分"):
        return float(value) / 60.0
    if u in ("mm/s", "毫米/秒"):
        return float(value) / 1000.0
    if u in ("m/s", "米/秒"):
        return float(value)

    # Length -> m
    if u in ("mm", "毫米"):
        return float(value) / 1000.0
    if u in ("cm", "厘米"):
        return float(value) / 100.0
    if u in ("m", "米"):
        return float(value)

    # Time -> hours if target_path is *_hours, otherwise seconds
    if path.endswith("_hours") or path.endswith(".shift_hours"):
        if u in ("h", "hr", "hour", "hours", "小时"):
            return float(value)
        if u in ("min", "minute", "minutes", "分钟", "分"):
            return float(value) / 60.0
        if u in ("s", "sec", "second", "seconds", "秒"):
            return float(value) / 3600.0
        if u in ("ms", "毫秒"):
            return float(value) / 3600000.0
    else:
        if u in ("ms", "毫秒"):
            return float(value) / 1000.0
        if u in ("s", "sec", "second", "seconds", "秒"):
            return float(value)
        if u in ("min", "minute", "minutes", "分钟", "分"):
            return float(value) * 60.0
        if u in ("h", "hr", "hour", "hours", "小时"):
            return float(value) * 3600.0

    if u == "ratio":
        if not 0 <= float(value) <= 1:
            raise ValueError("比例必须在 0 到 1 之间")
        return float(value) * (100 if path.endswith("_pct") else 1)

    # Percentage vs ratio
    if u in ("%", "pct", "percent", "百分比"):
        if path.endswith("_pct"):
            return float(value)
        if path.endswith(("_rate", "_ratio", "margin")):
            return float(value) / 100.0
        return float(value)

    return value


def _detect_present_roles(layout: dict[str, Any], cad: dict[str, Any] | None = None) -> set[str]:
    present: set[str] = set()
    layout = layout or {}
    if layout.get("conveyors"):
        present.add("conveyor")
    if layout.get("roads") or layout.get("road_network") or layout.get("nodes_mm") or layout.get("links"):
        present.add("agv_road")
    detail = layout.get("line_geometry") or {}
    if detail.get("wip_buffer", {}).get("slots"):
        present.add("wip_buffer")
    if layout.get("loading_bays") or layout.get("loading_lines") or detail.get("loading_docks", {}).get("slots"):
        present.add("loading_bay")

    stations = layout.get("stations") or []
    if isinstance(stations, dict):
        station_iter = list(stations.values())
    else:
        station_iter = list(stations)

    role_aliases = {
        "source": "source_station",
        "source_station": "source_station",
        "depalletizer": "depalletizer",
        "palletizer": "palletizer",
        "charging": "charging_station",
        "charging_station": "charging_station",
        "charger": "charging_station",
        "loading": "loading_bay",
        "loading_bay": "loading_bay",
        "loading_dock": "loading_bay",
        "asrs_supply": "source_station",
        "exchange": "exchange_station",
        "exchange_station": "exchange_station",
        "inspection": "inspection_station",
        "inspection_station": "inspection_station",
        "reject": "reject_exit",
        "reject_exit": "reject_exit",
        "rework": "rework_station",
        "rework_station": "rework_station",
        "wip": "wip_buffer",
        "wip_buffer": "wip_buffer",
        "station": "station",
    }

    for st in station_iter:
        if not isinstance(st, dict):
            continue
        present.add("station")
        for key in ("role", "kind", "type"):
            val = str(st.get(key, "")).strip().lower()
            if val in role_aliases:
                present.add(role_aliases[val])
            elif val:
                present.add(val)

    # Also check station_bindings or explicit roles map
    bindings = layout.get("station_bindings") or {}
    for k in bindings:
        kl = str(k).lower()
        for alias, canonical in role_aliases.items():
            if alias in kl:
                present.add(canonical)

    if layout.get("slots"):
        present.add("exchange_station")

    nodes_mm = layout.get("nodes_mm") or {}
    if isinstance(nodes_mm, dict):
        for nk in nodes_mm:
            nkl = str(nk).lower()
            if "charg" in nkl or "桩" in nkl:
                present.add("charging_station")
            if "load" in nkl or "装车" in nkl:
                present.add("loading_bay")

    return present


def diagnose_layout_requirements(
    layout_requirements: dict[str, Any],
    layout: dict[str, Any] | None,
    cad: dict[str, Any] | None = None,
) -> dict[str, Any]:
    required_roles = list(layout_requirements.get("required_roles", []))
    present_roles = _detect_present_roles(layout or {}, cad)
    missing_roles = [r for r in required_roles if r not in present_roles]
    issues = [
        {
            "code": "missing_layout_role",
            "severity": "warn",
            "role": role,
            "message": f"当前图纸布局缺少模板必备角色：{role}",
        }
        for role in missing_roles
    ]
    return {
        "ready": len(missing_roles) == 0,
        "required_roles": required_roles,
        "present_roles": sorted(present_roles),
        "missing_roles": missing_roles,
        "topology_checks": list(layout_requirements.get("topology_checks", [])),
        "issues": issues,
    }
