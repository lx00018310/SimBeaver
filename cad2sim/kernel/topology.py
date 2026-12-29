"""Compile supported material flows into directed, measurable paths."""

from __future__ import annotations

import math

from cad2sim.core.design import process_mode
from cad2sim.kernel.router import DirectedRoadRouter


def require(condition, message):
    if not condition:
        raise ValueError(message)


def position(station):
    return [station["x"], station["y"]]


def projection(p, line):
    a, b = line["start"], line["end"]
    d = [j - i for i, j in zip(a, b)]
    t = sum((j - i) * v for i, j, v in zip(a, p, d)) / sum(v * v for v in d)
    return [i + min(1, max(0, t)) * v for i, v in zip(a, d)]


def compile_routes(layout, process, params, *, defer_dispatch=False):
    mode = process_mode(process)
    rules = process.get("rules", {})
    require(isinstance(rules, dict), "工艺规则必须是对象")
    if rules and mode != "conveyor":
        require(mode == "palletizing" and rules.get("scheduler") == "dual_line", "工艺规则与当前流程不匹配")
    stations = layout["stations"]
    belts = layout["conveyors"]
    for group in (stations, belts, layout["road_network"]["nodes"]):
        require(len({s["id"] for s in group}) == len(group), "设备、输送段或路网节点 ID 重复")
    for c in belts:
        require(math.dist(c["start"], c["end"]) > 0, f"{c['id']} 输送段长度为零")

    def by_kind(kind):
        return [s for s in stations if s["kind"] == kind]

    routes = []
    if mode == "conveyor":
        require(belts, "请映射输送中心线")
        from cad2sim.kernel.operations import compile_operations

        routes = compile_operations(belts, params, rules)
    if mode == "palletizing":
        depals, pals = by_kind("depalletizer"), by_kind("palletizer")
        mains = [c for c in belts if c["kind"] == "main"]
        branches = [c for c in belts if c["kind"] == "branch"]
        require(depals and pals, "请指定拆垛机和码垛机")
        require(mains and branches and len(mains) + len(branches) == len(belts), "配零需要主输送线与分支线")
        for branch in branches:
            require(
                math.dist(branch["start"], branch["end"]) * layout["unit_m"] + 1e-9
                >= params["physical"].get("item_pitch_m", 0),
                f"{branch['id']} 分支长度小于箱距，无法缓存",
            )
            start, end = branch["start"], branch["end"]
            main_id = branch.get("main")
            candidates = (
                [c for c in mains if c["id"] == main_id]
                if main_id
                else [c for c in mains if math.dist(projection(start, c), start) < 0.1]
            )
            require(len(candidates) == 1, f"{branch['id']} 分支需在主线上起步，或明确 main 接口")
            main = candidates[0]

            def match(group, key, p, belt):
                if key in belt:
                    hits = [s for s in group if s["id"] == belt[key]]
                    require(len(hits) == 1, f"{belt['id']} 的 {key} 未匹配设备")
                    return hits[0]
                return min(group, key=lambda s: math.dist(position(s), p))

            source = match(depals, "from_station", main["start"], main)
            target = match(pals, "to_station", end, branch)
            join = projection(start, main)
            points = [main["start"], join, start, end]
            routes.append(
                dict(
                    points=[p for i, p in enumerate(points) if i == 0 or p != points[i - 1]],
                    depal=source["id"],
                    pal=target["id"],
                    main=main["id"],
                    branch=branch["id"],
                )
            )
        for key, group in [("depal", depals), ("pal", pals), ("main", mains)]:
            require({r[key] for r in routes} == {s["id"] for s in group}, f"{key} 有设备或主线未连接分支")
    for route in routes:
        pts = route["points"]
        route["length_m"] = sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) * layout["unit_m"]
    topology = dict(mode=mode, routes=routes)
    if mode == "conveyor":
        return topology
    router = DirectedRoadRouter(layout)
    require(router.nodes and layout["road_network"]["edges"], "请标注有方向的 AGV 路网")
    require(
        all(e["from"] in router.nodes and e["to"] in router.nodes for e in layout["road_network"]["edges"]),
        "AGV 路段引用了未知节点",
    )

    def port(kind):
        group = by_kind(kind)
        require(len(group) == 1, f"请指定唯一的 {kind} 接驳点")
        return group[0]

    start, finish = port("asrs_supply"), port("asrs_finished")
    pickups = params["agv"].get("enable_finished_pickup", True)
    used = [start, finish] if mode == "agv" else [start, *depals] + ([finish, *pals] if pickups else [])
    docks = {}
    for s in used:
        nodes = (
            s.get("rack_nodes")
            or s.get("pick_nodes")
            or [s.get("dock_node") or router.nearest_node(*position(s))]
        )
        require(all(n in router.nodes for n in nodes), f"{s['id']} 接驳点不存在")
        if s["kind"] == "depalletizer":
            require(len(nodes) <= 2, "最多支持两个取料位")
        if s["kind"] == "palletizer":
            require(len(nodes) <= len(s.get("racks") or [None]), "成品托位与接驳点数量不匹配")
        docks[s["id"]] = nodes
    origin = docks[start["id"]][0]
    ends = {n for ns in docks.values() for n in ns}
    require(len(ends) > 1, "起点和终点接到了同一路网节点")
    for n in ends:
        router.route(origin, n)
        router.route(n, origin)
    for home in router.home_nodes:
        router.route(home, origin)
    if router.leaf_nodes & {origin}:
        for a in ends | set(router.home_nodes):
            for b in ends:
                router.route(a, b)
    topology.update(
        docks=docks, origin=origin, destination=docks[finish["id"]][0] if finish["id"] in docks else None
    )
    if rules and not defer_dispatch:
        from cad2sim.kernel.dispatch import prepare

        prepare(layout, params, rules, topology)
    return topology


def check_params(mode, params):
    p, e, a, d = [params[k] for k in ("physical", "equipment", "agv", "demand")]
    if mode != "agv":
        require(p.get("conveyor_speed_mps") and p.get("item_pitch_m"), "请确认输送速度和箱距")
    if mode != "conveyor":
        require(
            a.get("count") and a.get("speed_mps") and "dock_seconds" in a, "请确认 AGV 台数、速度和对接秒数"
        )
        require(p.get("source_pallet_boxes"), "请确认整板箱数")
    if mode == "palletizing":
        require(
            p.get("finished_pallet_boxes") and e.get("depalletizer_bpm") and e.get("palletizer_bpm"),
            "请确认成品每托箱数、拆垛与码垛节拍",
        )
    orders = d.get("orders")
    require(d.get("target_pick_boxes") or orders, "请提供目标箱数或实际订单")
    if orders:
        require(all(isinstance(o, dict) for o in orders), "订单行必须是对象")
        pick = [o for o in orders if o.get("flow", "pick") == "pick"]
        require(
            pick
            and all(
                type(o.get("boxes")) is int
                and o["boxes"] > 0
                and isinstance(o.get("sku"), str)
                and o["sku"]
                and isinstance(o.get("order_id"), str)
                and o["order_id"]
                and isinstance(o.get("release_minute", 0), (float, int))
                and o.get("release_minute", 0) >= 0
                for o in pick
            ),
            "订单需要编号、SKU、正整数箱数及非负放行时间",
        )
        if d.get("target_pick_boxes"):
            require(
                sum(o["boxes"] for o in pick) == d["target_pick_boxes"],
                "订单合计与目标箱数冲突，请核对订单口径",
            )
