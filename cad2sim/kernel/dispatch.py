"""Translate validated project data into a dual-feed dispatch and replay."""

from collections import defaultdict, deque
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
    # P4 pluggable scheduling decision hook parameters (default to legacy behavior)
    admission_policy: Literal["default", "fcfs", "largest_first", "smallest_first", "sku_overlap", "dispatch_reuse_priority", "weighted_score"] = "default"
    admission_weights: dict[str, float] = {}
    batch_policy: Literal["volume_split", "pick_balanced", "sku_clustered_balanced"] = "volume_split"
    sku_policy: Literal["default", "reuse_dispatch_first", "next_need_first"] = "default"
    palletizer_policy: Literal["default", "earliest_available", "sku_affinity_balanced"] = "default"
    agv_dispatch_policy: Literal["default", "nearest_reachable", "earliest_completion", "wait_aging"] = "default"
    agv_aging_scale_s: PositiveFloat = 30.0
    lane_release_policy: Literal["immediate", "first_pallet_ready", "kit_ratio", "sync_estimated"] = "immediate"
    lane_release_kit_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    lane_release_max_wait_s: PositiveFloat | None = None


def partition(rows, totals, rule, *, custom_batch_fn=None, hook_recorder=None):
    """Split only between whole vehicles. Include non-pick volume in the split."""
    from cad2sim.plugins.strategies.policies import partition_truck_batches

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
    require(len(ids) >= count and (rule.batch or 1) <= count, "批次号、批次数与车次不匹配")

    truck_skus = {oid: set(o.demand.keys()) for oid, o in orders.items()}
    default_groups, _ = partition_truck_batches(
        "volume_split", ids, totals, volumes, truck_skus, count
    )
    batch_policy = getattr(rule, "batch_policy", "volume_split")
    if batch_policy == "volume_split" and custom_batch_fn is None:
        groups, reason = default_groups, "volume_split"
    else:
        groups, reason = partition_truck_batches(
            batch_policy, ids, totals, volumes, truck_skus, count, custom_fn=custom_batch_fn
        )
    if hook_recorder is not None and count > 1:
        hook_recorder.record(
            "batch",
            time_s=0.0,
            default_choice=[len(g) for g in default_groups],
            chosen=[len(g) for g in groups] if groups == default_groups else [list(g[:2]) for g in groups],
            reason=reason,
            feasible_count=len(ids),
        )

    batches, sequence = [], []
    for i, group_ids in enumerate(groups, 1):
        if rule.batch and rule.batch != i:
            continue
        group = sorted((orders[k] for k in group_ids if k in orders), key=lambda o: o.release_second)
        require(group or shipping, f"批次 {i} 无配零任务，需调整分批")
        sequence.extend(group)
        batches.append(
            dict(
                batch=i,
                vehicles=len(group_ids),
                **({"truck_ids": list(group_ids)} if shipping else {}),
                orders=len(group),
                total_boxes=sum(totals[k] for k in group_ids),
                pick_boxes=sum(o.boxes for o in group),
                window_hours=rule.window_hours,
            )
        )
    return sequence, batches


def prepare(layout, params, rules, topology, *, custom_batch_fn=None, hook_recorder=None):
    rule = Dispatch(**rules)
    geometry = layout.get("line_geometry")
    require(geometry and topology["mode"] == "palletizing", "双线调度需要双侧拆垛、托位、缓存及路网标注")
    phy, equip, agv, demand = [params[k] for k in ("physical", "equipment", "agv", "demand")]
    shelf_capacity = geometry.get("shelf", {}).get("capacity")
    require(type(shelf_capacity) is int and shelf_capacity >= 0, "空托货架容量必须为非负整数")
    depals = [None, None]
    robots = [None] * len(geometry["robot_x"])
    for route in topology["routes"]:
        points = route["points"]
        matches = [(side, i) for side, y in enumerate(geometry["line_y"])
                   for i, x in enumerate(geometry["branch_x"][side])
                   if points == [[geometry["staging_x"][side][0], y], [x, y],
                                 *[[x, v] for v in geometry["branch_y"][side]]]]
        require(len(matches) == 1, f"{route['branch']} 与双线标注不一致或对应位置不唯一")
        side, i = matches[0]
        require(side < 2 and i < len(robots) and depals[side] in (None, route["depal"])
                and robots[i] in (None, route["pal"]), "双线设备与主线、支线的对应关系冲突")
        depals[side], robots[i] = route["depal"], route["pal"]
        route.update(side_index=side, robot_index=i)
    require(None not in depals + robots and len(set(depals + robots)) == 2 + len(robots), "双线设备映射缺失或重复")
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
        robot_ids=robots,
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
    orders, batches = partition(
        rows, totals, rule, custom_batch_fn=custom_batch_fn, hook_recorder=hook_recorder
    )
    if rule.batch:
        chosen = {o.order_id for o in orders}
        rows = [r for r in rows if r["order_id"] in chosen]
    return config, orders, batches, rows


