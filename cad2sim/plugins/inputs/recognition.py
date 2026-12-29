"""Evidence-based suggestions. Geometry alone never determines an equipment role."""

from collections import defaultdict
import math
import re
import unicodedata

NAMES = {
    "depalletizer": r"拆垛|卸垛|拆盘|拆板|拆码分离|\bDE\s*PAL(?:LETIZ(?:ER|ING))?\b",
    "palletizer": r"码垛|堆垛机器人|码盘|装垛|\bPALLETIZ(?:ER|ING)\b",
    "asrs_supply": r"整板出库|原料出库|供料口|来料口|上料口|\b(?:INFEED|SUPPLY DOCK)\b",
    "asrs_finished": r"成品(?:入库|回库|口)|零头接驳点|下料口|\b(?:OUTFEED|FINISHED DOCK)\b",
    "vision": r"视觉(?:复核|门架|相机|检测)|读码器|扫码门|\b(?:VISION|SCANNER)\b",
    "shelf": r"货架|立体仓储架|\b(?:SHELF|RACK)\b",
    "buffer": r"缓存(?:区|位|库)|暂存区|\bBUFFER\b",
    "branch": r"支输送线|支线|分支输送|分拣线|\b(?:BRANCH|DIVERT)\b",
    "main": r"主线|主输送|输送(?:机|线|带)|皮带线|辊筒线|滚筒线|滚道线|\b(?:CONVEYOR|CV|BELT|ROLLER)\b",
    "two_way": r"(?:AGV|AMR).*(?:双向|TWO WAY|BIDIRECTIONAL)|双向.*(?:AGV|AMR)",
    "lane": r"(?:AGV|AMR).*(?:单向|行驶|路径|车道|路线|LANE|PATH|ROUTE)",
}
LINES = {"main", "branch", "lane", "two_way"}


def roles(label):
    clean = re.sub(r"[_\-./\s]+", " ", unicodedata.normalize("NFKC", label).upper())
    if re.search("文字|标注|尺寸|图例|注释|预留|拆除|废弃|TEXT|DIMENSION|LEGEND", clean):
        return set()
    found = {key for key, pattern in NAMES.items() if re.search(pattern, clean)}
    if "branch" in found:
        found.discard("main")
    if "two_way" in found:
        found.discard("lane")
    return found


def _convex_hull(points):
    pts = sorted({(float(p[0]), float(p[1])) for p in points})
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _obb_dimensions(points):
    """Return rotation-invariant minimum-area OBB two-axis sorted dimensions [short, long]."""
    hull = _convex_hull(points)
    if len(hull) < 3:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return tuple(sorted((round(max(xs) - min(xs)), round(max(ys) - min(ys)))))
    best_area = float("inf")
    best_dims = (0.0, 0.0)
    n = len(hull)
    for i in range(n):
        p1 = hull[i]
        p2 = hull[(i + 1) % n]
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        edge_len = math.hypot(dx, dy)
        if edge_len <= 1e-9:
            continue
        ux, uy = dx / edge_len, dy / edge_len
        vx, vy = -uy, ux
        min_u = min_v = float("inf")
        max_u = max_v = -float("inf")
        for px, py in hull:
            pu = px * ux + py * uy
            pv = px * vx + py * vy
            if pu < min_u:
                min_u = pu
            if pu > max_u:
                max_u = pu
            if pv < min_v:
                min_v = pv
            if pv > max_v:
                max_v = pv
        w = max_u - min_u
        h = max_v - min_v
        area = w * h
        if area < best_area:
            best_area = area
            best_dims = (w, h)
    return tuple(sorted((round(best_dims[0]), round(best_dims[1]))))


def _point_to_segment_dist(point, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-18:
        return math.dist(point, a)
    t = max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / seg_len_sq))
    return math.hypot(point[0] - (ax + t * dx), point[1] - (ay + t * dy))


def _point_to_entity_dist(point, entity, bounds):
    """Shortest distance from point to entity bounding box (0 if inside) or polyline segments."""
    x_min, y_min, x_max, y_max = bounds
    k = entity["type"]
    pts = entity["points"]
    if k in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "SPLINE") and len(pts) >= 2:
        return min(_point_to_segment_dist(point, a, b) for a, b in zip(pts, pts[1:]))
    # For INSERT / CIRCLE / closed footprints: distance to AABB (0 when inside)
    px, py = point[0], point[1]
    dx = max(x_min - px, 0.0, px - x_max)
    dy = max(y_min - py, 0.0, py - y_max)
    return math.hypot(dx, dy)


def block_sizes(entities):
    """Compute rotation-invariant block dimensions (prefer local_size, else OBB)."""
    sizes = defaultdict(set)
    for e in entities:
        if e.get("name") and e["type"] == "INSERT":
            if e.get("local_size") and len(e["local_size"]) == 2:
                dims = tuple(sorted((round(e["local_size"][0]), round(e["local_size"][1]))))
            else:
                dims = _obb_dimensions(e["points"])
            sizes["block:" + e["name"]].add(dims)
    return {k: [list(v) for v in sorted(a)] for k, a in sizes.items()}


