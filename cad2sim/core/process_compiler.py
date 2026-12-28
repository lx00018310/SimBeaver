"""Compile complete clauses only. An Agent may supply explicit, reviewable interpretations."""

import re
from copy import deepcopy

from cad2sim.core import model
from cad2sim.core.network import current_inputs, geometry_key, plan_network
from cad2sim.kernel.operations import Operation

NUMBER = r"(\d+(?:\.\d+)?)"
NAME = r"(扫码|称重|贴标|封箱|包装|质检|打包|分拣)"
TIME = r"(毫秒|秒|分钟)"
SECONDS = {"毫秒": 0.001, "秒": 1, "分钟": 60}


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


def compile_process(hub, args):
    with hub.ws.write_lock():
        draft = hub.ws.read_ir("draft") or {}
        base = draft.get("revision") or model.saved_design(hub.ws).get("revision")
        if "base_revision" in args and args["base_revision"] != base:
            raise ValueError("草稿已变更，请重新读取 get_context")
        design, data = current_inputs(hub)
        if design["mode"] not in ("", "conveyor"):
            raise ValueError("仅支持连续输送工艺，不可覆盖其他模式")
        if design["route_source"] and design["route_source"] != geometry_key(data["cad"], data["layout"]):
            raise ValueError("图纸已变更，请重新核对绑定")
        return _compile(hub, args, design, data)


def _compile(hub, args, design, data):
    intent = [r for r in design["intent"] if not r.get("question") and r["kind"] != "network"]
    pending = {r["clause"]: r for r in design["intent"] if r.get("question") and r["kind"] != "network"}
    clauses = list(
        dict.fromkeys(
            list(pending) + [c.strip() for c in re.split(r"[，,；;。\n]", args.get("text", "")) if c.strip()]
        )
    )
    resolutions = args.get("resolutions", {})
    if set(resolutions) - set(clauses):
        raise ValueError("回答必须逐字对应本次或待处理的条款")
    if not clauses and not args.get("bindings") and not args.get("decisions"):
        raise ValueError("请提供业务描述或路径决定")
    params = deepcopy(design["params"])
    rules = deepcopy(data["process"].get("rules", {}))
    ops = rules.setdefault("operations", [])
    seen, bindings, orders = {}, list(args.get("bindings", [])), []
    previous = None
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
            elif kind != "mode":
                if value <= 0 or (key in seen and seen[key] != value):
                    raise ValueError("同一参数冲突或不为正数，请统一数值")
                seen[key] = value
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

    patch = {"mode": "conveyor", "params": params, "rules": rules}
    routes = None
    prior_network = next((r for r in design["intent"] if r["kind"] == "network"), {})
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
        for k in ("physical", "demand", "shift_hours"):
            if (
                k in params
                and k in override
                and model.deep_merge(override, {k: params[k]}) != model.deep_merge({k: params[k]}, override)
            ):
                raise ValueError(f"当前工况 {profile} 会改变编译参数 {k}，请先核对工况")
    result = model.stage(hub, patch, intent=intent)
    return {
        "ready": result["ready"],
        "revision": result["revision"],
        "intent": intent,
        "questions": result["questions"] + result["ai_questions"],
        "summary": result["summary"],
        "routes": routes,
    }
