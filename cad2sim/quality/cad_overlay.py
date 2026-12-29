"""Check a drawing overlay against original planar geometry, before camera fitting."""

import math

# The exported underlay is quantised to 0.1 mm. This is not a navigation tolerance.
EPS_MM = 0.1


def _covered(a, b, segments):
    """Union of collinear intervals. A crossing or two isolated endpoints is insufficient."""
    x, y = a
    length = math.dist(a, b)
    if not length:
        return False
    dx, dy = (b[0] - x) / length, (b[1] - y) / length
    intervals = []
    for (u, v), (s, t) in segments:
        if (
            abs((u - x) * dy - (v - y) * dx) > EPS_MM
            or abs((s - x) * dy - (t - y) * dx) > EPS_MM
        ):
            continue
        p = (u - x) * dx + (v - y) * dy
        q = (s - x) * dx + (t - y) * dy
        if abs(p - q) > 1e-9 and min(p, q) < length and max(p, q) > 0:
            intervals.append((min(p, q), max(p, q)))
    reached = 0
    for lo, hi in sorted(intervals):
        if lo > reached + EPS_MM:
            break
        reached = max(reached, hi)
        if reached >= length - EPS_MM:
            return True
    return False


def check_overlay(layout, segments):
    nodes = layout["nodes_mm"]
    # Never enlarge the drawing to fit misplaced animation coordinates.
    xmin = ymin = math.inf
    xmax = ymax = -math.inf
    for a, b in segments:
        xmin, xmax = min(xmin, a[0], b[0]), max(xmax, a[0], b[0])
        ymin, ymax = min(ymin, a[1], b[1]), max(ymax, a[1], b[1])
    for name, (x, y) in nodes.items():
        if not (
            xmin - EPS_MM <= x <= xmax + EPS_MM and ymin - EPS_MM <= y <= ymax + EPS_MM
        ):
            raise ValueError(f"节点 {name} 超出原图几何范围，请核对单位和坐标")
    checked = 0
    for link in layout["links"]:
        if link["estimated"]:
            continue
        a, b = link["a"], link["b"]
        if not _covered(nodes[a], nodes[b], segments):
            raise ValueError(f"原图线段未连续覆盖 {a} → {b}，请核对路径依据")
        checked += 1
    return {
        "drawing_bounds_mm": [xmin, ymin, xmax, ymax],
        "verified_segments": checked,
        "estimated_segments": len(layout["links"]) - checked,
        "elevation_groups": len(layout.get("elevations", [])),
    }
