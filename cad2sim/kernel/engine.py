"""Time reservations for palletizing, serial conveyors and point-to-point AGV transfers."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict, deque
from heapq import heappop, heappush
from itertools import groupby
from random import Random

from cad2sim.core.ir import compute_conveyor_capacities
from cad2sim.core.validator import validate_document
from cad2sim.kernel.router import DirectedRoadRouter
from cad2sim.kernel.topology import check_params, compile_routes, require


class Fleet:
    def __init__(self, layout, topology, cfg, speed_factor, *, dispatch_policy="default", hook_recorder=None):
        self.router = DirectedRoadRouter(layout)
        self.speed = cfg["speed_mps"] * speed_factor
        self.dock = cfg["dock_seconds"]
        self.dispatch_policy = str(dispatch_policy or "default")
        self.hook_recorder = hook_recorder
        homes = self.router.home_nodes or [topology["origin"]]
        self.vehicles = [
            dict(id=f"AGV-{i + 1}", home=homes[i % len(homes)], trips=[]) for i in range(cfg["count"])
        ]

    def book(self, request, start, end, boxes, mission):
        # Dispatches are reserved in request order. Empty repositioning also occupies a vehicle.
        def available(vehicle):
            last = vehicle["trips"][-1] if vehicle["trips"] else None
            return last["end"] if last else 0, last["loaded"][-1] if last else vehicle["home"]

        default_vehicle = min(self.vehicles, key=lambda v: available(v)[0])
        if self.dispatch_policy == "nearest_reachable":
            vehicle = min(
                self.vehicles,
                key=lambda v: (
                    max(available(v)[0], request) > request,
                    self.router.distance_m(available(v)[1], start),
                    available(v)[0],
                    v["id"],
                ),
            )
            reason = "nearest_reachable"
        elif self.dispatch_policy == "earliest_completion":
            def _est_end(v):
                free, loc = available(v)
                _, app_m = self.router.route(loc, start)
                _, load_m = self.router.route(start, end)
                return (max(free, request) + (app_m + load_m) / self.speed + 2 * self.dock, v["id"])
            vehicle = min(self.vehicles, key=_est_end)
            reason = "earliest_completion"
        else:
            vehicle = default_vehicle
            reason = "default"
        if self.hook_recorder is not None and len(self.vehicles) > 1:
            self.hook_recorder.record(
                "agv_dispatch",
                time_s=request,
                default_choice=default_vehicle["id"],
                chosen=vehicle["id"],
                reason=reason,
                feasible_count=len(self.vehicles),
            )
        free, location = available(vehicle)
        empty, approach_m = self.router.route(location, start)
        loaded, loaded_m = self.router.route(start, end)
        depart = max(free, request)
        pickup = depart + approach_m / self.speed + self.dock
        drop = pickup + loaded_m / self.speed + self.dock
        vehicle["trips"].append(
            dict(
                start=depart,
                request=request,
                pickup=pickup,
                end=drop,
                empty=empty,
                loaded=loaded,
                dock=self.dock,
                boxes=boxes,
                mission=mission,
            )
        )
        return vehicle["trips"][-1]


def _orders(demand, strategy, batch_size, topology, *, hook_recorder=None):
    from cad2sim.plugins.strategies.policies import StrategyViolationError, verify_order_permutation

    rows = [o for o in demand.get("orders", []) if o.get("flow", "pick") == "pick"]
    if not rows:
        n = demand["target_pick_boxes"]
        rows = [
            dict(order_id=f"计划-{i // batch_size + 1}", sku="未分品项", boxes=min(n - i, batch_size))
            for i in range(0, n, batch_size)
        ]
    default_order = sorted(rows, key=lambda o: (o.get("release_minute", 0), o.get("order_id", "")))
    try:
        ranked = strategy.rank_orders([dict(r) for r in rows], {"routes": list(topology["routes"])})
    except StrategyViolationError:
        raise
    except Exception as exc:
        raise StrategyViolationError(f"rank_orders 执行异常: {exc}") from exc
    ranked = verify_order_permutation(rows, ranked)
    final_rows = sorted(ranked, key=lambda o: o.get("release_minute", 0))
    if hook_recorder is not None and len(rows) > 1:
        hook_recorder.record(
            "admission",
            time_s=0.0,
            default_choice=[r["order_id"] for r in default_order],
            chosen=[r["order_id"] for r in final_rows],
            reason=f"rank_orders:{strategy.manifest.id}",
            feasible_count=len(rows),
        )
    return final_rows


def _loads(rows, physical, demand, parallel=1):
    """Round-robin a pallet's SKU among a bounded window of open orders."""

    def group(item):
        row = item[1]
        return row["sku"], row.get("release_minute", 0) * 60

    for (sku, release), lines in groupby(enumerate(rows), key=group):
        capacity = (
            demand.get("sku_profiles", {}).get(sku, {}).get("pallet_boxes", physical["source_pallet_boxes"])
        )
        require(type(capacity) is int and capacity > 0, "SKU 整板规格必须为正整数")
        pending = deque((i, o["boxes"]) for i, o in lines)
        active = deque()
        batch = []
        while pending or active:
            while pending and len(active) < parallel:
                active.append(pending.popleft())
            i, left = active.popleft()
            batch.append(i)
            if left > 1:
                active.append((i, left - 1))
            if len(batch) == capacity:
                yield release, batch
                batch = []
        if batch:
            yield release, batch


