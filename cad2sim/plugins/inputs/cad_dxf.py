"""Local CAD evidence and explicit entity-to-component mapping, normalized to mm."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter
from hashlib import sha256
from pathlib import Path

from cad2sim.runtime.contracts import InputPlugin, PluginManifest


def source_hash(path):
    data = path.read_bytes()
    if path.suffix.lower() in (".md", ".txt", ".json", ".dxf") and not data.startswith(b"AutoCAD Binary DXF"):
        data = data.replace(b"\r\n", b"\n")
    return sha256(data).hexdigest()


def _compact(path):
    """ENTITIES-only exchange files used by the two original examples."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if len(lines) % 2:
        raise ValueError("DXF 组码不完整")
    entities = []
    current = None
    for code, value in zip(lines[::2], lines[1::2]):
        code, value = int(code), value.strip()
        if code == 0:
            current = None
            if value not in ("SECTION", "ENDSEC", "EOF"):
                current = dict(type=value, layer="0", id=str(len(entities) + 1), points=[])
                entities.append(current)
        elif current is not None:
            if code in (1, 2, 5, 8):
                current[{1: "text", 2: "name", 5: "id", 8: "layer"}[code]] = value
            elif code in (10, 11):
                current["points"].append([float(value)])
            elif code in (20, 21):
                current["points"][-1].append(float(value))
            elif code == 70:
                current["closed"] = bool(int(value) & 1)
    return {"entities": entities}


