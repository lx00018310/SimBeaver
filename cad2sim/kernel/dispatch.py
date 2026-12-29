"""Translate validated project data into a dual-feed dispatch and replay."""

from collections import defaultdict, deque
from itertools import accumulate
from random import Random
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

from cad2sim.kernel.dual_line import LineSimulation, Order
from cad2sim.kernel.topology import require


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    scheduler: Literal["dual_line"]
    batch_count: PositiveInt
    window_hours: PositiveFloat
    slice_minutes: PositiveFloat
    layer_take_fraction: float = Field(ge=0, lt=1)
    source_buffer_pallets_per_side: PositiveInt
    dispatch_buffer_target: int = Field(ge=0)
    enable_wip_buffer: bool
    wip_idle_seconds: PositiveFloat
    empty_pallet_mode: Literal["fixed_time", "agv_supply"]
    agv_mode: Literal["layout", "fixed"]
    agv_supply_seconds: PositiveFloat
    agv_source_return_seconds: PositiveFloat
    station_bpm: dict[str, PositiveFloat] = {}
    batch: PositiveInt | None = None
    return_to_dispatch_if_needed: bool = False
    finished_to_wip_then_loading: bool = False
    loading_fleet: PositiveInt | None = None
    direct_fleet: PositiveInt | None = None
    extra_starts: list[str] = []


def partition(rows, totals, rule):
    """Split only between whole vehicles. Include non-pick volume in the split."""
    orders = {}
    volumes = defaultdict(int)
    for row in rows:
        oid = row["order_id"]
        release = row.get("release_minute", 0) * 60
        order = orders.setdefault(oid, Order(oid, release))
        require(release == order.release_second, f"{oid} 同一订单有多个放单时间")
        order.demand[row["sku"]] += row["boxes"]
        volumes[oid] += row["boxes"]
    totals = totals or volumes
    require(
        all(oid in totals and totals[oid] >= qty for oid, qty in volumes.items()), "整车总量与配零订单不匹配"
    )
    count = rule.batch_count
    shipping = bool(getattr(rule, 'loading_fleet', None))
    ids = list(totals)
    prefix = list(accumulate(totals.values(), initial=0))
    require(len(ids) >= count and (rule.batch or 1) <= count, "批次号、批次数与车次不匹配")
    cuts = [0]
    for i in range(1, count):
        cuts.append(
            min(
                range(cuts[-1] + 1, len(ids) - count + i + 1),
                key=lambda j: abs(prefix[j] * count - prefix[-1] * i),
            )
        )
    cuts.append(len(ids))
    batches, sequence = [], []
    for i, (a, b) in enumerate(zip(cuts, cuts[1:]), 1):
        if rule.batch and rule.batch != i:
            continue
        group = sorted((orders[k] for k in ids[a:b] if k in orders), key=lambda o: o.release_second)
        require(group or shipping, f"批次 {i} 无配零任务，需调整分批")
        sequence.extend(group)
        batches.append(
            dict(
                batch=i,
                vehicles=b - a,
                **({"truck_ids": ids[a:b]} if shipping else {}),
                orders=len(group),
                total_boxes=prefix[b] - prefix[a],
                pick_boxes=sum(o.boxes for o in group),
                window_hours=rule.window_hours,
            )
        )
    return sequence, batches