def template_for(cad, mapping):
    named = {k: v for k, v in mapping.items() if k.startswith(("block:", "layer:"))}
    sizes = block_sizes(cad.get("entities", []))
    return dict(mapping=named, sizes_mm={k: sizes[k] for k in named if k in sizes})


def _sizes_match_with_tolerance(actual_list, expected_list, rel_tol=0.03, abs_tol_mm=30.0):
    """Return (matched, max_rel_err, max_abs_err) checking tolerance on each expected size pair."""
    if not actual_list or not expected_list:
        return False, None, None
    max_rel = 0.0
    max_abs = 0.0
    for exp in expected_list:
        ew, eh = sorted((float(exp[0]), float(exp[1])))
        best = None
        for act in actual_list:
            aw, ah = sorted((float(act[0]), float(act[1])))
            dw, dh = abs(aw - ew), abs(ah - eh)
            rw = dw / max(ew, 1.0)
            rh = dh / max(eh, 1.0)
            if dw <= abs_tol_mm and dh <= abs_tol_mm and rw <= rel_tol and rh <= rel_tol:
                cand = (max(rw, rh), max(dw, dh))
                if best is None or cand < best:
                    best = cand
        if best is None:
            return False, None, None
        max_rel = max(max_rel, best[0])
        max_abs = max(max_abs, best[1])
    return True, round(max_rel, 5), round(max_abs, 3)


def match_template_detailed(template, entities, rel_tol=0.03, abs_tol_mm=30.0):
    """Match template mapping with rotation-invariant tolerance, returning (matched, deviations)."""
    sizes = block_sizes(entities)
    layers = {"layer:" + e["layer"] for e in entities}
    matched = {}
    deviations = {}
    template_sizes = template.get("sizes_mm", {})
    for key, role in template.get("mapping", {}).items():
        if key in layers:
            matched[key] = role
            continue
        if key in sizes and key in template_sizes:
            ok, rel_err, abs_err = _sizes_match_with_tolerance(
                sizes[key], template_sizes[key], rel_tol=rel_tol, abs_tol_mm=abs_tol_mm
            )
            if ok:
                matched[key] = role
                deviations[key] = {
                    "expected_mm": template_sizes[key],
                    "actual_mm": sizes[key],
                    "max_rel_err": rel_err,
                    "max_abs_err_mm": abs_err,
                }
    return matched, deviations


def match_template(template, entities):
    matched, _ = match_template_detailed(template, entities)
    return matched


