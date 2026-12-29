"""Local CAD evidence and explicit entity-to-component mapping, normalized to mm."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict, deque
from hashlib import sha256
from pathlib import Path

from cad2sim.runtime.contracts import InputPlugin, PluginManifest


_UNICODE_ESC_RE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_SPECIAL_PCT_RE = re.compile(r"%%([CcDdPpUuOo%])")
_MTEXT_STACK_RE = re.compile(r"\\S([^;^#/~]*)[/^#~]([^;]*);")
_MTEXT_PARAM_RE = re.compile(r"\\[fFHWCcAQpT][^;]*;")
_MTEXT_TOGGLE_RE = re.compile(r"\\[LlOoKk]")


def normalize_cad_text(raw: str | None) -> str:
    """Normalize TEXT/MTEXT/ATTRIB strings from both DXF and DWG into clean plain text."""
    if not raw:
        return ""
    text = str(raw)
    # 1. Decode \U+XXXX escapes first
    text = _UNICODE_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    # 2. Decode AutoCAD %% special symbol codes
    pct_map = {"c": "Ø", "d": "°", "p": "±", "u": "", "o": "", "%": "%"}
    text = _SPECIAL_PCT_RE.sub(lambda m: pct_map.get(m.group(1).lower(), ""), text)
    # 3. Protect escaped braces/backslashes before stripping MTEXT control codes
    text = text.replace("\\\\", "\x00BS\x00").replace("\\{", "\x00LB\x00").replace("\\}", "\x00RB\x00")
    # 4. Paragraph breaks and non-breaking spaces
    text = text.replace("\\P", "\n").replace("\\~", " ")
    # 5. Stacked fractions \S1^2; -> 1/2
    text = _MTEXT_STACK_RE.sub(lambda m: f"{m.group(1)}/{m.group(2)}", text)
    # 6. Strip parameterized MTEXT codes (\fSimSun; \H2.5x; \C1; etc.) and toggles (\L \O)
    text = _MTEXT_PARAM_RE.sub("", text)
    text = _MTEXT_TOGGLE_RE.sub("", text)
    # 7. Strip grouping braces and restore escaped literals
    text = text.replace("{", "").replace("}", "")
    text = text.replace("\x00LB\x00", "{").replace("\x00RB\x00", "}").replace("\x00BS\x00", "\\")
    # 8. Normalize horizontal whitespace per line while preserving line breaks
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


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


def _extract_dxf_nested_texts(insert_entity, depth=0):
    """Recursively extract TEXT/MTEXT inside nested DXF INSERT entities in WCS."""
    nested = []
    if depth > 10:
        return nested
    try:
        children = list(insert_entity.virtual_entities())
    except Exception:
        return nested
    for child in children:
        ck = child.dxftype()
        if ck in ("TEXT", "MTEXT"):
            txt = normalize_cad_text(child.plain_text() if hasattr(child, "plain_text") else getattr(child.dxf, "text", ""))
            if txt:
                ins = getattr(child.dxf, "insert", (0.0, 0.0))
                nested.append(
                    {
                        "text": txt,
                        "point": [float(ins[0]), float(ins[1])],
                        "type": ck,
                        "layer": getattr(child.dxf, "layer", "0"),
                    }
                )
        elif ck == "INSERT":
            for a in getattr(child, "attribs", []):
                txt = normalize_cad_text(getattr(a.dxf, "text", ""))
                if txt:
                    ins = getattr(a.dxf, "insert", (0.0, 0.0))
                    nested.append(
                        {
                            "text": txt,
                            "point": [float(ins[0]), float(ins[1])],
                            "type": "ATTRIB",
                            "layer": getattr(a.dxf, "layer", "0"),
                        }
                    )
            nested.extend(_extract_dxf_nested_texts(child, depth + 1))
    return nested


def _dxf_block_local_size(doc, insert_entity, bbox_mod):
    """Compute rotation-invariant local (unrotated) width/height of an INSERT block."""
    block = doc.blocks.get(insert_entity.dxf.name)
    if block is None:
        return None
    try:
        box = bbox_mod.extents(block, fast=True)
    except Exception:
        return None
    if not box.has_data:
        return None
    sx = abs(float(getattr(insert_entity.dxf, "xscale", 1.0) or 1.0))
    sy = abs(float(getattr(insert_entity.dxf, "yscale", 1.0) or 1.0))
    w = abs(box.extmax.x - box.extmin.x) * sx
    h = abs(box.extmax.y - box.extmin.y) * sy
    return [round(w, 3), round(h, 3)]


def _flatten_tolerance(code, override):
    return 0.1 / (override or {1: 25.4, 2: 304.8, 4: 1, 5: 10, 6: 1000, 7: 1e6}.get(code, 1))


def _dxf(path, underlay=False, unit_mm=None):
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
            pts = list(ezdxf.path.make_path(e).flattening(_flatten_tolerance(doc.units, unit_mm)))
        elif k == "INSERT":
            attrib_texts = [normalize_cad_text(a.dxf.text) for a in e.attribs]
            attrib_texts = [t for t in attrib_texts if t]
            nested_texts = _extract_dxf_nested_texts(e)
            merged_attrs = list(dict.fromkeys(attrib_texts + [n["text"] for n in nested_texts]))
            row.update(
                name=d.name,
                insert=list(d.insert)[:2],
                attributes=merged_attrs,
                rotation=math.radians(float(getattr(d, "rotation", 0.0) or 0.0)),
            )
            if nested_texts:
                row["nested_texts"] = nested_texts
            local_size = _dxf_block_local_size(doc, e, bbox)
            if local_size is not None:
                row["local_size"] = local_size
            box = bbox.extents([e], fast=True)
            if box.has_data:
                a, b = box.extmin, box.extmax
                pts = [a, (a.x, b.y), b, (b.x, a.y), a]
            else:
                pts = [d.insert]
        elif k in ("TEXT", "MTEXT"):
            raw_txt = e.plain_text() if hasattr(e, "plain_text") else getattr(d, "text", "")
            row["text"] = normalize_cad_text(raw_txt)
            pts = [d.insert]
        elif k == "LEADER":
            verts = list(getattr(e, "vertices", []))
            pts = [(v[0], v[1]) for v in verts]
            if pts:
                row["arrow"] = [float(pts[0][0]), float(pts[0][1])]
                row["text_point"] = [float(pts[-1][0]), float(pts[-1][1])]
        elif k == "MLEADER":
            verts = []
            ctx = getattr(e, "context", None)
            if ctx is not None:
                leaders = getattr(ctx, "leaders", None) or []
                if leaders:
                    lines = getattr(leaders[0], "lines", None) or []
                    if lines:
                        verts = [(v[0], v[1]) for v in getattr(lines[0], "vertices", [])]
                    last_pt = getattr(leaders[0], "last_leader_point", None)
                    if last_pt is not None and verts:
                        verts.append((last_pt[0], last_pt[1]))
                mtext = getattr(ctx, "mtext", None)
                if mtext is not None:
                    content = getattr(mtext, "default_content", "") or ""
                    row["text"] = normalize_cad_text(content)
                    ins = getattr(mtext, "insert", None)
                    if ins is not None:
                        row["text_point"] = [float(ins[0]), float(ins[1])]
            if not row.get("text") and hasattr(e, "get_mtext_content"):
                row["text"] = normalize_cad_text(e.get_mtext_content() or "")
            pts = verts or ([row["text_point"]] if row.get("text_point") else [])
            if verts:
                row["arrow"] = [float(verts[0][0]), float(verts[0][1])]
                row.setdefault("text_point", [float(verts[-1][0]), float(verts[-1][1])])
        elif k == "POINT":
            pts = [d.location]
        row["points"] = [[p[0], p[1]] for p in pts]
        entities.append(row)
    return {"unit": doc.units, "entities": entities}


def read_cad(path, *, underlay=False, unit_mm=None):
    if path.suffix.lower() == ".dxf":
        return _dxf(path, underlay, unit_mm)
    root = Path(os.getenv("CAD2SIM_NODE_ROOT", Path(__file__).resolve().parents[3]))
    if not (root / "node_modules/@mlightcad/libredwg-web").is_dir():
        raise ValueError("DWG 需要 Node.js 20+，请在 CAD2Sim 目录运行 npm.cmd ci")
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "evidence.json"
        proc = subprocess.run(
            ["node", Path(__file__).with_name("dwg.mjs"), path.resolve(), root, target, "underlay" if underlay else "entities", str(unit_mm or 0)],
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
                entity["points"] = [[p.x, p.y] for p in curve.flattening(_flatten_tolerance(data.get("unit"), unit_mm))]
        if diagnostic:
            data["diagnostic"] = diagnostic
        return data


def extent(pts):
    xs, ys = zip(*pts)
    return dict(x_min=min(xs), y_min=min(ys), x_max=max(xs), y_max=max(ys))


def _point_to_segment_projection(p, a, b):
    """Return (perp_distance, t_param) of point p onto segment a-b."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-18:
        return math.dist(p, a), 0.0
    t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / seg_len_sq
    t_clamped = max(0.0, min(1.0, t))
    proj_x = ax + t_clamped * dx
    proj_y = ay + t_clamped * dy
    return math.hypot(p[0] - proj_x, p[1] - proj_y), t