def prepare(layout, params, rules, topology):
    rule = Dispatch(**rules)
    geometry = layout.get("line_geometry")
    require(geometry and topology["mode"] == "palletizing", "双线调度需要双侧拆垛、托位、缓存及路网标注")
    phy, equip, agv, demand = [params[k] for k in ("physical", "equipment", "agv", "demand")]
    depals = ["DEPAL-03", "DEPAL-04"]
    robots = [f"R{i + 1}" for i in range(len(geometry["robot_x"]))]
    require(not set(rule.station_bpm) - set(depals + robots), "设备节拍包含未知设备")
    require(
        len(topology["routes"]) == 2 * len(robots)
        and {(r["depal"], r["pal"]) for r in topology["routes"]} == {(d, p) for d in depals for p in robots},
        "双线要求每台码垛机接入两侧主线",
    )
    require(
        equip["order_slots_per_palletizer"] <= 2 and equip["depalletizer_pick_positions"] <= 2,
        "取料位或托位超过两个",
    )
    nodes = {node["id"] for node in layout["road_network"]["nodes"]}
    required = {
        "asrs_out",
        "asrs_return",
        "asrs_finished",
        "buffer0_in",
        "buffer0_out",
        "buffer1_in",
        "buffer1_out",
    }
    if equip["depalletizer_pick_positions"] == 2:
        required.update(["pick0", "pick1"])
    if rule.empty_pallet_mode == "agv_supply":
        required.update(["empty0", "empty1", "shelf_out"])
    if agv["enable_prefetch"] or rule.return_to_dispatch_if_needed:
        required.update(f"dispatch:{i}" for i in range(len(geometry["dispatch_buffer"]["slots"])))
    if rule.enable_wip_buffer or rule.finished_to_wip_then_loading:
        required.update(f"wip:{i}" for i in range(len(geometry["wip_buffer"]["slots"])))
    if rule.finished_to_wip_then_loading:
        docks = (geometry.get("loading_docks") or {}).get("slots") or []
        require(bool(docks), "启用中转装车闭环需要配置装车线工位 loading_docks")
        required.update(f"loading:{i}" for i in range(len(docks)))
    for i in range(len(robots)):
        required.update(f"rack:{i}:{j}" for j in range(equip["order_slots_per_palletizer"]))
    require(required <= nodes, "双线路网缺少节点 " + ", ".join(sorted(required - nodes)[:8]))
    require(layout["unit_m"] == geometry["unit_m"], "双线标注单位与模型不符")
    for route in topology["routes"]:
        side = depals.index(route["depal"])
        i = robots.index(route["pal"])
        x = geometry["branch_x"][side][i]
        y = geometry["line_y"][side]
        require(
            route["points"]
            == [[geometry["staging_x"][side][0], y], [x, y], *[[x, v] for v in geometry["branch_y"][side]]],
            f"{route['branch']} 与双线标注不一致，请一并修订",
        )
    require(any(n.get("home") for n in layout["road_network"]["nodes"]), "双线路网缺少停车位")
    require(rule.dispatch_buffer_target <= len(geometry["dispatch_buffer"]["slots"]), "预拉数量超出缓存托位")

    require(
        rule.source_buffer_pallets_per_side
        <= min(len(s["infeed_slots"]) for s in layout["stations"] if s["kind"] == "depalletizer"),
        "原料缓存超出供料托位数",
    )
    rows = [r for r in demand.get("orders", []) if r.get("flow", "pick") == "pick"]
    require(rows, "双线调度需订单和 SKU 规格")
    profiles = demand["sku_profiles"]
    for sku in {r["sku"] for r in rows}:
        spec = profiles.get(sku, {})
        require(
            all(type(spec.get(k)) is int for k in ("pallet_boxes", "layer_boxes"))
            and 0 < spec["layer_boxes"] <= spec["pallet_boxes"],
            f"{sku} 整层或整托箱数无效",
        )
    config = dict(
        rule.model_dump(),
        shift_hours=params["shift_hours"],
        carton_pitch_m=phy["item_pitch_m"],
        conveyor_speed_mps=phy["conveyor_speed_mps"],
        finished_pallet_boxes=phy["finished_pallet_boxes"],
        source_pallet_boxes=phy["source_pallet_boxes"],
        boxes_per_layer=phy["boxes_per_layer"],
        depalletizer_pick_positions=equip["depalletizer_pick_positions"],
        depalletizer_boxes_per_minute=[rule.station_bpm.get(s, equip["depalletizer_bpm"]) for s in depals],
        robot_boxes_per_minute=[rule.station_bpm.get(s, equip["palletizer_bpm"]) for s in robots],
        agv_count=agv["count"],
        agv_speed_mps=agv["speed_mps"],
        agv_dock_seconds=agv["dock_seconds"],
        order_slots_per_robot=equip["order_slots_per_palletizer"],
        enable_finished_agv_pickup=agv["enable_finished_pickup"],
        empty_pallet_swap_seconds=equip["empty_pallet_swap_s"],
        enable_dispatch_buffer_prefetch=agv["enable_prefetch"],
        sku_profiles=profiles,
        target_pick_boxes=demand["target_pick_boxes"],
    )
    totals = demand.get("vehicle_totals")
    if rule.loading_fleet or rule.direct_fleet:
        from cad2sim.kernel.shipping import validate_manifest

        require(rule.loading_fleet and rule.direct_fleet and rule.finished_to_wip_then_loading
                and agv["enable_finished_pickup"] and rule.agv_mode == "layout", "专职车队需要两组车数及路网中转装车模式")
        require(agv["count"] > rule.loading_fleet + rule.direct_fleet, "配零区至少需要一台 AGV")
        starts = [n["id"] for n in layout["road_network"]["nodes"] if n.get("home")] + rule.extra_starts
        require(len(set(starts)) == len(starts) and set(starts) <= nodes and len(starts) >= agv["count"],
                "专职车队需要足够的不重复起点，请从现有路网指定 extra_starts")
        manifest = demand.get("shipping_manifest")
        validate_manifest(manifest, rows, demand["total_boxes"])
        totals = manifest["totals"]
        config["shipping_manifest"] = manifest
        config["agv_count"] -= rule.loading_fleet + rule.direct_fleet
        coords = {n["id"]: [n["x"], n["y"]] for n in layout["road_network"]["nodes"]}
        require(all(coords[f"loading:{i}"] == pt for i, pt in enumerate(docks)), "装车线与路网节点位置不一致")
    orders, batches = partition(rows, totals, rule)
    if rule.batch:
        chosen = {o.order_id for o in orders}
        rows = [r for r in rows if r["order_id"] in chosen]
    return config, orders, batches, rows


