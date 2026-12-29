"""Compile source evidence and a reviewable design. No writes until a proposal is staged."""

from __future__ import annotations

import hashlib
import json

from cad2sim.core.design import (
    Design,
    extract,
    extract_rules,
    infer_mode,
    process_for,
)
from cad2sim.core.ir import deep_merge, enrich_layout_metrics
from cad2sim.plugins.inputs.cad_dxf import ROLES


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def sources(ws):
    for entry in ws.load_manifest().get("sources", []):
        if entry.get("role") == "diff_base":
            continue
        path = (ws.root / entry["path"]).resolve()
        if not path.is_relative_to(ws.root) or not path.is_file():
            raise ValueError(f"资料不存在或路径越界 {entry['path']}")
        yield entry, path


def source_hashes(ws):
    from cad2sim.plugins.inputs.cad_dxf import source_hash

    return [(e["path"], source_hash(p)) for e, p in sources(ws)]


def manifest_key(manifest, hashes, *, legacy=False, include_diff_base=False):
    data = dict(manifest)
    data.pop("reviewed_source", None)
    if not legacy:
        data.pop("name", None)
        if not include_diff_base and "sources" in data:
            data["sources"] = [e for e in data["sources"] if e.get("role") != "diff_base"]
    return digest([data, hashes])


def source_key(ws, *, legacy=False):
    return manifest_key(ws.load_manifest(), source_hashes(ws), legacy=legacy)


def matches_source(stored, manifest, hashes):
    return (stored == manifest_key(manifest, hashes)
            or stored == manifest_key(manifest, hashes, include_diff_base=True)
            or stored == manifest_key(manifest, hashes, legacy=True))


def profile_key(ws, name=None):
    name = name or ws.load_manifest().get("active_profile", "baseline")
    return digest([name, ws.profile_overrides(name)])


def saved_design(ws):
    path = ws.root / "design.json"
    return json.loads(path.read_bytes()) if path.exists() else {}


def reviewed(ws):
    conf = saved_design(ws)
    manifest = ws.load_manifest()
    stored = conf.get("source") if conf else manifest.get("reviewed_source")
    if not stored or not matches_source(stored, manifest, source_hashes(ws)):
        return False
    return not conf or conf.get("content_key") == digest([stored, conf.get("design"), conf.get("revision")])


def current_design(ws):
    defaults = ws.load_manifest().get("design", {})
    return saved_design(ws).get("design", defaults)