def _schedule_line(rows, topology, params, fleet, caps, factor, strategy, shift):
    """Reserve branch positions until robot pickup. Service is shared across a robot's racks."""
    phy, equip = params["physical"], params["equipment"]
    speed = phy["conveyor_speed_mps"]
    pitch = phy["item_pitch_m"] / speed
    depal_s = 60 / (equip["depalletizer_bpm"] * factor)
    pal_s = 60 / (equip["palletizer_bpm"] * factor)
    swap = equip.get("empty_pallet_swap_s", 0)
    routes = topology["routes"]
    docks = topology["docks"]
    feed = defaultdict(list)
    pals = {}
    for i, r in enumerate(routes):
        feed[r["depal"]].append(i)
        r["travel"] = r["length_m"] / speed
        r["branch_s"] = caps[r["branch"]]["length_m"] / speed
        pals[r["pal"]] = dict(id=r["pal"], busy_until=0, active_sku=None, queue_boxes=0)
    slots = {d: [0] * min(len(docks[d]), equip.get("depalletizer_pick_positions", 1)) for d in feed}
    next_box = defaultdict(float)
    free_rack = defaultdict(float)
    buffers = {i: [] for i in range(len(routes))}
    pending = []
    window = len(pals) if getattr(strategy, "interleave", False) else 1
    loads = iter(_loads(rows, phy, params["demand"], window))

    def replenish(d, slot, now):
        load = next(loads, None)
        if load is None or now >= shift:
            return
        release, batch = load
        heappush(pending, (max(now, release), d, slot, batch, -1))

    for slot in range(max(map(len, slots.values()))):
        for d in feed:
            if slot < len(slots[d]):
                replenish(d, slot, 0)
    assignments = {}
    remains = defaultdict(int)
    for row in rows:
        remains[row["order_id"]] += row["boxes"]
    occupied = set()
    pallet_moves = defaultdict(list)

    pickups = []
    def finish_pickup(pal, rack, qty, end, order, batch_moves):
        delivered = cleared = end
        if params["agv"].get("enable_finished_pickup", True):
            pickup = fleet.book(end, docks[pal][rack], topology["destination"], qty, "finished")
            cleared, delivered = pickup["pickup"], pickup["end"]
        for movement in batch_moves:
            movement[7] = delivered
        free_rack[pal, rack] = cleared + swap
        racks.append(dict(pal=pal, rack=rack, boxes=qty, end=cleared, order=order))

    def close(order):
        pal, rack, qty, end = assignments.pop(order)
        occupied.remove((pal, rack))
        free_rack[pal, rack] = float("inf")
        heappush(pickups, (end, pal, rack, qty, order, pallet_moves.pop(order)))

    movements = []
    racks = []
    while pending or pickups:
        if pickups and (not pending or pickups[0][0] <= pending[0][0]):
            end, pal, rack, qty, order, batch_moves = heappop(pickups)
            finish_pickup(pal, rack, qty, end, order, batch_moves)
            continue
        time, d, slot, batch, index = heappop(pending)
        if time > shift:
            continue
        if index < 0:
            drop = fleet.book(time, topology["origin"], docks[d][slot], len(batch), "supply")["end"]
            heappush(pending, (drop, d, slot, batch, 0))
            continue
        line = batch[index]
        row = rows[line]
        order = row["order_id"]
        earliest = max(time, next_box[d])
        # A full/partial pallet belongs to one order at one rack. Reuse when the order resumes.
        candidates = []
        for i in feed[d]:
            r = routes[i]
            pal = r["pal"]
            if order in assignments and assignments[order][0] != pal:
                continue
            if order in assignments:
                rack = assignments[order][1]
            else:
                limit = min(len(docks.get(pal, [0])), equip.get("order_slots_per_palletizer", 2))
                idle = [n for n in range(limit) if (pal, n) not in occupied]
                if not idle:
                    continue
                rack = min(idle, key=lambda n: free_rack[pal, n])
            # Reserve no more than the physical branch capacity. Main-line motion never stops.
            ready = earliest + depal_s
            q = buffers[i]
            capacity = caps[r["branch"]]["capacity_items"]
            if len(q) >= capacity:
                ready = max(ready, q[-capacity] - r["travel"] + r["branch_s"])
            start = max(ready + r["travel"], pals[pal]["busy_until"], free_rack[pal, rack])
            candidates.append((start, ready, i, pal, rack))
        if not candidates:
            # Interleaved orders may outnumber physical racks. Close a partial pallet before admitting another.
            choices = {routes[i]["pal"] for i in feed[d]}
            prior = (
                order if order in assignments else next(k for k, v in assignments.items() if v[0] in choices)
            )
            close(prior)
            heappush(pending, (time, d, slot, batch, index))
            continue
        if all(c[0] == float("inf") for c in candidates):
            heappush(pending, (pickups[0][0], d, slot, batch, index))
            continue
        candidates = [c for c in candidates if c[0] != float("inf")]
        if order not in assignments and len(candidates) > 1:
            from cad2sim.plugins.strategies.policies import StrategyViolationError

            states = []
            for t, _, _, pid, _ in candidates:
                state = dict(pals[pid])
                state["queue_boxes"] = max(0, round((t - time) / pal_s))
                states.append(state)
            valid_pids = {s["id"] for s in states}
            default_pid = min(states, key=lambda s: (s["queue_boxes"], s["id"]))["id"]
            try:
                chosen = strategy.choose_palletizer(row["sku"], states, {"t": time})
            except Exception as exc:
                raise StrategyViolationError(f"choose_palletizer 执行异常: {exc}") from exc
            if chosen not in valid_pids:
                raise StrategyViolationError(f"choose_palletizer 返回非法设备编号: {chosen!r}")
            if getattr(fleet, "hook_recorder", None) is not None:
                fleet.hook_recorder.record(
                    "palletizer",
                    time_s=time,
                    default_choice=default_pid,
                    chosen=chosen,
                    reason=f"choose_palletizer:{strategy.manifest.id}",
                    feasible_count=len(states),
                )
            candidates = [c for c in candidates if c[3] == chosen]
        start, release, i, pal, rack = min(candidates)
        if release - depal_s > time + 1e-8:
            heappush(pending, (release - depal_s, d, slot, batch, index))
            continue
        if release > shift:
            continue
        if order not in assignments:
            assignments[order] = [pal, rack, 0, 0]
            occupied.add((pal, rack))
        finish = start + pal_s
        pals[pal].update(busy_until=finish, active_sku=row["sku"])
        buffers[i].append(start)
        assignments[order][2] += 1
        assignments[order][3] = finish
        remains[order] -= 1
        # entry, pick, packed, route, order line, feed, rack, delivery (None until handover)
        movement = [release, start, finish, i, line, slot, rack, None]
        movements.append(movement)
        pallet_moves[order].append(movement)
        if not remains[order] or assignments[order][2] >= phy["finished_pallet_boxes"]:
            close(order)
        next_box[d] = release + max(0, pitch - depal_s)
        if index + 1 < len(batch):
            heappush(pending, (release, d, slot, batch, index + 1))
        else:
            replenish(d, slot, release)
    for order, (pal, rack, qty, end) in assignments.items():
        racks.append(dict(pal=pal, rack=rack, boxes=qty, end=max(shift, end), order=order, unfinished=True))
    return movements, racks, depal_s, pal_s


