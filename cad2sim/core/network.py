"""Infer finite directed conveyor routes without changing a project's source CAD."""

import itertools
from collections import defaultdict, deque
from copy import deepcopy
from math import dist

from cad2sim.core import model
from cad2sim.core.design import Design
from cad2sim.core.ir import enrich_layout_metrics
from cad2sim.core.spatial import _seg_intersect, analyze_connections


def geometry_key(cad, layout):
    geometry = [[c["id"], c["start"], c["end"]] for c in layout.get("conveyors", [])]
    return model.digest([cad.get("sha256"), layout.get("unit_m"), geometry])


def current_inputs(hub):
    draft = hub.ws.read_ir("draft") or {}
    source = model.source_key(hub.ws)
    if draft.get("source") == source:
        design = draft["design"]
    elif hub.current():
        design = model.current_design(hub.ws)
    else:
        raise ValueError("请先解析当前图纸")
    design = Design(**design).checked()
    raw = deepcopy(design)
    if raw.get("route_source"):
        if raw.get("marks") or hub.ws.read_ir("draft_cad") or hub.ws.read_ir("cad"):
            raw["layout"].pop("conveyors", None)
        raw["route_source"] = ""
    data = model.collect(hub, raw)
    if not data["layout"].get("conveyors"):
        raise ValueError("未找到输送中心线，请先核对图层和设备映射")
    if data["cad"] and not data["cad"].get("unit_mm"):
        raise ValueError("需确认图纸单位")
    if source != model.source_key(hub.ws):
        raise ValueError("分析中图纸发生变化")
    return design, data


def _interior(point, belt):
    a, b = belt["start"], belt["end"]
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    return abs(dx * y - dy * x) <= 1e-7 * dist(a, b) and 0 < dx * x + dy * y < dx * dx + dy * dy


def _split(belts, decisions, issues, source):
    cuts, known, evidence = defaultdict(set), set(), []
    for i, a in enumerate(belts):
        for b in belts[i + 1 :]:
            if a["start"] == b["start"] and a["end"] == b["end"]:
                issues.append({"code": "overlap", "segments": [a["id"], b["id"]]})
                continue
            crossing = _seg_intersect(a["start"], a["end"], b["start"], b["end"])
            touches = [(x, y[k]) for x, y in [(a, b), (b, a)] for k in ("start", "end") if _interior(y[k], x)]
            if not crossing and not touches:
                continue
            key = "joint-" + model.digest([source, a["id"], b["id"], crossing or touches[0][1]])[:12]
            known.add(key)
            decision = decisions.get(key)
            item = {
                "id": key,
                "segments": [a["id"], b["id"]],
                "point": crossing or touches[0][1],
                "kind": "crossing" if crossing else "tee",
                "decision": decision,
            }
            evidence.append(item)
            if len(touches) > 1 or (
                touches and any(a[k] == b[j] for k in ("start", "end") for j in ("start", "end"))
            ):
                issues.append(dict(code="overlap", **item))
            elif decision == "separate":
                continue
            elif decision != "join":
                issues.append(dict(code="confirm_junction", **item))
            elif crossing:
                for c in (a, b):
                    cuts[c["id"]].add(tuple(crossing))
            else:
                cuts[touches[0][0]["id"]].add(tuple(touches[0][1]))
    if set(decisions) - known:
        raise ValueError("连接决定不属于当前图纸")
    result, original = [], {}
    for belt in belts:
        sid = belt["id"]
        middle = sorted(cuts[sid], key=lambda p: dist(p, belt["start"]))
        pts = [belt["start"], *map(list, middle), belt["end"]]
        for i, (a, b) in enumerate(itertools.pairwise(pts), 1):
            name = f"{sid}~{i}" if middle else sid
            if name in original:
                raise ValueError("拆段后的编号冲突")
            original[name] = sid
            result.append(dict(belt, id=name, start=a, end=b))
    return result, original, evidence


def _enumerate(graph, issues):
    outgoing, incoming = graph["outgoing"], graph["incoming"]
    heads = sorted(k for k, v in incoming.items() if not v)
    degree = {k: len(v) for k, v in incoming.items()}
    queue = deque(heads)
    while queue:
        for dest in outgoing[queue.popleft()]:
            degree[dest] -= 1
            if not degree[dest]:
                queue.append(dest)
    blocked = [k for k, v in degree.items() if v]
    if blocked:
        issues.append({"code": "cycle_or_downstream", "segments": blocked})
        return []
    todo = [[k] for k in reversed(heads)]
    paths = []
    while todo:
        path = todo.pop()
        tails = outgoing[path[-1]]
        if not tails:
            if len(paths) >= 256:
                issues.append({"code": "too_many_paths", "limit": 256})
                return []
            paths.append(path)
        else:
            todo.extend(path + [k] for k in sorted(tails, reverse=True))
    return paths