def collect(hub, design):
    ws = hub.ws
    bundle = {"layout": {}, "process": {}, "params": {}}
    cad, used, notes, warnings, annotations = {}, [], [], [], []
    for entry, path in sources(ws):
        if entry.get("role") == "reference":
            if entry.get("plugin") != "doc-excel":
                raise ValueError("仅支持将 Excel 登记为参考表")
            warnings.append(f"{path.name} 仅作参考，未自动转换为订单")
            used.append(dict(path=entry["path"], plugin="doc-excel", role="reference"))
            continue
        if entry.get("role") == "annotation":
            annotations.append((entry, path))
            continue
        pid = entry.get("plugin") or hub.registry.detect_input_plugin(path)
        if not pid:
            raise ValueError(f"不支持的资料 {path.name}")
        patch = hub.registry.safe_call(pid, "ingest", path, {"workspace": str(ws.root), "design": design})
        if "cad" in patch:
            cad = patch["cad"]
        if patch.get("document", {}).get("format") == "pptx":
            doc = patch["document"]
            for slide in doc["slides"]:
                text = [*slide["texts"], *(" | ".join(row) for table in slide["tables"] for row in table)]
                notes.append(f"{path.name} 第{slide['slide_number']}页 " + "\n".join(text))
            warnings.extend(f"{path.name} {q['message']}" for q in doc["open_questions"])
        if "notes" in patch:
            notes.append(patch["notes"])
        if patch.get("layout") and bundle["layout"]:
            raise ValueError("存在多个主布局，请只保留一份主图或模型。标注需绑定图纸摘要")
        if patch.get("params", {}).get("demand", {}).get("orders") and bundle["params"].get("demand", {}).get("orders"):
            raise ValueError("多份资料同时提供订单，请明确主订单表并将其他表设为参考")
        for key in bundle:
            if patch.get(key):
                bundle[key] = deep_merge(bundle[key], patch[key])
        used.append(dict(path=entry["path"], plugin=pid))
    if len(annotations) > 1:
        raise ValueError("只能绑定一份设备标注")
    for entry, path in annotations:
        if not cad or entry.get("for_sha256") != cad["sha256"]:
            warnings.append(f"已停用与当前图纸不匹配的标注 {path.name}")
            continue
        if (
            set(design["layout"]) - {"station_bindings"}
            or design["mapping"]
            or design["marks"]
            or design["template"]
            or design["reverse"]
        ):
            raise ValueError("已有绑定的精细标注，请在标注文件中修订布局")
        detailed = hub.registry.safe_call("preset-json", "ingest", path)["layout"]
        detailed.update(drawing=bundle["layout"]["drawing"], annotation=path.name)
        bundle["layout"] = detailed
        used.append(dict(path=entry["path"], plugin="preset-json", role="annotation"))
        warnings.append(f"布局采用绑定标注 {path.name}，请核对设备和接驳点")
    if design["marks"]:
        warnings.append(f"已使用 {len(design['marks'])} 个手工标注，位置以毫米记录")
    if cad.get("template_matches"):
        warnings.append("复用同名图层或同名同尺寸图块，请核对用途 " + "、".join(cad["template_matches"]))
    if cad.get("template_skipped"):
        warnings.append("名称或尺寸不符，未套用 " + "、".join(cad["template_skipped"]))
    if cad.get("rack_positions") and not bundle["layout"].get("annotation"):
        warnings.append("成品托位按最近码垛机分组，请核对归属")
    profiles = bundle["params"].get("demand", {}).get("sku_profiles", {})
    sampled = sum(
        "随机套用" in str(spec.get("source", "")) for spec in profiles.values() if isinstance(spec, dict)
    )
    if sampled:
        warnings.append(f"{sampled} 个 SKU 的层规来自抽样套用，产能按此假设计算")
    if cad.get("diagnostic"):
        warnings.append("解码器提示，需核对图纸完整性 · " + cad["diagnostic"])
    if cad.get("unsupported"):
        warnings.append("未展开实体 " + str(cad["unsupported"]))
    if design.get("route_source"):
        from cad2sim.core.network import geometry_key
        if geometry_key(cad, bundle["layout"]) != design["route_source"]:
            raise ValueError("图纸或中心线已经变化，必须重新核对拓扑绑定")
    if "station_bindings" in design["layout"]:
        if not bundle["layout"].get("annotation") or len(design["layout"]) != 1:
            raise ValueError("设备图块绑定仅适用于已绑定的精细标注")
        bind_equipment(bundle["layout"], cad, design["layout"]["station_bindings"])
    elif design["layout"]:
        if not bundle["layout"]:
            raise ValueError("人工标注需要先导入 CAD")
        bundle["layout"] = deep_merge(bundle["layout"], design["layout"])
        warnings.append("布局中有人工覆盖的字段 " + ", ".join(design["layout"]))
    if bundle["layout"]:
        from cad2sim.core.validator import validate_document

        errors = validate_document("layout", bundle["layout"])
        if errors:
            raise ValueError(f"布局 {errors[0].path} {errors[0].message}")
        bundle["layout"] = enrich_layout_metrics(bundle["layout"])
    if design["mode"]:
        from cad2sim.core.design import process_mode

        if bundle["process"] and process_mode(bundle["process"]) != design["mode"]:
            raise ValueError("资料中已定义其他工艺，请核对工艺文件和所选流程")
        if not bundle["process"]:
            bundle["process"] = process_for(design["mode"])
    if design.get("rules") and bundle["process"]:
        bundle["process"]["rules"] = deep_merge(bundle["process"].get("rules", {}), design["rules"])
    if bundle["params"] or design["params"]:
        base = dict(version="1.0", physical={}, equipment={}, agv={}, demand={})
        bundle["params"] = deep_merge(deep_merge(base, bundle["params"]), design["params"])
    return dict(**bundle, cad=cad, notes=notes, warnings=warnings, ingested=used)


def bind_equipment(layout, cad, bindings):
    """Align annotated equipment bases to selected blocks, preserving working points."""
    stations = {s["id"]: s for s in layout["stations"]}
    blocks = {e["id"]: e for e in cad["entities"] if e["type"] == "INSERT" and not e.get("manual")}
    used = set()
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError("请按设备编号指定图块")
    for sid, refs in bindings.items():
        station = stations.get(sid)
        if not station or station["kind"] not in ("palletizer", "depalletizer"):
            raise ValueError(f"非拆码垛设备 {sid}")
        if not isinstance(refs, list) or len(refs) != 1 + len(station.get("racks", [])):
            raise ValueError(f"{sid} 需要设备及按托位顺序排列的图块")
        for ref in refs:
            if not isinstance(ref, str) or ref not in blocks or ref in used:
                raise ValueError(f"{sid} 图块缺失或重复")
            used.add(ref)
        x,y = (round((min(axis) + max(axis)) / 2) for axis in zip(*blocks[refs[0]]["points"], strict=True))
        station.update(entity=refs[0], x=x, y=y)
        if station.get('racks'):
            station['rack_entities'] = refs[1:]