def _dxf(path, underlay=False):
    import ezdxf
    from ezdxf import bbox

    with path.open("rb") as f:
        if re.match(rb"(?:\xef\xbb\xbf)?\s*0\s+SECTION\s+2\s+ENTITIES", f.read(120)):
            data = _compact(path)
            if underlay and any(e["type"] == "INSERT" for e in data["entities"]):
                raise ValueError("轻量 DXF 缺少块定义，无法展开")
            return data
    doc = ezdxf.readfile(path)
    entities = []
    model = doc.modelspace()
    if underlay:
        from ezdxf.disassemble import recursive_decompose

        model = recursive_decompose(model)
    for i, e in enumerate(model):
        k, d = e.dxftype(), e.dxf
        row = dict(id=d.handle or f"virtual-{i}", type=k, layer=d.layer, color=d.color)
        if underlay and e.source_block_reference is not None:
            parent = e.source_block_reference
            while parent.source_block_reference is not None:
                parent = parent.source_block_reference
            row["id"] = f"{parent.dxf.handle}/virtual-{i}"
        pts = []
        if k == "LINE":
            pts = [d.start, d.end]
        elif k in ("LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "SPLINE", "ELLIPSE"):
            pts = list(ezdxf.path.make_path(e).flattening(0.1))
        elif k == "INSERT":
            row.update(name=d.name, insert=list(d.insert)[:2], attributes=[a.dxf.text for a in e.attribs])
            box = bbox.extents([e], fast=True)
            if box.has_data:
                a, b = box.extmin, box.extmax
                pts = [a, (a.x, b.y), b, (b.x, a.y), a]
            else:
                pts = [d.insert]
        elif k in ("TEXT", "MTEXT"):
            row["text"] = e.plain_text()
            pts = [d.insert]
        elif k == "POINT":
            pts = [d.location]
        row["points"] = [[p[0], p[1]] for p in pts]
        entities.append(row)
    return {"unit": doc.units, "entities": entities}


def read_cad(path, *, underlay=False):
    if path.suffix.lower() == ".dxf":
        return _dxf(path, underlay)
    root = Path(os.getenv("CAD2SIM_NODE_ROOT", Path(__file__).resolve().parents[3]))
    if not (root / "node_modules/@mlightcad/libredwg-web").is_dir():
        raise ValueError("DWG 需要 Node.js 20+，请在 CAD2Sim 目录运行 npm.cmd ci")
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "evidence.json"
        proc = subprocess.run(
            ["node", Path(__file__).with_name("dwg.mjs"), path.resolve(), root, target, "underlay" if underlay else "entities"],
            capture_output=True,
            timeout=120,
            check=False,
        )
        diagnostic = (proc.stdout + proc.stderr).decode(errors="replace").strip()[-500:]
        if proc.returncode or not target.exists():
            raise ValueError("DWG 读取失败 " + diagnostic)
        data = json.loads(target.read_bytes())
        from ezdxf.math import BSpline

        for entity in data["entities"]:
            spline = entity.pop("spline", None)
            if spline and len(spline["control"]) > spline["degree"]:
                curve = BSpline(
                    spline["control"],
                    order=spline["degree"] + 1,
                    knots=spline["knots"] or None,
                    weights=spline["weights"] or None,
                )
                entity["points"] = [[p.x, p.y] for p in curve.flattening(0.1)]
        if diagnostic:
            data["diagnostic"] = diagnostic
        return data


def extent(pts):
    xs, ys = zip(*pts)
    return dict(x_min=min(xs), y_min=min(ys), x_max=max(xs), y_max=max(ys))


def roads(segments):
    """Split at endpoints on a segment (T junctions). Crossings alone are not junctions."""
    index = {}
    for a, b, _ in segments:
        for p in (a, b):
            index.setdefault(tuple(p), f"n{len(index)}")
    edges = []
    for a, b, bi in segments:
        length = math.dist(a, b)
        if not length:
            raise ValueError("存在零长路段")
        pts = sorted(
            (math.dist(a, p), nid)
            for p, nid in index.items()
            if abs(math.dist(a, p) + math.dist(p, b) - length) < 1e-6
        )
        edges.extend({"from": u, "to": v, "bidirectional": bi} for (_, u), (_, v) in zip(pts, pts[1:]))
    return {"nodes": [dict(id=n, x=x, y=y) for (x, y), n in index.items()], "edges": edges}


ROLES = (
    "ignore",
    "main",
    "branch",
    "lane",
    "two_way",
    "palletizer",
    "depalletizer",
    "asrs_supply",
    "asrs_finished",
    "column",
    "shelf",
    "rack",
    "marker",
    "buffer",
    "asrs",
    "vision",
)
ALIASES = {
    "拆垛机": "depalletizer",
    "码垛机": "palletizer",
    "输送线": "main",
    "主输送线": "main",
    "输送支线": "branch",
    "支线": "branch",
    "AGV单向": "lane",
    "AGV双向": "two_way",
    "出库口": "asrs_supply",
    "入库口": "asrs_finished",
    "供料口": "asrs_supply",
    "成品口": "asrs_finished",
    "货架": "shelf",
    "缓存区": "buffer",
    "立库": "asrs",
    "视觉": "vision",
    "STATION_PICKB": "buffer_station",
    "STATION_DEPAL": "depalletizer",
    "STATION_PAL": "palletizer",
    "CONVEYOR": "main",
    "CONVEYOR_MAIN": "main",
    "CONVEYOR_BRANCH": "branch",
    "AGV_LANE": "lane",
    "AGV_LANE_BI": "two_way",
    "COLUMN": "column",
}


def role_for(e, mapping):
    for key in ("id:" + e["id"], "block:" + e.get("name", ""), "layer:" + e["layer"]):
        if key in mapping:
            return mapping[key]
    for label in (e.get("name", ""), e["layer"], e.get("text", "")):
        v = label.strip().upper()
        if v in ALIASES:
            return ALIASES[v]
        if v.startswith(("STATION_", "ZONE_")):
            return v.split("_", 1)[1].lower()
    return ""


def compile_cad(path, data, design):
    code = data.get("unit")
    declared = {1: 25.4, 2: 304.8, 4: 1, 5: 10, 6: 1000, 7: 1e6}.get(code)
    unit = design.get("unit_mm") or declared
    if declared and unit != declared:
        raise ValueError(f"图纸声明单位为 {declared} 毫米，和指定的 {unit} 毫米冲突，请核对原图单位")
    factor = unit or 1  # Unscaled preview only. Approval requires a known unit.
    mapping = design.get("mapping", {})
    groups, blocks, unknown = Counter(), Counter(), Counter()
    entities, stations, conveyors, columns, zones, lanes, portals = [], [], [], [], [], [], []
    pts, selected, matches = [], [], set()
    racks, markers = [], []
    marks = design.get("marks", [])
    if marks and not unit:
        raise ValueError("请先确认图纸单位，再以毫米标注")
    manual = [
        dict(
            id=f"U{i + 1}",
            layer="人工标注",
            type="POINT" if len(m["points"]) == 1 else "LINE",
            points=m["points"],
            manual=m["role"],
        )
        for i, m in enumerate(marks)
    ]
    for raw in data["entities"] + manual:
        k = raw["type"]
        groups[raw["layer"]] += 1
        if raw.get("name"):
            blocks[raw["name"]] += 1
        if not raw["points"]:
            unknown[k] += 1
            continue
        scale = 1 if "manual" in raw else factor
        points = [[round(x * scale, 3), round(y * scale, 3)] for x, y in raw["points"]]
        if raw.get("closed") and points[-1] != points[0]:
            points.append(points[0])
        e = {
            key: raw[key]
            for key in ("id", "layer", "type", "name", "color", "text", "attributes")
            if raw.get(key) is not None
        }
        if k == "MTEXT":
            from ezdxf.tools.text import plain_mtext

            e["text"] = plain_mtext(e.get("text", ""))
        e["points"] = points
        entities.append(e)
        pts.extend(points)
        for key in ("id:" + e["id"], "layer:" + e["layer"], "block:" + e.get("name", "")):
            matches.add(key)
        if raw.get("manual"):
            e["manual"] = raw["manual"]
    from cad2sim.plugins.inputs.recognition import recognize, match_template

    template = design.get("template", {})
    matched = match_template(template, entities)
    mapping = {**matched, **mapping}
    reverse = set(design.get("reverse", []))
    if reverse - matches:
        raise ValueError("反向规则未匹配图元 " + ", ".join(sorted(reverse - matches)))
    for e in entities:
        e["role"] = e.get("manual") or role_for(e, mapping)
    candidates = recognize(entities, mapping)
    for e in entities:
        role, k, points = e["role"], e["type"], e["points"]
        if role in ("ignore", ""):
            continue
        box = extent(points)
        x, y = (box["x_min"] + box["x_max"]) / 2, (box["y_min"] + box["y_max"]) / 2
        tag = e["id"]
        if role in ("lane", "two_way", "main", "branch"):
            if k not in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "SPLINE"):
                continue
            if {"id:" + tag, "layer:" + e["layer"]} & reverse:
                points = list(reversed(points))
                e["reversed"] = True
            for i, (a, b) in enumerate(zip(points, points[1:])):
                if role in ("lane", "two_way"):
                    lanes.append((a, b, role == "two_way"))
                else:
                    conveyors.append(
                        dict(
                            id=f"C{tag}-{i}",
                            kind=role,
                            start=a,
                            end=b,
                            width=650,
                            length_m=round(math.dist(a, b) / 1000, 3),
                            entity=tag,
                        )
                    )
        elif role in ("depalletizer", "palletizer", "asrs_supply", "asrs_finished", "dock", "buffer_station"):
            if k not in ("TEXT", "MTEXT", "INSERT", "CIRCLE", "POINT") and "id:" + tag not in mapping:
                continue
            parts = e.get("text", "").split("|")
            if role in ("dock", "buffer_station") and len(parts) > 2:
                role = parts[2]
            label = parts[0] or f"{role}-{tag}"
            stations.append(
                dict(id=label, name=parts[1] if len(parts) > 1 else label, kind=role, x=x, y=y, entity=tag)
            )
        elif role in ("rack", "marker") and k in ("CIRCLE", "INSERT", "POINT"):
            (racks if role == "rack" else markers).append([x, y])
        elif role == "column" and k in ("CIRCLE", "INSERT", "POINT"):
            columns.append([x, y])
        elif role == "vision":
            portals.append(dict(id=f"V{tag}", x=x, y=y))
        elif role in ("shelf", "buffer", "asrs", "dispatch_buffer", "wip_buffer") and len(points) >= 3:
            zones.append(dict(id=f"Z{tag}", name=e.get("name", e["layer"]), kind=role, **box))
        else:
            continue
        selected.extend(points)
    robots = [s for s in stations if s["kind"] == "palletizer"]
    if robots:
        for rack in sorted(racks):
            nearest = min(robots, key=lambda s: math.dist([s["x"], s["y"]], rack))
            nearest.setdefault("racks", []).append(rack)
    labels = [e["text"].split("|")[0] for e in entities if e.get("text", "").endswith(("|main", "|branch"))]
    if len(labels) == len(conveyors):
        for c, label in zip(conveyors, labels):
            c["id"] = label
    if len(entities) == len(marks) and marks:
        raise ValueError("原图无可用几何，不能仅凭标注运行")
    if set(mapping) - matches:
        raise ValueError("映射未匹配图元 " + ", ".join(sorted(set(mapping) - matches)))
    evidence = dict(
        sha256=source_hash(path),
        count=len(data["entities"]),
        manual=len(marks),
        unit_mm=unit,
        layers=dict(groups),
        candidates=candidates,
        template_matches=matched,
        template_skipped=sorted(set(template.get("mapping", {})) - matched.keys()),
        rack_positions=racks,
        blocks=dict(blocks),
        unsupported=dict(unknown),
        diagnostic=data.get("diagnostic", ""),
        entities=entities,
        texts=[e["text"] for e in entities if e.get("text")],
    )
    layout = dict(
        version="1.0",
        drawing=path.name,
        unit_m=0.001,
        columns=columns,
        zones=zones,
        bounds=extent(selected or pts or [[0, 0]]),
        stations=stations,
        conveyors=conveyors,
        vision_portals=portals,
        road_network=roads(lanes),
        turn_markers=markers,
    )
    return {"layout": layout, "cad": evidence}


class CadDxfPlugin(InputPlugin):
    manifest = PluginManifest(
        id="cad-dxf",
        name="DWG / DXF",
        kind="input",
        version="2.0.0",
        entrypoint="cad2sim.plugins.inputs.cad_dxf:CadDxfPlugin",
        extensions=[".dxf", ".dwg"],
        builtin=True,
    )

    def ingest(self, source_path, context=None):
        context = context or {}
        design = context.get("design", {})
        if "unit_m" in context:
            design = dict(design, unit_mm=context["unit_m"] * 1000)
        return compile_cad(source_path, read_cad(source_path), design)
