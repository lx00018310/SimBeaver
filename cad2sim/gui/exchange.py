"""Portable CAD-backed exchange viewer. Input routes are explicit, never inferred from text."""

import heapq
import itertools
import json
import math
from pathlib import Path

from cad2sim.core import model
from cad2sim.core.validator import load_schema, validate_document
from cad2sim.kernel.exchange import LEGS
from cad2sim.plugins.inputs.cad_dxf import read_cad, source_hash
from cad2sim.quality.cad_overlay import check_overlay


def routes(layout, scenario):
    issues = validate_document("exchange_map", layout)
    if issues:
        raise ValueError(f"{issues[0].path} {issues[0].message}")
    slots = layout["slots"]
    nodes = layout["nodes_mm"]
    stops = ["dock", "home", "drop", "empty"] + [
        p for pair in slots.values() for p in pair
    ]
    if set(slots) != {line["name"] for line in scenario["lines"]} or len(
        set(stops)
    ) != len(stops):
        raise ValueError("产线与工位映射不一致")
    if not all(math.isfinite(v) for p in nodes.values() for v in p):
        raise ValueError("节点坐标必须为有限数")
    graph = {key: {} for key in nodes}
    for link in layout["links"]:
        a, b = link["a"], link["b"]
        if a not in nodes or b not in nodes or a == b or b in graph[a]:
            raise ValueError(f"无效或重复的路径 {a} → {b}")
        length = math.dist(nodes[a], nodes[b])
        if not math.isfinite(length) or not length:
            raise ValueError("路径长度必须为有限正数")
        graph[a][b] = graph[b][a] = length

    def shortest(start, end):
        queue = [(0, start, [])]
        visited = set()
        while queue:
            d, u, prev = heapq.heappop(queue)
            if u in visited or u not in graph:
                continue
            visited.add(u)
            path = prev + [u]
            if u == end:
                return path
            for v, distance in graph[u].items():
                if v not in visited:
                    heapq.heappush(queue, (d + distance, v, path))
        raise ValueError(f"路径未连通 {start} → {end}")

    paths = {"dock": shortest("home", "dock"), "empty": shortest("drop", "empty")}
    paths["undock"] = paths["dock"][::-1]
    by_slot = {}
    for slot in stops[4:]:
        trip = ["home", slot, "drop", "empty", slot, "home"]
        by_slot[slot] = {leg: shortest(a, b) for leg, a, b in zip(LEGS, trip, trip[1:])}
    return {"layout": layout, "paths": paths, "trips": by_slot}


def geometry(hub, layout, scenario):
    ws = hub.ws
    g = routes(layout, scenario)
    cad = model.inspection_cad(ws)
    draft = ws.read_ir("draft") or {}
    if (
        not cad.get("unit_mm")
        or cad.get("sha256") != layout["drawing"]
        or (draft.get("source") != model.source_key(ws) and not hub.current())
    ):
        raise ValueError("请解析当前图纸并核对单位和图纸指纹")
    ink, segments = drawing_paths(ws, layout, cad["unit_mm"])
    g.update(ink, geometry_check=check_overlay(layout, segments))
    return g


def drawing_paths(ws, layout, factor, *, exchange=True):
    """Expand original geometry once, retaining XY in mm and reversing Y only for the canvas."""
    path = next(
        (
            p
            for e, p in model.sources(ws)
            if p.suffix.lower() in (".dxf", ".dwg") and source_hash(p) == layout["drawing"]
        ),
        None,
    )
    if not path:
        raise ValueError("缺少对应的 CAD 原件")
    data = read_cad(path, underlay=True, unit_mm=factor)
    if source_hash(path) != layout["drawing"]:
        raise ValueError("读取期间图纸发生变化")
    layers = sorted(layout.get("elevations", []), key=lambda group: group["height_mm"])
    indices = {}
    for index, layer in enumerate(layers, start=2):
        if not math.isfinite(layer["height_mm"]):
            raise ValueError("标高必须为有限数")
        for key in layer["ids"]:
            if key in indices:
                raise ValueError(f"图元 {key} 重复绑定标高")
            indices[key] = index
    paths = [[], []] + [[] for _ in layers]
    used = set()
    segments = []
    bounds = layout.get("bounds_mm")
    nodes = layout.get("nodes_mm", {}).values()
    if bounds:
        left, bottom, right, top = bounds
        if not (
            all(map(math.isfinite, bounds))
            and (left < right if exchange else left <= right)
            and (bottom < top if exchange else bottom <= top)
            and all(left <= x <= right and bottom <= y <= top for x, y in nodes)
        ):
            raise ValueError("底图范围无效或节点在范围外")
    else:
        left = bottom = math.inf
        right = top = -math.inf
    expanded = 0
    for e in data["entities"]:
        pts = e["points"]
        if len(pts) < 2 or e["type"] not in (
            "LINE",
            "LWPOLYLINE",
            "POLYLINE",
            "ARC",
            "CIRCLE",
            "SPLINE",
            "ELLIPSE",
        ):
            continue
        xs, ys = zip(*pts)
        x0, x1, y0, y1 = (v * factor for v in (min(xs), max(xs), min(ys), max(ys)))
        if bounds:
            if x1 < left or x0 > right or y1 < bottom or y0 > top:
                continue
        else:
            left, bottom = min(left, x0), min(bottom, y0)
            right, top = max(right, x1), max(top, y1)
        if e.get("closed"):
            pts = [*pts, pts[0]]
        nested = "/" in e["id"] or e["id"].startswith("virtual-")
        expanded += nested
        key = e["id"]
        while key not in indices and "/" in key:
            key = key.rsplit("/", 1)[0]
        if key in indices:
            used.add(key)
        points = [(x * factor, y * factor) for x, y in pts]
        if exchange:
            segments.extend(itertools.pairwise(points))
        paths[indices.get(key, int(nested))].append(
            "M" + " ".join(f"{x:.1f},{-y:.1f}" for x, y in points)
        )
    if not any(paths) and exchange:
        raise ValueError("范围内无可绘制的 CAD 线条")
    if missing := indices.keys() - used:
        raise ValueError(f"标高绑定的图元缺失或无可绘制几何 {sorted(missing)[:5]}")
    return {
        "elevations": layers,
        "bounds": [left, bottom, right, top],
        "ink": ["".join(p) for p in paths],
        "entities": sum(map(len, paths)),
        "expanded": expanded,
        "skipped": data.get("skipped", {}),
    }, segments


def replay(record, title):
    def rows(kind, keys):
        return [[r[k] for k in keys] for r in record["trace"][kind]]

    return dict(
        title=title,
        **{k: record[k] for k in ("scenario", "audit", "kpi", "run_id")},
        events=rows("events", ("start", "end", "action", "job", "from_pct", "to_pct")),
        jobs=rows("jobs", ("line", "slot", "ready", "start", *LEGS)),
    )


def render(geo, cases, initial):
    static = Path(__file__).parent / "static"
    template = (static / "exchange.html").read_text(encoding="utf8")
    for name in ("solver", "map", "editor"):
        template = template.replace(
            f"/*{name}*/", (static / f"exchange_{name}.js").read_text(encoding="utf8")
        )
    payload = {
        "geo": geo,
        "cases": cases,
        "initial": initial,
        "schema": load_schema("exchange"),
    }
    data = json.dumps(
        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    return template.replace("__PAYLOAD__", data)