def schedule(layout, params, rules, topology, strategy, noise, *, strategy_obj=None):
    from cad2sim.plugins.strategies.policies import HookRecorder

    eff_rules = dict(rules)
    custom_hooks = {}
    base_alg_override = None
    if strategy_obj is not None:
        if hasattr(strategy_obj, "get_hook_policies"):
            hp = strategy_obj.get_hook_policies() or {}
            base_alg_override = hp.get("base_algorithm")
            for k in (
                "admission_policy",
                "admission_weights",
                "batch_policy",
                "sku_policy",
                "palletizer_policy",
                "agv_dispatch_policy",
                "agv_aging_scale_s",
                "lane_release_policy",
                "lane_release_kit_ratio",
                "lane_release_max_wait_s",
            ):
                if k in hp and hp[k] is not None and (k in (getattr(strategy_obj, "settings", None) or {}) or k not in eff_rules):
                    eff_rules[k] = hp[k]
        if hasattr(strategy_obj, "custom_hooks") and isinstance(strategy_obj.custom_hooks, dict):
            custom_hooks = dict(strategy_obj.custom_hooks)

    engine_mode = "dual_line_shipping" if eff_rules.get("loading_fleet") else "dual_line"
    if eff_rules.get("lane_release_policy", "immediate") != "immediate" and not eff_rules.get("loading_fleet"):
        raise ValueError("lane_release_policy 仅适用于启用专职车队与装车线的双线出货模式")

    recorder = HookRecorder(engine_mode)
    config, orders, batches, rows = prepare(
        layout,
        params,
        eff_rules,
        topology,
        custom_batch_fn=custom_hooks.get("batch"),
        hook_recorder=recorder,
    )
    config["service_time_variation"] = noise
    algorithms = {
        "fifo-default": "default",
        "palletizing-priority": "palletizing",
        "continuous": "continuous",
        "policy-composite": base_alg_override or "palletizing",
    }
    if strategy in algorithms:
        algorithm = algorithms[strategy]
    elif base_alg_override in ("default", "palletizing", "continuous"):
        algorithm = base_alg_override
    else:
        require(False, f"所选调度策略 {strategy} 不适用双线")

    def solve(plan, rec, *, eval_noise: float | None = None):
        eff_n = noise if eval_noise is None else eval_noise
        cfg = dict(config, service_time_variation=eff_n)
        rng = Random(params.get("seed", 0)) if eff_n else None
        sim = LineSimulation(
            cfg,
            orders,
            layout,
            rng,
            batches=batches,
            algorithm=algorithm,
            spread_by_batch=plan,
            hook_recorder=rec,
            custom_hooks=custom_hooks,
        )
        return sim, sim.run(), rec

    spread = (True,) * len(batches)
    if algorithm == "continuous":
        # Choose spread plan strictly on deterministic model (eval_noise=0.0) so future random realizations never leak into selection
        det_spread = solve(spread, HookRecorder(engine_mode), eval_noise=0.0)
        compact = (False,) * len(batches)
        det_compact = solve(compact, HookRecorder(engine_mode), eval_noise=0.0)
        internal_candidates = [
            {"plan": list(spread), "finished_time": round(det_spread[0].finished_time, 6)},
            {"plan": list(compact), "finished_time": round(det_compact[0].finished_time, 6)},
        ]
        mixed = tuple(
            a["elapsed_seconds"] <= b["elapsed_seconds"]
            for a, b in zip(det_spread[1]["batches"], det_compact[1]["batches"])
        )
        det_cands = [det_spread, det_compact]
        if mixed not in (spread, compact):
            det_mixed = solve(mixed, HookRecorder(engine_mode), eval_noise=0.0)
            internal_candidates.append(
                {"plan": list(mixed), "finished_time": round(det_mixed[0].finished_time, 6)}
            )
            det_cands.append(det_mixed)
        best_det = min(det_cands, key=lambda result: result[0].finished_time)
        chosen_plan = tuple(best_det[0].spread_by_batch)
        if noise:
            # Execute the deterministically selected plan under the actual stochastic realization without peeking
            sim, report, used_rec = solve(chosen_plan, recorder, eval_noise=noise)
            internal_solves = len(internal_candidates) + 1
        else:
            sim, report, used_rec = best_det
            used_rec.hooks["batch"] = recorder.hooks["batch"]
            internal_solves = len(internal_candidates)
    else:
        sim, report, used_rec = solve(spread, recorder)
        internal_candidates = [
            {"plan": list(spread), "finished_time": round(sim.finished_time, 6)}
        ]
        internal_solves = 1
    report.update(
        feed=sim.feed,
        lifts=sim.lifts,
        shelf=sim.shelf,
        algorithm=algorithm,
        spread_by_batch=list(sim.spread_by_batch),
        selected_spread_plan=list(sim.spread_by_batch),
        internal_solves=internal_solves,
        internal_candidates=internal_candidates,
        hook_stats=used_rec.summary(),
    )
    routes = {}
    for i, route in enumerate(topology["routes"]):
        side, robot = route["side_index"], route["robot_index"]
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
    for index, carton in enumerate(sorted(sim.records.values(), key=lambda c: c["entry"])):
        sim.racks[carton["finished_id"]].setdefault("movement_indices", []).append(index)
    return rows, moves, list(sim.racks.values()), vehicles, report