def plan_network(layout, cad, *, decisions=None, bindings=None, independent_lines=False):
    belts = sorted(layout["conveyors"], key=lambda b: b["id"])
    if not belts or len({c["id"] for c in belts}) != len(belts) or any(c["start"] == c["end"] for c in belts):
        raise ValueError("输送段为空、编号冲突或长度为零")
    issues = []
    source = geometry_key(cad, layout)
    belts, original, evidence = _split(belts, decisions or {}, issues, source)
    normalized = enrich_layout_metrics({"unit_m": layout["unit_m"], "conveyors": belts})
    graph = analyze_connections(normalized, tol=0)
    for pair in graph["head_on_conflicts"]:
        issues.append(dict(code="opposed_endpoints", **pair))
    by_id = {b["id"]: b for b in normalized["conveyors"]}
    candidates = []
    for path in _enumerate(graph, issues):
        candidates.append(
            {
                "route_id": "route-" + model.digest([source, path])[:12],
                "segments": path,
                "source_segments": list(dict.fromkeys(original[s] for s in path)),
                "length_m": round(sum(by_id[i]["length_m"] for i in path), 3),
                "start": by_id[path[0]]["start"],
                "end": by_id[path[-1]]["end"],
            }
        )
    components = []
    remaining = set(by_id)
    while remaining:
        component = set()
        todo = [min(remaining)]
        while todo:
            key = todo.pop()
            if key in remaining:
                remaining.remove(key)
                component.add(key)
                todo.extend(graph["incoming"][key] + graph["outgoing"][key])
        components.append(sorted(component))
    if len(components) > 1 and not independent_lines:
        issues.append({"code": "disconnected", "components": components})
    paths, used, skus = [], set(), set()
    if not bindings and len(candidates) == 1:
        bindings = [{"route_id": candidates[0]["route_id"], "skus": []}]
    elif not bindings and candidates:
        issues.append({"code": "assign_sku_paths", "choices": len(candidates)})
    for binding in bindings or []:
        via = binding.get("via", [])
        matches = [
            r
            for r in candidates
            if binding.get("route_id", r["route_id"]) == r["route_id"]
            and all(k in r["segments"] or k in r["source_segments"] for k in via)
        ]
        if len(matches) != 1:
            issues.append(
                {
                    "code": "ambiguous_or_missing_path",
                    "binding": binding,
                    "choices": [r["route_id"] for r in matches],
                }
            )
            continue
        selected = matches[0]["segments"]
        keys = binding["skus"] or [None]
        if skus.intersection(keys):
            issues.append({"code": "duplicate_sku_or_default", "binding": binding})
            continue
        skus.update(keys)
        used.update(selected)
        paths.append({"segments": selected, "skus": binding["skus"]})
    if bindings and set(by_id) - used:
        issues.append({"code": "unused_segments", "segments": sorted(set(by_id) - used)})
    return {
        "source": source,
        "ready": not issues,
        "issues": issues,
        "junctions": evidence,
        "graph": graph,
        "candidates": candidates,
        "segment_origin": original,
        "conveyors": normalized["conveyors"],
        "paths": paths if not issues else [],
    }


def check_sku_routes(result, demand):
    needed = {o["sku"] for o in demand.get("orders", []) if o.get("flow", "pick") == "pick"}
    if result["ready"] and needed and all(path["skus"] for path in result["paths"]):
        missing = needed - {s for path in result["paths"] for s in path["skus"]}
        if missing:
            result.update(ready=False, paths=[])
            result["issues"].append({"code": "missing_sku_routes", "skus": sorted(missing)})


def plan_routes(hub, args):
    design, data = current_inputs(hub)
    result = plan_network(data["layout"], data["cad"], **args)
    demand = data["params"].get("demand", {})
    check_sku_routes(result, demand)
    if result["ready"]:
        if design["mode"] not in ("", "conveyor"):
            raise ValueError("中心线路由仅用于连续输送，不能覆盖其他工艺")
        result["patch"] = {
            "mode": "conveyor",
            "route_source": result["source"],
            "layout": dict(design["layout"], conveyors=result["conveyors"]),
            "rules": dict(design["rules"], paths=result["paths"]),
        }
    return result