def recognize(entities, mapping):
    """Associate annotations (and LEADER/MLEADER callouts) to nearest unique footprint, then compare peers."""
    groups = defaultdict(list)
    labels = []
    leaders = []
    footprints = []
    hints = defaultdict(list)
    ambiguous = set()

    for e in entities:
        tag, k = e["id"], e["type"]
        if k in ("LEADER", "MLEADER") and not e.get("manual"):
            if e.get("arrow"):
                leaders.append(e)
            continue
        if k in ("TEXT", "MTEXT", "ATTRIB") and e.get("text") and not e.get("manual"):
            if e.get("role") == "ignore" or "id:" + tag in mapping:
                continue
            if found := roles(e["text"]):
                labels.append((e, found))
            continue
        if e["role"] and k == "INSERT":
            x, y = zip(*e["points"])
            bounds = (min(x), min(y), max(x), max(y))
            footprints.append((e, bounds, (bounds[2] - bounds[0], bounds[3] - bounds[1])))
        if e["role"] or k not in ("INSERT", "LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE"):
            continue
        block = k == "INSERT"
        key = (
            "block:" + e["name"]
            if block and e.get("name")
            else "id:" + tag
            if k == "CIRCLE" or e["layer"] == "0"
            else "layer:" + e["layer"]
        )
        groups[key].append(e)
        x, y = zip(*e["points"])
        bounds = (min(x), min(y), max(x), max(y))
        span = (bounds[2] - bounds[0], bounds[3] - bounds[1])
        if block or k in ("CIRCLE", "LINE", "LWPOLYLINE", "POLYLINE"):
            footprints.append((e, bounds, span))
        for source in (e.get("name", ""), e["layer"], *e.get("attributes", [])):
            for role in roles(source):
                if (role in LINES) == (not block and k != "CIRCLE"):
                    hints[tag].append((role, source))
        if not block and k != "CIRCLE" and len(e["points"]) > 2 and e["points"][0] == e["points"][-1]:
            ambiguous.add(tag)

    # Phase 1: LEADER / MLEADER priority matching via arrowhead tip
    consumed_label_ids = set()
    for ldr in leaders:
        arrow = ldr["arrow"]
        text_pt = ldr.get("text_point") or ldr["points"][-1]
        ldr_text = ldr.get("text") or ""
        matched_label_entity = None
        if ldr_text:
            ldr_roles = roles(ldr_text)
        else:
            # Find nearest unconsumed text label to leader tail
            best_lbl = None
            best_d = float("inf")
            for lbl_e, lbl_roles in labels:
                if lbl_e["id"] in consumed_label_ids:
                    continue
                d = math.dist(text_pt, lbl_e["points"][0])
                if d < best_d and d <= 1000.0:
                    best_d = d
                    best_lbl = (lbl_e, lbl_roles)
            if best_lbl is None:
                continue
            matched_label_entity, ldr_roles = best_lbl
            ldr_text = matched_label_entity["text"]
            consumed_label_ids.add(matched_label_entity["id"])
        if not ldr_roles:
            continue
        hits = []
        for e, bounds, (w, h) in footprints:
            is_line_entity = e["type"] not in ("INSERT", "CIRCLE")
            compatible = {r for r in ldr_roles if (r in LINES) == is_line_entity}
            if not compatible:
                continue
            dist = _point_to_entity_dist(arrow, e, bounds)
            if dist <= max(500.0, math.hypot(w, h) * 0.5):
                hits.append((dist, e, compatible))
        hits.sort(key=lambda item: item[0])
        if not hits:
            continue
        if len(hits) > 1 and hits[1][0] - hits[0][0] < max(1.0, 0.15 * max(hits[0][0], 1.0)):
            ambiguous.update(e["id"] for _, e, _ in hits[:2])
            continue
        dist, target_e, compatible = hits[0]
        for role in compatible:
            hints[target_e["id"]].append((role, f"{ldr_text} · 引线箭头距边界 {dist:.0f} mm"))
        if matched_label_entity and matched_label_entity["role"] in compatible and matched_label_entity["layer"] not in ("STATION_PAL", "STATION_DEPAL"):
            matched_label_entity["role"] = ""

    # Phase 2: Remaining text labels matched by shortest distance to bbox / polyline boundary
    for label, kinds in labels:
        if label["id"] in consumed_label_ids:
            continue
        non_line_kinds = kinds - LINES
        line_kinds = kinds & LINES
        point = label["points"][0]
        hits = []
        for e, bounds, (w, h) in footprints:
            is_line_entity = e["type"] not in ("INSERT", "CIRCLE")
            compatible = line_kinds if is_line_entity else non_line_kinds
            if not compatible:
                continue
            distance = _point_to_entity_dist(point, e, bounds)
            max_reach = max(500.0, min(math.hypot(w, h) * 0.9, 3000.0)) if is_line_entity else max(500.0, math.hypot(w, h) * 0.9)
            if distance <= max_reach:
                hits.append((distance, e, compatible))
        hits.sort(key=lambda pair: pair[0])
        if not hits:
            continue
        if len(hits) > 1 and hits[1][0] - hits[0][0] < max(1.0, 0.15 * max(hits[0][0], 1.0)):
            ambiguous.update(e["id"] for _, e, _ in hits[:2])
            continue
        distance, e, compatible = hits[0]
        for role in compatible:
            hints[e["id"]].append((role, f"{label['text']} · 距边界 {distance:.0f} mm"))
        if label["role"] in compatible and label["layer"] not in ("STATION_PAL", "STATION_DEPAL"):
            label["role"] = ""  # The block carries the location, not the text insertion point.

    results = []
    for key, peers in groups.items():
        evidence = [h for e in peers for h in hints[e["id"]]]
        choices = {r for r, _ in evidence}
        if not choices and not key.startswith("block:"):
            continue
        conflicts = len(choices) > 1 or any(e["id"] in ambiguous for e in peers)
        # Mixing drawing primitives on one layer is common. Do not generalize a
        # station or a centreline to unrelated entities in that layer.
        if key.startswith("layer:") and (
            any(not hints[e["id"]] for e in peers)
            or any(
                e["layer"] == key[6:] and e["type"] not in ("LINE", "LWPOLYLINE", "POLYLINE")
                for e in entities
            )
        ):
            conflicts = True
        role = next(iter(choices)) if len(choices) == 1 and not conflicts else ""
        supported = sum(bool(hints[e["id"]]) for e in peers)
        certain = role and supported == len(peers)
        samples = []
        for e in peers:
            x, y = zip(*e["points"])
            if len(samples) < 4:
                samples.append(
                    dict(
                        id=e["id"],
                        bounds=[min(x), min(y), max(x), max(y)],
                        labels=sorted(set(r for r, _ in hints[e["id"]])),
                    )
                )
            if certain:
                e["role"] = role
                e["inferred"] = True
        reason = list(dict.fromkeys(label for _, label in evidence))[:3]
        results.append(
            dict(
                key=key,
                role=role,
                count=len(peers),
                supported=supported,
                samples=samples,
                evidence=reason,
                status="conflict"
                if conflicts
                else "inferred"
                if certain
                else "suggested"
                if role
                else "unknown",
            )
        )
    return sorted(results, key=lambda r: (r["status"] == "unknown", -r["count"], r["key"]))