def schedule(layout, params, rules, topology, strategy, noise):
    config, orders, batches, rows = prepare(layout, params, rules, topology)
    config["service_time_variation"] = noise
    algorithms = {
        "fifo-default": "default",
        "palletizing-priority": "palletizing",
        "continuous": "continuous",
    }
    require(strategy in algorithms, "所选调度策略不适用双线")
    algorithm = algorithms[strategy]

    def solve(plan):
        rng = Random(params.get("seed", 0)) if noise else None
        sim = LineSimulation(
            config, orders, layout, rng, batches=batches, algorithm=algorithm, spread_by_batch=plan
        )
        return sim, sim.run()

    spread = (True,) * len(batches)
    sim, report = solve(spread)
    if algorithm == "continuous":
        compact = (False,) * len(batches)
        other = solve(compact)
        mixed = tuple(
            a["elapsed_seconds"] <= b["elapsed_seconds"]
            for a, b in zip(report["batches"], other[1]["batches"])
        )
        candidates = [(sim, report), other]
        if mixed not in (spread, compact):
            candidates.append(solve(mixed))
        sim, report = min(candidates, key=lambda result: result[0].finished_time)
    report.update(
        feed=sim.feed,
        lifts=sim.lifts,
        shelf=sim.shelf,
        algorithm=algorithm,
        spread_by_batch=list(sim.spread_by_batch),
    )
    routes = {}
    for i, route in enumerate(topology["routes"]):
        side = int(route["depal"][-1]) - 3
        robot = int(route["pal"][1:]) - 1
        routes[side, robot] = i
        leg = sim.delivery_routes[side, robot][0]
        branch_s = sim.capacities["branch_length_m"][side] / config["conveyor_speed_mps"]
        route.update(
            travel=leg.seconds + branch_s,
            branch_s=branch_s,
            staging_s=sim.capacities["staging_length_m"][side] / config["conveyor_speed_mps"],
        )
    indices = defaultdict(deque)
    for i, row in enumerate(rows):
        indices[row["order_id"], row["sku"]].append([i, row["boxes"]])
    moves = []
    for c in sim.records.values():
        q = indices[c["key"]]
        i, _ = q[0]
        q[0][1] -= 1
        if not q[0][1]:
            q.popleft()
        finish = c["packed"]
        moves.append(
            [
                c["entry"],
                finish - sim.robot_time[c["robot"]],
                finish,
                routes[c["side"], c["robot"]],
                i,
                c["slot"],
                c["rack"],
                c["delivered"],
                c["depart"],
            ]
        )
    vehicles = [dict(id=u.agv_id, home=u.home_node, trips=fleet.log[u.index],
                     **({"fleet": name} if sim.shipping else {}))
                for name, fleet in sim.fleets.items() for u in fleet.units]
    if sim.shipping:
        sim.shipping.report(report, vehicles)
    return rows, moves, list(sim.racks.values()), vehicles, report