def _proper_segment_intersection(a, b, c, d, eps=1e-6):
    """Return [x, y] if open segments (a,b) and (c,d) strictly cross, else None."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    r_x, r_y = bx - ax, by - ay
    s_x, s_y = dx - cx, dy - cy
    denom = r_x * s_y - r_y * s_x
    if abs(denom) <= 1e-9:
        return None
    qpx, qpy = cx - ax, cy - ay
    t = (qpx * s_y - qpy * s_x) / denom
    u = (qpx * r_y - qpy * r_x) / denom
    if eps < t < 1.0 - eps and eps < u < 1.0 - eps:
        return [round(ax + t * r_x, 3), round(ay + t * r_y, 3)]
    return None


def build_road_network(segments, snap_mm=5.0):
    """Build road graph with spatial-grid endpoint snapping, T-junction splitting, and topology diagnostics."""
    snap_mm = float(snap_mm or 0.0)
    raw_points = []
    for a, b, _ in segments:
        if not math.dist(a, b):
            raise ValueError("存在零长路段")
        raw_points.append((float(a[0]), float(a[1])))
        raw_points.append((float(b[0]), float(b[1])))

    # Deduplicate exact raw coordinates while preserving encounter order
    unique_pts = list(dict.fromkeys(raw_points))
    parent = {i: i for i in range(len(unique_pts))}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            if ri < rj:
                parent[rj] = ri
            else:
                parent[ri] = rj

    if snap_mm > 0.0 and unique_pts:
        cell = snap_mm
        grid = defaultdict(list)
        for idx, (x, y) in enumerate(unique_pts):
            gx, gy = math.floor(x / cell), math.floor(y / cell)
            for nx in (gx - 1, gx, gx + 1):
                for ny in (gy - 1, gy, gy + 1):
                    for other in grid.get((nx, ny), ()):
                        if math.dist(unique_pts[idx], unique_pts[other]) <= snap_mm:
                            union(idx, other)
            grid[(gx, gy)].append(idx)

    clusters = defaultdict(list)
    for idx in range(len(unique_pts)):
        clusters[find(idx)].append(idx)

    pt_to_node = {}
    node_coords = {}
    snaps = []
    for root_idx in sorted(clusters):
        members = clusters[root_idx]
        nid = f"n{len(node_coords)}"
        if len(members) == 1:
            rep = unique_pts[members[0]]
        else:
            cx = round(sum(unique_pts[m][0] for m in members) / len(members), 3)
            cy = round(sum(unique_pts[m][1] for m in members) / len(members), 3)
            rep = (cx, cy)
            for m in members:
                orig = unique_pts[m]
                dist = math.dist(orig, rep)
                if dist > snap_mm + 1e-6:
                    raise ValueError("链式吸附造成节点超出指定容差，请核对路网端点")
                if dist > 1e-9:
                    snaps.append(
                        {
                            "from": [orig[0], orig[1]],
                            "to": [rep[0], rep[1]],
                            "distance_mm": round(dist, 4),
                        }
                    )
        node_coords[nid] = rep
        for m in members:
            pt_to_node[unique_pts[m]] = nid

    tol = max(1e-6, snap_mm)
    edges = []
    seen_edges = set()
    for a, b, bi in segments:
        na = pt_to_node[(float(a[0]), float(a[1]))]
        nb = pt_to_node[(float(b[0]), float(b[1]))]
        pa, pb = node_coords[na], node_coords[nb]
        length = math.dist(pa, pb)
        if length <= 1e-9:
            continue
        on_seg = []
        for nid, p in node_coords.items():
            if nid == na:
                on_seg.append((0.0, nid))
                continue
            if nid == nb:
                on_seg.append((length, nid))
                continue
            perp, t = _point_to_segment_projection(p, pa, pb)
            if perp <= tol and 0.0 <= t <= 1.0:
                on_seg.append((t * length, nid))
        on_seg.sort(key=lambda item: item[0])
        ordered_nids = []
        for _, nid in on_seg:
            if not ordered_nids or ordered_nids[-1] != nid:
                ordered_nids.append(nid)
        for u, v in zip(ordered_nids, ordered_nids[1:]):
            if u == v:
                continue
            key = (u, v, bool(bi))
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"from": u, "to": v, "bidirectional": bi})

    nodes = [dict(id=nid, x=coord[0], y=coord[1]) for nid, coord in node_coords.items()]
    road_network = {"nodes": nodes, "edges": edges}

    # Topology diagnostics
    adj = defaultdict(set)
    for edge in edges:
        adj[edge["from"]].add(edge["to"])
        adj[edge["to"]].add(edge["from"])

    # 1. Dangling gaps in (snap_mm, 50.0] mm between degree <= 1 endpoints (or non-adjacent endpoints)
    dangling_nodes = [nid for nid in node_coords if len(adj[nid]) <= 1]
    dangling_gaps = []
    for i, u in enumerate(dangling_nodes):
        pu = node_coords[u]
        for v in dangling_nodes[i + 1 :]:
            if v in adj[u]:
                continue
            d = math.dist(pu, node_coords[v])
            if snap_mm < d <= 50.0:
                dangling_gaps.append(
                    {
                        "node_a": u,
                        "node_b": v,
                        "point_a": [pu[0], pu[1]],
                        "point_b": [node_coords[v][0], node_coords[v][1]],
                        "gap_mm": round(d, 3),
                    }
                )

    # 2. Isolated connected components
    visited = set()
    components = []
    for nid in node_coords:
        if nid in visited:
            continue
        comp_nodes = []
        q = deque([nid])
        visited.add(nid)
        while q:
            cur = q.popleft()
            comp_nodes.append(cur)
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        comp_set = set(comp_nodes)
        comp_edges = sum(1 for e in edges if e["from"] in comp_set and e["to"] in comp_set)
        components.append({"nodes": comp_nodes, "node_count": len(comp_nodes), "edge_count": comp_edges})
    components.sort(key=lambda c: (-c["node_count"], -c["edge_count"]))
    isolated_components = components[1:] if len(components) > 1 else []

    # 3. Unsplit planar crossings
    unsplit_crossings = []
    for i, e1 in enumerate(edges):
        u1, v1 = e1["from"], e1["to"]
        p1, p2 = node_coords[u1], node_coords[v1]
        for e2 in edges[i + 1 :]:
            u2, v2 = e2["from"], e2["to"]
            if u1 in (u2, v2) or v1 in (u2, v2):
                continue
            cross = _proper_segment_intersection(p1, p2, node_coords[u2], node_coords[v2])
            if cross is not None:
                unsplit_crossings.append(
                    {
                        "edge_a": [u1, v1],
                        "edge_b": [u2, v2],
                        "point": cross,
                    }
                )

    diagnostics = {
        "snap_mm": snap_mm,
        "snaps": snaps,
        "dangling_gaps": dangling_gaps,
        "isolated_components": isolated_components,
        "unsplit_crossings": unsplit_crossings,
    }
    return {"road_network": road_network, "topology_diagnostics": diagnostics}


def roads(segments, snap_mm=5.0):
    """Split at endpoints on a segment (T junctions) with configurable snap tolerance."""
    return build_road_network(segments, snap_mm=snap_mm)["road_network"]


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
    labels = [e.get("name", ""), e["layer"]]
    if e["type"] not in ("TEXT", "MTEXT", "ATTRIB"):
        labels.append(e.get("text", ""))
    for label in labels:
        v = label.strip().upper()
        if v in ALIASES:
            return ALIASES[v]
        if v.startswith(("STATION_", "ZONE_")):
            return v.split("_", 1)[1].lower()
    return ""


def _check_unit_sanity(bounds, unit_mm, declared_mm):
    """Return a unit_sanity_warning dict if converted span is outside [2 m, 2000 m], else None."""
    span_mm = max(bounds["x_max"] - bounds["x_min"], bounds["y_max"] - bounds["y_min"])
    span_m = span_mm / 1000.0
    if span_m <= 0:
        return None
    if span_m < 2.0:
        suggested = 1000.0 if (unit_mm or 1) <= 10 else None
        return {
            "span_m": round(span_m, 4),
            "unit_mm": unit_mm,
            "declared_unit_mm": declared_mm,
            "suggested_unit_mm": suggested,
            "message": f"图纸有效跨度仅 {span_m:.3f} m（< 2 m），疑似单位设置偏小，请核对原图是否按米绘制",
        }
    if span_m > 2000.0:
        suggested = 1.0 if (unit_mm or 1) >= 10 else None
        return {
            "span_m": round(span_m, 3),
            "unit_mm": unit_mm,
            "declared_unit_mm": declared_mm,
            "suggested_unit_mm": suggested,
            "message": f"图纸有效跨度达 {span_m:.1f} m（> 2000 m），疑似 INSUNITS 误标（如标英寸实画毫米），可通过 unit_override_reason 受控覆盖单位",
        }
    return None


def compile_cad(path, data, design):
    code = data.get("unit")
    declared = {1: 25.4, 2: 304.8, 4: 1, 5: 10, 6: 1000, 7: 1e6}.get(code)
    unit = design.get("unit_mm") or declared
    override_reason = str(design.get("unit_override_reason") or "").strip()
    unit_override = None
    if declared and unit != declared:
        if override_reason:
            unit_override = {
                "declared_mm": declared,
                "applied_mm": unit,
                "reason": override_reason,
            }
        else:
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
            for key in ("id", "layer", "type", "name", "color", "text", "attributes", "rotation")
            if raw.get(key) is not None
        }
        if e.get("text") is not None:
            e["text"] = normalize_cad_text(e["text"])
        if e.get("attributes") is not None:
            e["attributes"] = [t for t in (normalize_cad_text(a) for a in e["attributes"]) if t]
        if raw.get("nested_texts"):
            e["nested_texts"] = [
                {
                    **nt,
                    "text": normalize_cad_text(nt.get("text", "")),
                    "point": [round(nt["point"][0] * scale, 3), round(nt["point"][1] * scale, 3)],
                }
                for nt in raw["nested_texts"]
                if normalize_cad_text(nt.get("text", ""))
            ]
        if raw.get("local_size"):
            e["local_size"] = [round(raw["local_size"][0] * scale, 3), round(raw["local_size"][1] * scale, 3)]
        if raw.get("arrow"):
            e["arrow"] = [round(raw["arrow"][0] * scale, 3), round(raw["arrow"][1] * scale, 3)]
        if raw.get("text_point"):
            e["text_point"] = [round(raw["text_point"][0] * scale, 3), round(raw["text_point"][1] * scale, 3)]
        e["points"] = points
        entities.append(e)
        pts.extend(points)
        for key in ("id:" + e["id"], "layer:" + e["layer"], "block:" + e.get("name", "")):
            matches.add(key)
        if raw.get("manual"):
            e["manual"] = raw["manual"]
    from cad2sim.plugins.inputs.recognition import match_template_detailed, recognize

    template = design.get("template", {})
    matched, match_deviations = match_template_detailed(template, entities)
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
                if a == b:
                    continue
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
    names = {}
    for e in entities:
        if not e.get("text", "").endswith(("|main", "|branch")) or not e.get("points"):
            continue
        label, kind = e["text"].split("|")[0], e["text"].split("|")[-1]
        hits = [c for c in conveyors if c["kind"] == kind and
                _point_to_segment_projection(e["points"][0], c["start"], c["end"])[0] <= 0.1]
        if len(hits) == 1 and label:
            names.setdefault(hits[0]["id"], []).append(label)
    renamed = [names[c["id"]][0] if len(names.get(c["id"], [])) == 1 else c["id"] for c in conveyors]
    if len(set(renamed)) == len(renamed):
        for c, name in zip(conveyors, renamed):
            c["id"] = name
    if len(entities) == len(marks) and marks:
        raise ValueError("原图无可用几何，不能仅凭标注运行")
    if set(mapping) - matches:
        raise ValueError("映射未匹配图元 " + ", ".join(sorted(set(mapping) - matches)))

    snap_mm = float(design.get("road_snap_mm", 5.0))
    road_built = build_road_network(lanes, snap_mm=snap_mm)
    bounds = extent(selected or pts or [[0, 0]])
    unit_sanity_warning = _check_unit_sanity(bounds, unit, declared)

    evidence = dict(
        sha256=source_hash(path),
        count=len(data["entities"]),
        manual=len(marks),
        unit_mm=unit,
        layers=dict(groups),
        candidates=candidates,
        template_matches=matched,
        template_match_deviations=match_deviations,
        template_skipped=sorted(set(template.get("mapping", {})) - matched.keys()),
        rack_positions=racks,
        blocks=dict(blocks),
        unsupported=dict(unknown),
        diagnostic=data.get("diagnostic", ""),
        topology_diagnostics=road_built["topology_diagnostics"],
        entities=entities,
        texts=[e["text"] for e in entities if e.get("text")],
    )
    if unit_override is not None:
        evidence["unit_override"] = unit_override
    if unit_sanity_warning is not None:
        evidence["unit_sanity_warning"] = unit_sanity_warning

    layout = dict(
        version="1.0",
        drawing=path.name,
        unit_m=0.001,
        columns=columns,
        zones=zones,
        bounds=bounds,
        stations=stations,
        conveyors=conveyors,
        vision_portals=portals,
        road_network=road_built["road_network"],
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
        return compile_cad(source_path, read_cad(source_path, unit_mm=design.get("unit_mm")), design)