def summarize(data):
    layout = data["layout"]
    cad = {k: v for k, v in data["cad"].items() if k != "entities"}
    params = data["params"].copy()
    demand = params.get("demand", {})
    params["demand"] = {
        k: v for k, v in demand.items() if k not in ("orders", "sku_profiles", "vehicle_totals", "shipping_manifest")
    }
    params["demand"].update(
        order_lines=len(demand.get("orders", [])), skus=len(demand.get("sku_profiles", {}))
    )
    return dict(
        cad=cad,
        stations=layout.get("stations", []),
        conveyors=layout.get("conveyors", []),
        drawing=layout.get("drawing"),
        annotation=layout.get("annotation"),
        bounds=layout.get("bounds"),
        notes=data["notes"],
        params=params,
        rules=data["process"].get("rules", {}),
        warnings=data["warnings"],
        roles=ROLES,
    )


def _edit_operations(text, rules, existing, questions):
    """Text edits preserve omitted operations and properties, even on a repeated proposal."""
    import copy
    import re

    if not existing:
        return rules
    ops = copy.deepcopy(existing)
    edits = rules.pop("operations", [])
    for op in edits:
        hits = [x for x in ops if x["name"] == op["name"] and x["after"] == op["after"]]
        if len(hits) > 1:
            questions.append(f"{op['name']} 匹配多个工位，请指定对象")
        elif hits:
            if not re.search(r"工位并行", text):
                op.pop("parallel", None)
            hits[0].update(op)
        elif any(x["name"] == op["name"] for x in ops):
            questions.append(f"请确认要移动还是新增 {op['name']}")
        else:
            ops.append(op)
    changed = bool(edits)
    number = {v: i for i, v in enumerate("零一二三四五六七八九十")}
    for name in {x["name"] for x in ops}:
        m = re.search(re.escape(name) + r"(?:时间|用时|耗时|节拍)?\s*(?:从\s*([\d.零一二三四五六七八九十]+)\s*秒)?\s*(?:改成|调为|改为|改到)\s*([\d.零一二三四五六七八九十]+)\s*秒", text)
        if not m:
            continue
        changed = True
        hits = [x for x in ops if x["name"] == name]
        old, new = (number.get(x, x) for x in m.groups())
        if len(hits) != 1 or (old is not None and float(old) != hits[0]["seconds"]):
            questions.append(f"{name} 目标不唯一或旧值不符，请核对")
        else:
            hits[0]["seconds"] = float(new)
    if changed:
        rules["operations"] = ops
    elif re.search(r"(?:改成|改为|调为|改到).{0,10}秒", text) and not rules:
        questions.append("无法确定修改工位，请指明位置和时长")
    return rules