def run_simulation(
    layout, process, params, strategy, profile_name="baseline", service_noise=0.0, max_frames=200
):
    for kind, doc in (("layout", layout), ("process", process), ("params", params)):
        issues = validate_document(kind, doc)
        if issues:
            raise ValueError(f"{kind}.{issues[0].path} {issues[0].message}")
    from cad2sim.quality.geometry import check_layout, check_native

    geometry = check_layout(layout)
    topology = compile_routes(layout, process, params, defer_dispatch=True)
    mode = topology["mode"]
    check_params(mode, params)
    shift = params["shift_hours"] * 3600
    seed = params.get("seed", 0)
    factor = Random(seed).triangular(1 - service_noise, 1 + service_noise, 1) if service_noise else 1
    phy = params["physical"]
    from cad2sim.plugins.strategies.policies import HookRecorder, check_rule_hook_support

    rules = process.get("rules", {})
    ok_rule, unsup_msg = check_rule_hook_support(process)
    if not ok_rule:
        raise ValueError(unsup_msg)
    if hasattr(strategy, "check_support"):
        ok_strat, strat_msg = strategy.check_support(layout, process, params)
        if not ok_strat:
            raise ValueError(strat_msg)
    dual = rules.get("scheduler") == "dual_line"
    non_dual_rec = None if dual else HookRecorder(mode)
    if not dual:
        if strategy.manifest.id == "continuous":
            raise ValueError("拆垛连续优先仅适用于双线调度")
        rows = _orders(
            params["demand"],
            strategy,
            phy.get("finished_pallet_boxes", params["demand"].get("target_pick_boxes")),
            topology,
            hook_recorder=non_dual_rec,
        )
    caps = compute_conveyor_capacities(layout, phy["item_pitch_m"]) if mode != "agv" else {}
    agv_pol = rules.get("agv_dispatch_policy") or (
        strategy.get_hook_policies().get("agv_dispatch_policy", "default")
        if hasattr(strategy, "get_hook_policies")
        else "default"
    )
    fleet = (
        None
        if mode == "conveyor" or dual
        else Fleet(layout, topology, params["agv"], factor, dispatch_policy=agv_pol, hook_recorder=non_dual_rec)
    )
    moves, racks = [], []
    depal_s = pal_s = 0
    dispatch = {}
    if dual:
        from cad2sim.kernel.dispatch import schedule

        rows, moves, racks, vehicles, dispatch = schedule(
            layout, params, rules, topology, strategy.manifest.id, service_noise, strategy_obj=strategy
        )
        depal_s = 60 / params["equipment"]["depalletizer_bpm"]
        pal_s = 60 / params["equipment"]["palletizer_bpm"]
    elif mode == "palletizing":
        moves, racks, depal_s, pal_s = _schedule_line(
            rows, topology, params, fleet, caps, factor, strategy, shift
        )
    elif mode == "conveyor":
        from cad2sim.kernel.operations import schedule_paths

        moves = schedule_paths(rows, topology["routes"], phy, layout["unit_m"], shift, factor)
    else:
        for release, batch in _loads(rows, phy, params["demand"]):
            trip = fleet.book(release, topology["origin"], topology["destination"], len(batch), "transfer")
            if trip["pickup"] <= shift:
                moves.extend(
                    [trip["pickup"], trip["end"], trip["end"], -1, i, 0, 0, trip["end"]] for i in batch
                )
            if all(v["trips"] and v["trips"][-1]["end"] > shift for v in fleet.vehicles):
                break
    target = sum(o["boxes"] for o in rows)
    moves.sort(key=lambda m: m[0])
    released = [m[0] for m in moves]
    done = sorted(m[7] for m in moves if m[7] is not None)
    last_delivery = done[-1] if done else 0
    if dispatch.get("shipping"):
        last_delivery = max(last_delivery, dispatch["shipping"]["completed_s"])
    duration = min(last_delivery, shift) if len(done) == target and last_delivery else shift
    delivered = bisect_right(done, duration)
    if not dual:
        vehicles = fleet.vehicles if fleet else []
    admitted = bisect_right(released, shift)
    if dual:
        require(
            delivered == dispatch["finished_boxes_in_window"] and len(done) == target, "调度交接与回放不一致"
        )
    tracker = {}
    for row in rows:
        tracker.setdefault(
            row["order_id"],
            dict(
                order_id=row["order_id"],
                sku=row["sku"],
                boxes=0,
                delivered=0,
                start_s=None,
                end_s=None,
                palletizer="",
            ),
        )
        item = tracker[row["order_id"]]
        item["boxes"] += row["boxes"]
        if item["sku"] != row["sku"]:
            item["sku"] = "混合"
    for entry, _, _, i, line, _, _, finish, *_ in moves:
        item = tracker[rows[line]["order_id"]]
        if item["start_s"] is None:
            item["start_s"] = round(entry, 3)
        if i >= 0:
            item["palletizer"] = topology["routes"][i].get("pal", "")
        if dual:
            item["full_end_s"] = max(item.get("full_end_s", 0), finish)
        if finish is not None and finish <= shift:
            item["delivered"] += 1
            item["end_s"] = max(item["end_s"] or 0, finish)
    completed = []
    for item in tracker.values():
        if item["delivered"] < item["boxes"]:
            item["end_s"] = None
        else:
            completed.append(item["end_s"])
    completed.sort()
    frames = []
    for j in range(max_frames + 1):
        t = duration * j / max_frames if j < max_frames else duration
        n = bisect_right(released, t)
        m = bisect_right(done, t)
        frames.append(
            dict(
                t=t,
                delivered=m,
                remaining=target - n,
                in_transit=n - m,
                completed_orders=bisect_right(completed, t),
            )
        )

    def utilization(busy, n):
        return round(busy / (duration * n), 5) if n and duration else 0

    busy = sum(max(0, min(trip["end"], duration) - trip["start"]) for v in vehicles for trip in v["trips"])
    counts = lambda k: sum(s["kind"] == k for s in layout["stations"])
    util = dict(
        agv=utilization(busy, len(vehicles)),
        depalletizer=utilization(depal_s * len(moves), counts("depalletizer")),
        palletizer=utilization(sum(max(0, min(m[2], duration) - m[1]) for m in moves), counts("palletizer")),
    )
    if dual:
        u = dispatch["utilization_in_window"]
        util = dict(
            agv=u["agv_fleet"],
            depalletizer=sum(u["depalletizers"]) / len(u["depalletizers"]),
            palletizer=sum(u["robots"]) / len(u["robots"]),
        )
    kpis = dict(
        delivered_boxes=delivered,
        packed_boxes=sum(m[2] <= shift for m in moves) if mode == "palletizing" else 0,
        target_boxes=target,
        remaining_boxes=target - admitted,
        in_transit_boxes=admitted - delivered,
        completed_orders=len(completed),
        total_orders=len(tracker),
        completion_pct=round(100 * delivered / target, 2) if target else None,
        throughput_bph=round(3600 * delivered / duration, 1),
        bottleneck=max(util, key=util.get) if max(util.values()) else mode,
        conservation_ok=sum(it["delivered"] for it in tracker.values()) == delivered,
        **{k + "_utilization": v for k, v in util.items()},
    )
    trace = dict(
        version="2.0",
        profile=profile_name,
        strategy=strategy.manifest.id,
        seed=seed,
        shift_s=shift,
        duration_s=duration,
        replay_s=max(duration, last_delivery, dispatch["all_orders_finish_seconds"]) if dual else duration,
        dispatch=dispatch,
        hook_stats=dispatch.get("hook_stats") if dual else (non_dual_rec.summary() if non_dual_rec else {}),
        kpis=kpis,
        conveyor_capacities=caps,
        frames=frames,
        item_traces=tracker,
        topology=topology,
        movements=moves,
        lines=rows,
        vehicles=vehicles,
        racks=racks,
        depal_s=depal_s,
        pal_s=pal_s,
    )
    trace["geometry_check"] = {**geometry, **check_native(layout, process, params, trace)}
    return trace
