"""Directed Leaf-Only Road Network Router for AGV/AMR fleets."""

from __future__ import annotations

import heapq
import math
from typing import Any


class DirectedRoadRouter:
    """Dijkstra router enforcing directed edges and Leaf-Only station/buffer constraints."""

    def __init__(self, layout: dict[str, Any]):
        self.unit_m = float(layout.get("unit_m", 0.001))
        road = layout.get("road_network", {})
        self.nodes: dict[str, tuple[float, float]] = {}
        self.leaf_nodes: set[str] = set()
        self.home_nodes: list[str] = []

        for n in road.get("nodes", []):
            nid = n["id"]
            self.nodes[nid] = (float(n["x"]), float(n["y"]))
            if n.get("leaf"):
                self.leaf_nodes.add(nid)
            if n.get("home"):
                self.home_nodes.append(nid)

        self.adj: dict[str, list[tuple[str, float]]] = {nid: [] for nid in self.nodes}
        for e in road.get("edges", []):
            u, v = e["from"], e["to"]
            if u not in self.nodes or v not in self.nodes:
                continue
            dist_m = e.get("cost_units", math.dist(self.nodes[u], self.nodes[v]) * self.unit_m)
            if not math.isfinite(dist_m) or dist_m < 0:
                raise ValueError("路网选路代价无效")
            self.adj[u].append((v, dist_m))
            if e.get("bidirectional"):
                self.adj[v].append((u, dist_m))

        self._cache: dict[tuple[str, str], tuple[list[str], float]] = {}

    def distance_m(self, start, goal):
        return self.route(start, goal)[1]

    def _length_m(self, path):
        # Cost penalties affect path selection only. Coalesce collinear segments
        # before measuring to keep event ordering stable at tied arrival times.
        points = []
        for node in path:
            pt = self.nodes[node]
            if points and pt == points[-1]:
                continue
            if len(points) >= 2:
                (x, y), (u, v) = points[-2:]
                a, b, c, d = u - x, v - y, pt[0] - u, pt[1] - v
                if abs(a * d - b * c) < 1e-3 and a * c + b * d >= 0:
                    points.pop()
            points.append(pt)
        return sum(math.hypot(v[0] - u[0], v[1] - u[1]) for u, v in zip(points, points[1:])) * self.unit_m

    def nearest_node(self, x: float, y: float) -> str | None:
        if not self.nodes:
            return None
        return min(
            self.nodes.keys(), key=lambda nid: math.hypot(self.nodes[nid][0] - x, self.nodes[nid][1] - y)
        )

    def route(self, start: str, goal: str) -> tuple[list[str], float]:
        """Return (node_id_path, distance_m). Respects Leaf-Only constraint."""
        if start not in self.nodes or goal not in self.nodes:
            raise ValueError(f"AGV 节点不存在 {start} → {goal}")
        if start == goal:
            return [start], 0.0
        key = (start, goal)
        if key in self._cache:
            return self._cache[key]

        pq: list[tuple[float, str]] = [(0.0, start)]
        dist: dict[str, float] = {start: 0.0}
        prev: dict[str, str] = {}

        while pq:
            d, u = heapq.heappop(pq)
            if u == goal:
                break
            if d > dist.get(u, float("inf")):
                continue
            for v, w in self.adj.get(u, []):
                # Leaf-Only constraint: cannot transit through a leaf node unless it is the goal
                if v in self.leaf_nodes and v != goal:
                    continue
                nd = d + w
                if nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(pq, (nd, v))

        if goal not in dist:
            raise ValueError(f"AGV 路网不通 {start} → {goal}，请核对方向和接驳点")
        else:
            path = []
            cur = goal
            while cur in prev:
                path.append(cur)
                cur = prev[cur]
            path.append(start)
            path.reverse()
            res = (path, self._length_m(path))

        self._cache[key] = res
        return res

    def interpolate_xy(self, path: list[str], progress: float) -> tuple[float, float]:
        """Interpolate CAD (x, y) coordinate along a node path for progress in [0, 1]."""
        if not path:
            return (0.0, 0.0)
        if len(path) == 1 or progress <= 0.0:
            return self.nodes.get(path[0], (0.0, 0.0))
        if progress >= 1.0:
            return self.nodes.get(path[-1], (0.0, 0.0))

        segs: list[tuple[tuple[float, float], tuple[float, float], float]] = []
        total = 0.0
        for a, b in zip(path, path[1:]):
            pa = self.nodes.get(a, (0.0, 0.0))
            pb = self.nodes.get(b, (0.0, 0.0))
            d = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
            segs.append((pa, pb, d))
            total += d

        if total <= 1e-6:
            return self.nodes.get(path[0], (0.0, 0.0))

        target = progress * total
        acc = 0.0
        for pa, pb, d in segs:
            if acc + d >= target and d > 1e-6:
                f = (target - acc) / d
                return (pa[0] + (pb[0] - pa[0]) * f, pa[1] + (pb[1] - pa[1]) * f)
            acc += d
        return self.nodes.get(path[-1], (0.0, 0.0))
