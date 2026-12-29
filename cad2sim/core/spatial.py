"""Spatial query, geometric measurement, candidate detection, and connection analysis."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any


def measure_distance(p1: list[float] | tuple[float, float], p2: list[float] | tuple[float, float], unit_m: float = 0.001) -> dict[str, Any]:
    dx = float(p2[0]) - float(p1[0])
    dy = float(p2[1]) - float(p1[1])
    raw = math.hypot(dx, dy)
    return {
        "dx_raw": round(dx, 4),
        "dy_raw": round(dy, 4),
        "distance_raw": round(raw, 4),
        "distance_m": round(raw * unit_m, 6),
        "unit_m": unit_m,
    }


def measure_conveyor(layout: dict[str, Any], conveyor_id: str) -> dict[str, Any]:
    unit_m = float(layout.get("unit_m", 0.001))
    for cv in layout.get("conveyors", []):
        if cv["id"] == conveyor_id:
            dist = measure_distance(cv["start"], cv["end"], unit_m=unit_m)
            dx = cv["end"][0] - cv["start"][0]
            dy = cv["end"][1] - cv["start"][1]
            angle_deg = round(math.degrees(math.atan2(dy, dx)), 2)
            return {
                "id": conveyor_id,
                "start": cv["start"],
                "end": cv["end"],
                "length_m": dist["distance_m"],
                "direction_deg": angle_deg,
                "kind": cv.get("kind", "main"),
            }
    raise KeyError(f"未找到输送段：{conveyor_id}")


def query_region(
    layout: dict[str, Any],
    bbox: list[float],
    *,
    layers: list[str] | None = None,
) -> dict[str, Any]:
    """Query stations, conveyors, zones, and road nodes inside [xmin, ymin, xmax, ymax]."""
    if len(bbox) != 4:
        raise ValueError("bbox 必须为 [xmin, ymin, xmax, ymax]")
    xmin, ymin, xmax, ymax = [float(v) for v in bbox]
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    layer_set = set(layers) if layers else None

    def in_box(pt: list[float] | tuple[float, float]) -> bool:
        return xmin <= float(pt[0]) <= xmax and ymin <= float(pt[1]) <= ymax

    stations = [
        s
        for s in layout.get("stations", [])
        if in_box([s["x"], s["y"]]) and (not layer_set or s.get("layer") in layer_set)
    ]
    from cad2sim.quality.checks import _segment_hit
    zones = [z for z in layout.get("zones", [])
             if z["x_min"] <= xmax and z["x_max"] >= xmin and z["y_min"] <= ymax and z["y_max"] >= ymin
             and (not layer_set or z.get("layer") in layer_set)]
    conveyors = [
        c
        for c in layout.get("conveyors", [])
        if _segment_hit(c["start"], c["end"], (xmin, ymin, xmax, ymax), 0) is not None and (not layer_set or c.get("layer") in layer_set)
    ]
    road_nodes = [
        n
        for n in layout.get("road_network", {}).get("nodes", [])
        if in_box([n["x"], n["y"]])
    ]
    return {
        "bbox": [xmin, ymin, xmax, ymax],
        "unit_m": layout.get("unit_m", 0.001),
        "stations": stations,
        "conveyors": conveyors,
        "road_nodes": road_nodes,
        "zones": zones,
        "counts": {
            "stations": len(stations),
            "conveyors": len(conveyors),
            "road_nodes": len(road_nodes),
            "zones": len(zones),
        },
    }


def detect_equipment_candidates(
    entities: list[dict[str, Any]],
    *,
    excluded_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Group repeated CAD block/equipment entities with evidence and counter-evidence.

    Count match alone NEVER confirms a functional role — returns structured candidates
    for batch confirmation with individual exception exclusion.
    """
    excluded = set(excluded_ids or [])
    by_sig: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for idx, ent in enumerate(entities):
        eid = str(ent.get("id") or f"ent-{idx + 1}")
        if eid in excluded:
            continue
        bname = str(ent.get("block") or ent.get("name") or ent.get("kind") or "unknown")
        points = ent.get("points") or [[ent.get("x", 0), ent.get("y", 0)]]
        xs, ys = zip(*points)
        dims = ent.get("local_size") or [ent.get("width", max(xs)-min(xs)), ent.get("height", max(ys)-min(ys))]
        w, h = (round(float(v), 1) for v in dims)
        sig = f"{bname}|{w}x{h}"
        by_sig[sig].append(
            {
                "id": eid,
                "block": bname,
                "x": ent.get("x", (max(xs)+min(xs))/2),
                "y": ent.get("y", (max(ys)+min(ys))/2),
                "rotation": ent.get("rotation"),
                "nearby_text": " ".join(dict.fromkeys(filter(None, [ent.get("text"), *ent.get("attributes", []),
                                       *(n.get("text") for n in ent.get("nested_texts", []))]))),
                "layer": ent.get("layer", ""),
            }
        )

    groups = []
    for sig, items in sorted(by_sig.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        bname, dims = sig.rsplit("|", 1)
        texts = sorted({it["nearby_text"] for it in items if it["nearby_text"]})
        counter_evidence = []
        if len(items) > 1 and not texts:
            counter_evidence.append("仅凭重复块数量与尺寸无法唯一确认业务角色，需结合邻接输送线或人工核图")
        groups.append(
            {
                "group_signature": sig,
                "block": bname,
                "dimensions": dims,
                "repeat_count": len(items),
                "nearby_texts": texts,
                "evidence": {
                    "block_name": bname,
                    "dimensions": dims,
                    "rotations": sorted({it["rotation"] for it in items if it["rotation"] is not None}),
                    "layers": sorted({it["layer"] for it in items if it["layer"]}),
                },
                "counter_evidence": counter_evidence,
                "confirmed_role": None,
                "members": items,
            }
        )

    return {
        "group_count": len(groups),
        "excluded_ids": sorted(excluded),
        "groups": groups,
    }


def _seg_intersect(a1: list[float], a2: list[float], b1: list[float], b2: list[float]) -> list[float] | None:
    """Return strict interior intersection point of two 2D segments, or None."""
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
    if 0 < t < 1 and 0 < u < 1:
        return [x1 + t * (x2 - x1), y1 + t * (y2 - y1)]
    return None


def analyze_connections(layout: dict[str, Any], *, tol: float = 0.0) -> dict[str, Any]:
    """Analyze directed conveyor connectivity: breakpoints, crossings, branches, and reversed pairs."""
    conveyors = layout.get("conveyors", [])
    crossings: list[dict[str, Any]] = []
    for i in range(len(conveyors)):
        for j in range(i + 1, len(conveyors)):
            pt = _seg_intersect(
                conveyors[i]["start"],
                conveyors[i]["end"],
                conveyors[j]["start"],
                conveyors[j]["end"],
            )
            if pt is not None:
                crossings.append({"a": conveyors[i]["id"], "b": conveyors[j]["id"], "point": pt})

    def near(p1: list[float], p2: list[float]) -> bool:
        return math.hypot(p1[0] - p2[0], p1[1] - p2[1]) <= tol

    outgoing: dict[str, list[str]] = {c["id"]: [] for c in conveyors}
    incoming: dict[str, list[str]] = {c["id"]: [] for c in conveyors}
    head_on_conflicts: list[dict[str, Any]] = []

    for c1 in conveyors:
        for c2 in conveyors:
            if c1["id"] == c2["id"]:
                continue
            if near(c1["end"], c2["start"]):
                outgoing[c1["id"]].append(c2["id"])
                incoming[c2["id"]].append(c1["id"])
            elif near(c1["end"], c2["end"]) and c1["id"] < c2["id"]:
                head_on_conflicts.append(
                    {"a": c1["id"], "b": c2["id"], "point": c1["end"], "reason": "end_to_end_opposed_direction"}
                )

    # Two incoming tails sharing a real downstream segment form a merge.
    head_on_conflicts = [pair for pair in head_on_conflicts
                         if not set(outgoing[pair["a"]]).intersection(outgoing[pair["b"]])]
    branches = [cid for cid, outs in outgoing.items() if len(outs) > 1]
    merges = [cid for cid, ins in incoming.items() if len(ins) > 1]
    isolated = [cid for cid in outgoing if not outgoing[cid] and not incoming[cid]] if len(conveyors) > 1 else []

    return {
        "conveyor_count": len(conveyors),
        "outgoing": outgoing,
        "incoming": incoming,
        "crossings": crossings,
        "head_on_conflicts": head_on_conflicts,
        "branch_points": branches,
        "merge_points": merges,
        "isolated_segments": isolated,
    }

def inspect_drawing(cad, *, layers=None, bbox=None, excluded_ids=None, repeat_count=None):
    """Identify block instances from CAD geometry. SVG labels use the same IDs as the results."""
    from html import escape
    import math

    if not cad or not cad.get("entities"):
        raise ValueError("请先解析图纸")
    if bbox and (bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
        raise ValueError("区域应按最小、最大坐标排列")
    if layers == []:
        raise ValueError("请指定非空图层列表，或省略 layers 以查看全部图层")
    blocks, shapes = [], []
    for i, e in enumerate(cad["entities"]):
        pts = e.get("points")
        if not pts or layers and e.get("layer") not in layers:
            continue
        x, y = zip(*[(p[0], p[1]) for p in pts])
        if not all(math.isfinite(v) for v in (*x, *y)):
            raise ValueError("图元包含无效坐标")
        l, r, b, t = min(x), max(x), min(y), max(y)
        if bbox and (l > bbox[2] or b > bbox[3] or r < bbox[0] or t < bbox[1]):
            continue
        shapes.append((x, y))
        if e.get("name") and e.get("type") == "INSERT":
            blocks.append(dict(id=e.get("id") or f"ent-{i+1}", block=e["name"],
                               width=r-l, height=t-b, x=(l+r)/2, y=(b+t)/2, layer=e.get("layer"),
                               rotation=e.get("rotation"), text=e.get("text", ""), local_size=e.get("local_size"),
                               attributes=e.get("attributes", []), nested_texts=e.get("nested_texts", [])))
    if not shapes:
        raise ValueError("指定图层或区域没有图元")
    result = detect_equipment_candidates(blocks, excluded_ids=excluded_ids)
    if repeat_count:
        result["groups"] = [g for g in result["groups"] if g["repeat_count"] == repeat_count]
        result["group_count"] = len(result["groups"])
    x0, y0, x1, y1 = bbox or [min(min(x) for x,y in shapes), min(min(y) for x,y in shapes),
                               max(max(x) for x,y in shapes), max(max(y) for x,y in shapes)]
    width, height = max(x1-x0, 1), max(y1-y0, 1)
    size = max(width, height)/120
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {-y1} {width} {height}">',
           f'<g fill="none" stroke="#62738a" stroke-width="{size/14}">']
    preview = len(shapes) <= 10000 and sum(len(x) for x, _ in shapes) <= 50000
    for x,y in (shapes if preview else ()):
        points = " ".join(f"{a:g},{-b:g}" for a,b in zip(x,y))
        svg.append(f'<polyline points="{points}"/>')
    svg.append(f'</g><g fill="#c32723" font-size="{size}" text-anchor="middle">')
    for idx, group in enumerate(result["groups"], 1):
        for j, m in enumerate(group["members"], 1):
            m["label"] = f"{idx}.{j}"
            if not preview:
                continue
            svg.append(f'<text x="{m["x"]}" y="{-m["y"]}"><title>{escape(m["id"])}</title>{m["label"]}</text>')
    return dict(result, svg="".join(svg)+"</g></svg>" if preview else "", svg_truncated=not preview,
                unit_mm=cad.get("unit_mm"), source=cad.get("sha256"),
                diagnostic=cad.get("diagnostic"), unsupported=cad.get("unsupported"), count=len(shapes))
