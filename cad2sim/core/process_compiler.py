"""Compile complete clauses and composable process templates.

Supports both:
1. Structured template + mixin + clauses_patch compilation (recommended primary channel)
2. Legacy Chinese short-clause parsing via parse_clause() (100% backward compatible)
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from cad2sim.core import changes, model
from cad2sim.core.network import current_inputs, geometry_key, plan_network
from cad2sim.core.process_templates import (
    compose_templates,
    diagnose_layout_requirements,
    normalize_patch_value,
)
from cad2sim.kernel.operations import Operation

NUMBER = r"(\d+(?:\.\d+)?)"
NAME = r"(扫码|称重|贴标|封箱|包装|质检|打包|分拣)"
TIME = r"(毫秒|秒|分钟)"
SECONDS = {"毫秒": 0.001, "秒": 1, "分钟": 60}

TEMPLATE_MODE_TO_DESIGN_MODE = {
    "conveyor": "conveyor",
    "palletizing": "palletizing",
    "dual_line": "palletizing",
    "exchange": "agv",
}

ALLOWED_DESIGN_PARAM_ROOTS = {
    "physical",
    "equipment",
    "agv",
    "demand",
    "shift_hours",
    "version",
    "seed",
    "assumptions",
}


def parse_clause(clause):
    """Return one typed action, refusing partial matches and unknown qualifiers."""
    s = re.sub(r"\s+", "", clause)
    if s in ("连续输送", "按SKU分流"):
        return "mode", "conveyor"
    if m := re.fullmatch(r"(?:连续输送|目标|共|输送)(\d+)箱", s):
        return "demand.target_pick_boxes", int(m[1])
    if m := re.fullmatch(r"(?:运行|班次|班次时长)" + NUMBER + "(小时|分钟|秒)", s):
        return "shift_hours", float(m[1]) / {"小时": 1, "分钟": 60, "秒": 3600}[m[2]]
    if m := re.fullmatch(r"(?:输送速度|线速|带速)" + NUMBER + r"(米/秒|米/分钟|米/分|m/s|m/min|毫米/秒)", s):
        return "physical.conveyor_speed_mps", float(m[1]) / {
            "米/分钟": 60,
            "米/分": 60,
            "m/min": 60,
            "毫米/秒": 1000,
        }.get(m[2], 1)
    if m := re.fullmatch(r"(?:箱距|箱间距|节距)" + NUMBER + "(毫米|厘米|米|mm|cm|m)", s):
        return "physical.item_pitch_m", float(m[1]) / {"毫米": 1000, "mm": 1000, "厘米": 100, "cm": 100}.get(
            m[2], 1
        )
    if m := re.fullmatch(r"订单\s*([\w.-]+?)\s*SKU\s*([\w.-]+?)(?:\s+|共)(\d+)箱", clause):
        return "order", {"order_id": m[1], "sku": m[2], "boxes": int(m[3])}
    if m := re.fullmatch(r"SKU([\w.-]+?)走(?:路径)?(route-[0-9a-f]{12})", s):
        return "route", {"route_id": m[2], "skus": [m[1]]}
    if m := re.fullmatch(
        r"(?:第(\d+)段|输送段([\w.~:-]+))后" + NAME + r"(?:用时|耗时|节拍)?" + NUMBER + TIME, s
    ):
        return "operation", {
            "name": m[3],
            "after": int(m[1]) if m[1] else m[2],
            "seconds": float(m[4]) * SECONDS[m[5]],
        }
    if m := re.fullmatch(NAME + r"(?:改为|用时|耗时|节拍)" + NUMBER + TIME, s):
        return "seconds", (m[1], float(m[2]) * SECONDS[m[3]])
    if m := re.fullmatch(NAME + r"?(\d+)(?:个工位|台)并行", s):
        return "parallel", (m[1], int(m[2]))
    if m := re.fullmatch(
        NAME + r"(?:在|从)?第?" + NUMBER + TIME + r"(?:到|至|-)第?" + NUMBER + TIME + "停机", s
    ):
        return "pause", (m[1], [float(m[2]) * SECONDS[m[3]], float(m[4]) * SECONDS[m[5]]])
    raise ValueError("请指定工序位置和节拍，或补充可执行的等价条款，无法建模时须明确排除理由")


def _set_nested_path(root: dict[str, Any], parts: list[str], value: Any) -> None:
    cur = root
    for p in parts[:-1]:
        if p not in cur or not isinstance(cur[p], dict):
            cur[p] = {}
        cur = cur[p]
    cur[parts[-1]] = deepcopy(value)


def _merge_under(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge where override wins over base (template_default < existing design)."""
    out = deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_under(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def _normalize_design_params(params: dict[str, Any]) -> dict[str, Any]:
    """Route non-core template parameter groups into params.assumptions to preserve Design schema."""
    out: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for k, v in params.items():
        if k in ALLOWED_DESIGN_PARAM_ROOTS:
            out[k] = deepcopy(v)
        else:
            extra[k] = deepcopy(v)
    if extra:
        assumptions = out.get("assumptions", [])
        if not isinstance(assumptions, list):
            raise ValueError("assumptions 必须为带来源的参数数组")
        keys = {"template." + k for k in extra}
        out["assumptions"] = [a for a in assumptions if a["key"] not in keys] + [
            {"key": "template." + k, "value": v, "source": "assumed", "note": "模板补充信息，非引擎参数"}
            for k, v in extra.items()
        ]
    return out


def _apply_clauses_patch(
    clauses_patch: list[dict[str, Any]],
    params: dict[str, Any],
    rules: dict[str, Any],
    seen: dict[str, Any],
    intent: list[dict[str, Any]],
) -> set[str]:
    """Apply structured clauses_patch with unit normalization and conflict interception."""
    answered_paths: set[str] = set()
    for idx, item in enumerate(clauses_patch):
        if not isinstance(item, dict):
            raise ValueError(f"clauses_patch[{idx}] 必须为对象")
        target_path = str(item.get("target_path", "")).strip()
        if not target_path or "." not in target_path:
            raise ValueError(f"clauses_patch[{idx}] 缺少合法的 target_path（需以 params. 或 rules. 开头）")
        prefix, rest = target_path.split(".", 1)
        if prefix not in ("params", "rules") or not rest:
            raise ValueError(f"clauses_patch[{idx}] 的 target_path 仅支持 params.* 或 rules.*：{target_path}")
        if "value" not in item:
            raise ValueError(f"clauses_patch[{idx}] 缺少 value：{target_path}")
        unit = item.get("unit")
        norm_val = normalize_patch_value(target_path, item["value"], unit)
        if target_path in seen and seen[target_path] != norm_val:
            raise ValueError(
                f"参数补丁冲突：{target_path} 同时被设为 {seen[target_path]!r} 与 {norm_val!r}，请先统一数值"
            )
        seen[target_path] = norm_val
        parts = rest.split(".")
        if prefix == "params":
            _set_nested_path(params, parts, norm_val)
        else:
            _set_nested_path(rules, parts, norm_val)
        answered_paths.add(target_path)
        intent.append(
            {
                "kind": "patch",
                "clause": item.get("source_quote") or target_path,
                "target_path": target_path,
                "value": deepcopy(norm_val),
                "raw_value": deepcopy(item["value"]),
                "unit": unit or "",
                "source_quote": item.get("source_quote", ""),
                "confidence": item.get("confidence", 1.0),
            }
        )
    return answered_paths


def compile_process(hub, args):
    pending_reqs: list[dict[str, Any]] = []
    with hub.ws.write_lock():
        draft = hub.ws.read_ir("draft") or {}
        if draft.get("source") != model.source_key(hub.ws):
            draft = {}
        base = draft.get("revision") or model.saved_design(hub.ws).get("revision")
        if "base_revision" in args and args["base_revision"] != base:
            raise ValueError("草稿已变更，请重新读取 get_context")
        design, data = current_inputs(hub)
        has_template = bool(args.get("template_id"))
        has_patch = bool(args.get("clauses_patch"))
        if not has_template and not has_patch and design["mode"] not in ("", "conveyor"):
            raise ValueError("仅支持连续输送工艺，不可覆盖其他模式")
        if design["route_source"] and design["route_source"] != geometry_key(data["cad"], data["layout"]):
            raise ValueError("图纸已变更，请重新核对绑定")
        result = _compile(hub, args, design, data, pending_reqs)
        if "template_id" in result:
            # Only the template-owned, still-pending records may be refreshed.
            rows = changes.list_requirements(hub.ws)
            keep = [r for r in rows if not (
                r.get("scope", "").startswith("template:") and r["req_id"].startswith("tplq-")
                and r["status"] in ("pending_confirmation", "excluded") and r.get("template_generated", True)
            )]
            kept_ids = {r["req_id"] for r in keep}
            previous = {r["req_id"]: r for r in rows}
            for req in pending_reqs:
                if req["req_id"] not in kept_ids:
                    old = previous.get(req["req_id"], {})
                    keep.append(old if all(old.get(k) == v for k, v in req.items())
                                else dict(req, updated_at=changes._now_iso()))
            if rows != keep:
                hub.ws.write_json(hub.ws.history_dir / "requirements.json", keep)
        return result


def _compile(hub, args, design, data, pending_reqs: list[dict[str, Any]] | None = None):
    template_id = args.get("template_id")
    mixin_ids = list(args.get("mixins") or [])
    clauses_patch = list(args.get("clauses_patch") or [])
    question_answers = dict(args.get("question_answers") or {})

    composed = None
    if template_id:
        composed = compose_templates(template_id, mixin_ids)

    previous_template = next((r for r in design["intent"] if r["kind"] == "process_template"), {})
    if not composed and previous_template:
        composed = compose_templates(previous_template["template_id"], previous_template["mixins"])
    intent = [r for r in design["intent"] if not r.get("question") and r["kind"] not in ("network", "process_template")]
    pending = {r["clause"]: r for r in design["intent"] if r.get("question") and r["kind"] not in ("network", "process_template")}
    clauses = list(
        dict.fromkeys(
            list(pending) + [c.strip() for c in re.split(r"[，,；;。\n]", args.get("text", "")) if c.strip()]
        )
    )
    resolutions = args.get("resolutions", {})
    if set(resolutions) - set(clauses):
        raise ValueError("回答必须逐字对应本次或待处理的条款")
    if not clauses and not args.get("bindings") and not args.get("decisions") and not composed and not clauses_patch:
        raise ValueError("请提供业务描述、工艺模板或路径决定")

    # Priority: template_default < existing design < clauses_patch & text clauses
    if composed:
        params = _merge_under(composed["defaults"]["params"], deepcopy(design["params"]))
        rules = _merge_under(composed["defaults"]["rules"], deepcopy(data["process"].get("rules", {})))
    else:
        params = deepcopy(design["params"])
        rules = deepcopy(data["process"].get("rules", {}))

    ops = rules.setdefault("operations", [])
    seen: dict[str, Any] = {}
    bindings = list(args.get("bindings", []))
    orders: list[dict[str, Any]] = []
    previous = None
    answered_paths: set[str] = set()

    # 1. Legacy Chinese short-clause channel (100% backward compatible)
    for clause in clauses:
        row = {"clause": clause, "kind": "pending"}
        intent.append(row)
        answer = resolutions.get(clause, {})
        if clause in pending and not answer:
            row.update(pending[clause])
            continue
        if answer:
            row["answer"] = answer
        try:
            if "exclude_reason" in answer:
                if not answer["exclude_reason"].strip():
                    raise ValueError("排除理由不能为空")
                row["kind"] = "excluded"
                continue
            if "operation" in answer:
                kind, value = "operation", Operation(**answer["operation"]).model_dump(exclude_unset=True)
            else:
                kind, value = parse_clause(answer.get("equivalent", clause))
            key = kind
            if kind in ("operation", "seconds", "pause", "parallel"):
                name = value["name"] if kind == "operation" else value[0] or previous
                old = [op for op in ops if op["name"] == name]
                if len(old) > 1 or (not old and kind != "operation"):
                    raise ValueError("工序不存在或不唯一，请先明确工序名称和所在段")
                op = deepcopy(old[0]) if old else {"name": name}
                if kind == "operation":
                    op.update(value)
                    changed = value
                elif kind == "pause":
                    if value[1][0] >= value[1][1]:
                        raise ValueError("停机结束时间须晚于开始时间")
                    pauses = op.setdefault("pauses", [])
                    if value[1] not in pauses:
                        pauses.append(value[1])
                    changed = {}
                else:
                    op[kind] = value[1]
                    changed = {kind: value[1]}
                valid = Operation(**op).model_dump()
                keys = {f"{name}.{k}": v for k, v in changed.items()}
                if any(k in seen and seen[k] != v for k, v in keys.items()):
                    raise ValueError("同一工序存在相互矛盾的设置，请统一数值")
                seen.update(keys)
                if old:
                    old[0].update(valid)
                else:
                    ops.append(valid)
                previous = name
                key, value = "operation:" + name, valid
            elif kind == "route":
                bindings.append(value)
            elif kind == "order":
                if not value["boxes"] or any(
                    o["order_id"] == value["order_id"] and o["sku"] == value["sku"] for o in orders
                ):
                    raise ValueError("订单行重复或数量为零")
                orders.append(value)
                answered_paths.add("params.demand.orders")
            elif kind != "mode":
                if value <= 0 or (key in seen and seen[key] != value):
                    raise ValueError("同一参数冲突或不为正数，请统一数值")
                seen[key] = value
                seen[f"params.{key}"] = value
                answered_paths.add(f"params.{key}")
                parts = key.split(".")
                parent = params.setdefault(parts[0], {}) if len(parts) > 1 else params
                parent[parts[-1]] = value
            row.update(kind=key, value=deepcopy(value))
        except ValueError as exc:
            row["question"] = f"「{clause}」{exc}"

    if orders:
        demand = params.setdefault("demand", {})
        existing = data["params"].get("demand", {}).get("orders", [])
        by_key = {(o["order_id"], o["sku"]): o for o in existing}
        for order in orders:
            k = order["order_id"], order["sku"]
            if k in by_key and by_key[k].get("flow", "pick") != "pick":
                raise ValueError("不能覆盖其他流向的订单")
            by_key[k] = dict(by_key.get(k, {}), **order)
        demand["orders"] = list(by_key.values())
        if not existing and "target_pick_boxes" not in data["params"].get("demand", {}):
            demand.setdefault("target_pick_boxes", sum(r["boxes"] for r in orders))

    # 2. Structured clauses_patch channel (deterministic merge + conflict interception)
    if clauses_patch:
        answered_paths.update(_apply_clauses_patch(clauses_patch, params, rules, seen, intent))

    # 3. Template ledger generation & layout pre-check diagnostics
    resolved_questions: list[dict[str, Any]] = []
    unanswered_questions: list[dict[str, Any]] = []
    blocking_questions: list[dict[str, Any]] = []
    defaultable_questions: list[dict[str, Any]] = []
    layout_diagnostics: dict[str, Any] | None = None
    audit_bindings: dict[str, Any] | None = None

    if composed:
        audit_bindings = composed["audit_bindings"]
        known = {q["question_id"] for q in composed["required_questions"]}
        if set(question_answers) - known:
            raise ValueError("存在未知的模板问题编号")
        prior = {}
        if (previous_template.get("template_id"), previous_template.get("mixins")) == (
            composed["template_id"], composed["mixins"]
        ):
            prior = previous_template.get("answers", {})
        template_evidence = {
            "kind": "process_template",
            "clause": composed["template_id"],
            "answers": {},
            "template_id": composed["template_id"],
            "mixins": composed["mixins"],
            "template_mode": composed["mode"],
            "default_source": "template_default",
            "audit_bindings": audit_bindings,
        }
        layout_diagnostics = diagnose_layout_requirements(
            composed["layout_requirements"], data.get("layout"), data.get("cad")
        )
        for q in composed["required_questions"]:
            qid = q["question_id"]
            tpath = q["target_path"]
            if qid in question_answers:
                answer = normalize_patch_value(tpath, question_answers[qid], q.get("unit"))
                if tpath in answered_paths and seen.get(tpath) != answer:
                    raise ValueError(f"模板回答与参数补丁冲突：{tpath}")
                if answer is None or answer == "":
                    raise ValueError(f"模板回答为空：{qid}")
            elif tpath not in answered_paths and qid in prior:
                question_answers[qid] = prior[qid]
            is_answered = tpath in answered_paths or qid in question_answers
            if is_answered:
                resolved_questions.append(dict(q, resolved_by=tpath if tpath in answered_paths else "question_answers"))
                # If answered via question_answers directly, also apply it
                if qid in question_answers and tpath not in answered_paths:
                    ans_val = normalize_patch_value(tpath, question_answers[qid], q.get("unit"))
                    if tpath.startswith("params."):
                        _set_nested_path(params, tpath.split(".", 1)[1].split("."), ans_val)
                    elif tpath.startswith("rules."):
                        _set_nested_path(rules, tpath.split(".", 1)[1].split("."), ans_val)
                value = params if tpath.startswith("params.") else rules
                for segment in tpath.split(".")[1:]:
                    value = value[segment]
                template_evidence["answers"][qid] = deepcopy(value)
            else:
                q_rec = dict(q)
                unanswered_questions.append(q_rec)
                if q.get("blocking"):
                    blocking_questions.append(q_rec)
                    reason = "阻断确认项：正式计算前必须向甲方核实"
                else:
                    defaultable_questions.append(q_rec)
                    reason = "可先按行业默认值试算，交付前建议核实"
                req_entry = {
                    "req_id": f"tplq-{qid}",
                    "original_text": q["prompt_zh"],
                    "status": "pending_confirmation" if q.get("blocking") else "excluded",
                    "template_generated": True,
                    "scope": f"template:{composed['template_id']}",
                    "target_field": tpath,
                    "expected": q.get("default_value"),
                    "check_method": "",
                    "reason": reason,
                }
                if pending_reqs is not None:
                    pending_reqs.append(req_entry)
                else:
                    changes.upsert_requirement(hub.ws, req_entry)

        # Keep descriptive metadata out of strict runtime rule models.
        issues = [q["prompt_zh"] for q in blocking_questions]
        if not layout_diagnostics["ready"]:
            issues.append("缺少布局角色 " + ", ".join(layout_diagnostics["missing_roles"]))
        if composed["mode"] == "conveyor" and rules.get("routing_policy") == "sku_binding":
            rules.pop("routing_policy")
        if composed["mode"] == "dual_line":
            if not rules.get("operations"):
                rules.pop("operations", None)
            if "dl_wip_slots" in template_evidence["answers"]:
                capacity = sum(len(z.get("slots", [])) for z in (data.get("layout") or {}).get("zones", [])
                               if z.get("kind") == "wip_buffer")
                if capacity != params["wip"]["slots"]:
                    issues.append(f"中转位数量与已标注布局的 {capacity} 个托位不符")
        if "shift_cutoff" in composed["mixins"]:
            cutoff = "drain_all_orders" if rules.get("scheduler") == "dual_line" else "hard_cutoff"
            for key, supported in (("cutoff_mode", cutoff), ("count_in_transit_at_cutoff", False)):
                if rules.get(key) == supported:
                    rules.pop(key)
                else:
                    issues.append(f"当前引擎不支持 {key}={rules.pop(key, None)}")
            if params.get("warmup_s", 0) != 0:
                issues.append("当前引擎不支持扣除预热时间")
        if composed["mode"] != "conveyor" and not rules.get("operations"):
            rules.pop("operations", None)
        for mixin in composed["mixins"]:
            if mixin in {"amr_charging", "tail_pallet_policy", "rework_loop"}:
                issues.append(f"{mixin} 仅记录模板参数，当前原生仿真不执行该规则")
        if composed["mode"] == "exchange":
            issues.append("换盘场景需使用 simulate_exchange 核实线路、车辆与充电参数")
        if issues:
            template_evidence["question"] = "；".join(issues)
        intent.append(template_evidence)

    # Determine target design mode
    if composed:
        target_mode = TEMPLATE_MODE_TO_DESIGN_MODE.get(composed["mode"], design["mode"] or "conveyor")
    else:
        target_mode = design["mode"] or "conveyor"

    staged_params = _normalize_design_params(params)
    patch: dict[str, Any] = {"mode": target_mode, "params": staged_params, "rules": rules}
    routes = None
    prior_network = next((r for r in design["intent"] if r["kind"] == "network"), {})

    if target_mode == "conveyor":
        if bindings or "decisions" in args or not rules.get("paths") or prior_network.get("question"):
            decisions = args.get(
                "decisions", {j["id"]: j["decision"] for j in prior_network.get("junctions", []) if j["decision"]}
            )
            if not bindings:
                bindings = prior_network.get("bindings", [])
            independent = args.get("independent_lines", prior_network.get("independent_lines", False))
            routes = plan_network(
                data["layout"], data["cad"], bindings=bindings, decisions=decisions, independent_lines=independent
            )
            from cad2sim.core.network import check_sku_routes
            check_sku_routes(routes, model.deep_merge(data["params"], params).get("demand", {}))
            evidence = {
                "kind": "network",
                "clause": "输送路径",
                "source": routes["source"],
                "junctions": routes["junctions"],
                "bindings": bindings,
                "independent_lines": independent,
            }
            if routes["ready"]:
                rules["paths"] = routes["paths"]
                patch.update(
                    route_source=routes["source"], layout=dict(design["layout"], conveyors=routes["conveyors"])
                )
            else:
                evidence["question"] = "请核对 plan_routes 的连接及路径分配 " + ", ".join(
                    i["code"] for i in routes["issues"]
                )
            intent.append(evidence)
        else:
            intent.extend(r for r in design["intent"] if r["kind"] == "network")

    profile = hub.ws.load_manifest().get("active_profile", "baseline")
    if profile in hub.ws.list_profiles():
        override = hub.ws.load_profile(profile)
        for k in staged_params:
            if (
                k in override
                and model.deep_merge(override, {k: staged_params[k]}) != model.deep_merge({k: staged_params[k]}, override)
            ):
                raise ValueError(f"当前工况 {profile} 会改变编译参数 {k}，请先核对工况")

    result = model.stage(hub, patch, intent=intent)
    out = {
        "ready": result["ready"] and not blocking_questions,
        "revision": result["revision"],
        "intent": intent,
        "questions": result["questions"] + result["ai_questions"],
        "summary": result["summary"],
        "routes": routes,
    }
    if composed:
        out.update(
            {
                "template_id": composed["template_id"],
                "mixins": composed["mixins"],
                "template_mode": composed["mode"],
                "design_mode": target_mode,
                "applied_defaults": composed["defaults"],
                "resolved_questions": resolved_questions,
                "unanswered_questions": unanswered_questions,
                "blocking_questions": blocking_questions,
                "defaultable_questions": defaultable_questions,
                "layout_diagnostics": layout_diagnostics,
                "audit_bindings": audit_bindings,
                "execution_limits": issues,
                "recorded_only": [a["key"] for a in staged_params.get("assumptions", [])
                                  if a["key"].startswith("template.")],
            }
        )
    return out