def stage(hub, patch, use_ai=False, *, intent=None):
    ws = hub.ws
    signature = source_key(ws)
    old = ws.read_ir("draft")
    base = old["design"] if old and old["source"] == signature else current_design(ws)
    confirmed = saved_design(ws)
    if (not old or old["source"] != signature) and confirmed and confirmed.get("source") != signature:
        base = {}
        drawing = confirmed.get("drawing")
        if drawing:
            from cad2sim.plugins.inputs.cad_dxf import source_hash

            if any(e.get("plugin") == "cad-dxf" and source_hash(p) == drawing for e, p in sources(ws)):
                base = {
                    k: v
                    for k, v in confirmed["design"].items()
                    if k in ("unit_mm", "unit_override_reason", "road_snap_mm", "mapping", "marks", "layout", "mode", "rules", "template", "reverse", "route_source")
                }
    if "intent" in patch:
        raise ValueError("请通过 compile_process 更新需求依据")
    if intent is not None:
        base = dict(base, intent=intent)
    Design(**patch).checked()
    text = patch.get("text", "").strip()
    import re
    edits = old.get("edit_questions", []) if old and old["source"] == signature else []
    answers = (
        old.get("ai_questions", [])
        if old and old["source"] == signature
        else []
    )
    if text and text != base.get("text"):
        edits = []
        parsed = extract(text)
        suggested = {"params": parsed}
        if re.search("已经核对|已核实|已确认", text):
            answers = [a for a in answers if not any(k in text and k in a for k in ("箱距", "线速", "班次", "托位", "积放"))]
        if rules := _edit_operations(text, extract_rules(text), base.get("rules", {}).get("operations"), edits):
            suggested["rules"] = rules
        if (mode := infer_mode(text)) and not base.get("mode"):
            suggested["mode"] = mode
        if parsed.get("demand"):
            target = parsed["demand"]["target_pick_boxes"]
            if base.get("params", {}).get("demand", {}).get("orders"):
                raise ValueError(f"请先核对订单合计与目标 {target}")
        base = deep_merge(base, suggested)
    if (
        base.get("marks")
        and patch.get("unit_mm", base.get("unit_mm")) != base.get("unit_mm")
        and patch.get("marks", base["marks"])
    ):
        raise ValueError("更换单位前请移除现有毫米标注")
    if use_ai:
        raise ValueError("CAD2Sim 已移除内置模型客户端，请由外部 AI Agent 直接调用工具")
    merged = dict(base, **patch)
    if intent is None:
        for section in ("rules", "params"):
            if patch.get(section):
                merged[section] = deep_merge(base.get(section, {}), patch[section])
    design = Design(**merged).checked()
    data = collect(hub, design)
    profile = ws.load_manifest().get("active_profile", "baseline")
    if overrides := ws.profile_overrides(profile):
        data["params"] = deep_merge(data["params"], overrides)
        data["warnings"].append(f"方案 {profile} 中的同名参数优先，试算可在运行工况覆盖")
    summary = summarize(data)
    summary["profile_key"] = profile_key(ws)
    check = hub.registry.safe_call("physics-validator", "before_simulate", data)
    problems = edits + [i["message"] for i in check["issues"]]
    problems.extend(row["question"] for row in design["intent"] if row.get("question"))
    if re.search("返工|回流|重新扫码", design["text"]):
        problems.append("当前模型不支持自动执行返工，请核对判定条件、返回路径和超限出口")
    if data["cad"] and not data["cad"]["unit_mm"]:
        problems.insert(0, "图纸未声明单位，请指定每图纸单位对应的毫米数")
    if "shift_hours" not in data["params"]:
        problems = ["请填写班次时长（小时）" if "'shift_hours'" in p else p for p in problems]
    if not data["ingested"]:
        problems.insert(0, "请先上传资料")
    if data["cad"] and not data["cad"]["entities"]:
        problems.insert(0, "图纸中没有可用几何")
    if data["layout"] and not data["layout"].get("annotation"):
        for item in data["cad"].get("candidates", []):
            if item["status"] in ("conflict", "suggested"):
                problems.append(f"{item['key']} 存在多义或只有部分标注，请选择用途、逐个映射或忽略")
    if data["layout"]:
        import re

        notes = "\n".join([design["text"], *data["notes"]])
        if check["artifacts"].get("topology", {}).get("mode") == "conveyor":
            operations = summary["rules"].get("operations", [])
            for name in ("扫码", "称重", "贴标", "封箱", "包装", "质检"):
                if re.search(rf"{name}(?:用时|耗时|节拍)?\s*[\d.]+\s*秒", notes) and not any(
                    name in o["name"] for o in operations
                ):
                    problems.append(
                        f"请明确{name}位置与用时，例如「第1段后{name}2秒」，或在工艺规则中指定输送段"
                    )
            active_text = re.sub(r"(?:无需|不需要|不|无|取消)(?:计划)?(?:停机|分流)", "", design["text"])
            if "停机" in active_text and not any(op.get("pauses") for op in operations):
                problems.append("请在对应工序的 pauses 中填写停机起止秒数，或移除停机要求")
            if "分流" in active_text and not summary["rules"].get("paths"):
                problems.append("请在 paths 中指定各 SKU 的输送路线，或移除分流要求")
        for label, kind in (("码垛机", "palletizer"), ("拆垛机", "depalletizer")):
            expected = re.findall(label + r"(?:数量)?\s*[:：]?\s*(\d+)\s*台", notes)
            expected += re.findall(r"(\d+)\s*台\s*" + label, notes)
            count = sum(s["kind"] == kind for s in data["layout"]["stations"])
            if any(int(n) != count for n in expected):
                problems.append(f"{label}图上识别 {count} 台，需求为 {' / '.join(expected)} 台，请核对映射")
    if source_key(ws) != signature:
        raise ValueError("资料已变动，请重新分析")
    token = digest([signature, design, summary, answers, problems, confirmed.get("revision")])
    draft = dict(
        design=design,
        source=signature,
        revision=token,
        summary=summary,
        questions=problems,
        edit_questions=edits,
        ai_questions=answers,
        ready=not problems and not answers,
        topology=check["artifacts"].get("topology"),
    )
    ws.write_ir("draft_cad", {"revision": token, "cad": data["cad"]})
    ws.write_ir("draft", draft)
    return draft


def inspection_cad(ws):
    draft = ws.read_ir("draft") or {}
    preview = ws.read_ir("draft_cad") or {}
    if draft and draft.get("source") == source_key(ws) and preview.get("revision") == draft["revision"]:
        return preview["cad"]
    return ws.read_ir("cad") or {}
