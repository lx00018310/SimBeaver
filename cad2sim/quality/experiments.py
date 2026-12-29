"""Independent simulation diagnosis, interval-union bottleneck accounting, and experiment audits (PLAN-5 P3)."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from cad2sim.quality.audit import audit_trace
from cad2sim.quality.checks import _make_check, summarize_checks
from cad2sim.quality.events import extract_events_from_native_trace


def union_interval_seconds(intervals: list[tuple[float, float]]) -> float:
    """Compute exact union duration of possibly overlapping [start, end] intervals (never double-counts parallel waits)."""
    cleaned = sorted((float(a), float(b)) for a, b in intervals if b > a)
    if not cleaned:
        return 0.0
    total = 0.0
    cur_s, cur_e = cleaned[0]
    for s, e in cleaned[1:]:
        if s <= cur_e + 1e-9:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return round(total, 6)


def make_metric(
    metric_id: str,
    value: float | int | bool | None,
    *,
    unit: str,
    direction: str = "info",
    time_window: str,
    denominator: str | float | None = None,
    source_ref: str,
    evidence_coverage: str = "full",
    missing_reason: str | None = None,
) -> dict[str, Any]:
    if value is None and evidence_coverage == "full":
        evidence_coverage = "unverified"
    return {
        "metric_id": metric_id,
        "value": value,
        "unit": unit,
        "direction": direction,
        "time_window": time_window,
        "denominator": denominator,
        "source_ref": source_ref,
        "evidence_coverage": evidence_coverage,
        "missing_reason": missing_reason,
    }


def _recompute_vehicle_metrics(
    vehicles: list[dict[str, Any]], shift_s: float, clear_s: float
) -> dict[str, Any]:
    by_fleet: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in vehicles:
        by_fleet[str(v.get("fleet") or "default")].append(v)

    fleet_summary: dict[str, Any] = {}
    all_deadhead = 0.0
    all_loaded = 0.0
    all_dock = 0.0
    all_pick_wait = 0.0
    all_drop_wait = 0.0
    all_busy_shift = 0.0
    all_busy_total = 0.0
    port_waits: dict[str, list[tuple[float, float]]] = defaultdict(list)
    total_trips = 0

    for fname, group in sorted(by_fleet.items()):
        f_deadhead = 0.0
        f_loaded = 0.0
        f_dock = 0.0
        f_pick_wait = 0.0
        f_drop_wait = 0.0
        f_busy_shift = 0.0
        f_busy_total = 0.0
        f_trips = 0
        missions = Counter()
        for v in group:
            for trip in v.get("trips", []):
                f_trips += 1
                total_trips += 1
                st = float(trip["start"])
                pk = float(trip["pickup"])
                en = float(trip["end"])
                dock_p = float(trip.get("dock", 0.0))
                dock_d = float(trip.get("drop_dock", dock_p))
                pw = float(trip.get("pick_wait", 0.0))
                dw = float(trip.get("drop_wait", 0.0))
                dead_s = max(0.0, (pk - st) - dock_p)
                load_s = max(0.0, (en - pk) - dock_d)
                tot_s = max(0.0, en - st)
                in_s = max(0.0, min(en, shift_s) - st) if st < shift_s else 0.0

                f_deadhead += dead_s
                f_loaded += load_s
                f_dock += max(0.0, dock_p - pw) + max(0.0, dock_d - dw)
                f_pick_wait += pw
                f_drop_wait += dw
                f_busy_total += tot_s
                f_busy_shift += in_s
                missions[str(trip.get("mission", "unknown"))] += 1
                if pw > 1e-6 and trip.get("loaded"):
                    p_node = trip["loaded"][0]
                    port_waits[p_node].append((pk - dock_p, pk - dock_p + pw))
                if dw > 1e-6 and trip.get("loaded"):
                    d_node = trip["loaded"][-1]
                    port_waits[d_node].append((en - dock_d, en - dock_d + dw))

        all_deadhead += f_deadhead
        all_loaded += f_loaded
        all_dock += f_dock
        all_pick_wait += f_pick_wait
        all_drop_wait += f_drop_wait
        all_busy_shift += f_busy_shift
        all_busy_total += f_busy_total
        n = len(group)
        fleet_summary[fname] = {
            "count": n,
            "trips": f_trips,
            "missions": dict(missions),
            "deadhead_s": round(f_deadhead, 3),
            "loaded_s": round(f_loaded, 3),
            "dock_service_s": round(f_dock, 3),
            "port_pick_wait_s": round(f_pick_wait, 3),
            "port_drop_wait_s": round(f_drop_wait, 3),
            "deadhead_ratio": round(f_deadhead / f_busy_total, 4) if f_busy_total > 0 else None,
            "utilization_in_shift": round(f_busy_shift / (n * shift_s), 4) if n and shift_s > 0 else None,
            "utilization_total": round(f_busy_total / (n * clear_s), 4) if n and clear_s > 0 else None,
        }

    port_queue_union = {
        node: union_interval_seconds(iv) for node, iv in sorted(port_waits.items())
    }
    n_all = len(vehicles)
    return {
        "fleets": fleet_summary,
        "total_vehicles": n_all,
        "total_trips": total_trips,
        "deadhead_s": round(all_deadhead, 3),
        "loaded_s": round(all_loaded, 3),
        "dock_service_s": round(all_dock, 3),
        "port_pick_wait_s": round(all_pick_wait, 3),
        "port_drop_wait_s": round(all_drop_wait, 3),
        "port_queue_union_s": port_queue_union,
        "deadhead_ratio": round(all_deadhead / all_busy_total, 4) if all_busy_total > 0 else None,
        "utilization_in_shift": round(all_busy_shift / (n_all * shift_s), 4) if n_all and shift_s > 0 else None,
        "utilization_total": round(all_busy_total / (n_all * clear_s), 4) if n_all and clear_s > 0 else None,
    }


def diagnose_trace(trace: dict[str, Any], *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Independent read-only diagnosis from raw trace events, movements, trips, and per-truck records.

    Never treats highest utilization directly as the bottleneck; computes interval unions for parallel
    waits, separates pick vs full-plant shipping metrics, computes theoretical lower bounds vs realized
    throughput, and emits falsifiable findings paired with controlled experiments.
    """
    snap = snapshot or trace.get("snapshot") or {}
    run_id = str(trace.get("run_id") or "unsaved-trace")
    source_ref = f"run:{run_id}"
    shift_s = float(trace.get("shift_s") or 0.0)
    shift_h = shift_s / 3600.0 if shift_s > 0 else 0.0
    duration_s = float(trace.get("duration_s") or 0.0)
    replay_s = float(trace.get("replay_s") or duration_s)
    movements = trace.get("movements") or []
    lines = trace.get("lines") or []
    vehicles = trace.get("vehicles") or []
    dispatch = trace.get("dispatch") or {}
    shipping = dispatch.get("shipping") or None
    mode = (trace.get("topology") or {}).get("mode", "unknown")

    # 1. Recompute exact box/pallet/truck completion milestones from raw records
    pick_target_boxes = sum(int(row.get("boxes", 0)) for row in lines)
    done_times = sorted(float(m[7]) for m in movements if len(m) > 7 and m[7] is not None)
    pick_in_shift_boxes = sum(1 for t in done_times if t <= shift_s + 1e-9)
    pick_last_handover_s = max(done_times) if done_times else None
    all_trip_ends = [float(j["end"]) for v in vehicles for j in v.get("trips", [])]

    # Per-order wait (release -> first box entry) using union intervals for concurrent waiting
    order_release: dict[str, float] = {}
    order_first_entry: dict[str, float] = {}
    order_last_done: dict[str, float] = {}
    order_boxes: Counter[str] = Counter()
    order_done_in_shift: Counter[str] = Counter()
    for row in lines:
        oid = str(row["order_id"])
        order_release[oid] = min(order_release.get(oid, float("inf")), float(row.get("release_minute", 0.0)) * 60.0)
        order_boxes[oid] += int(row.get("boxes", 0))
    for m in movements:
        li = int(m[4])
        if 0 <= li < len(lines):
            oid = str(lines[li]["order_id"])
            et = float(m[0])
            if oid not in order_first_entry or et < order_first_entry[oid]:
                order_first_entry[oid] = et
            if len(m) > 7 and m[7] is not None:
                dt = float(m[7])
                if oid not in order_last_done or dt > order_last_done[oid]:
                    order_last_done[oid] = dt
                if dt <= shift_s + 1e-9:
                    order_done_in_shift[oid] += 1

    order_wait_intervals: list[tuple[float, float]] = []
    order_waits_s: dict[str, float] = {}
    for oid, rel_s in order_release.items():
        if oid in order_first_entry:
            w = max(0.0, order_first_entry[oid] - rel_s)
            order_waits_s[oid] = round(w, 3)
            if w > 1e-6:
                order_wait_intervals.append((rel_s, order_first_entry[oid]))
    order_wait_union_s = union_interval_seconds(order_wait_intervals)

    # 2. Shipping / per-truck dual-path synchronization & loading lane accounting
    truck_drilldown: list[dict[str, Any]] = []
    lane_drilldown: list[dict[str, Any]] = []
    last_pallet_handover_s = pick_last_handover_s
    last_truck_complete_s = max(order_last_done.values()) if order_last_done else None
    system_clear_s = max(
        [t for t in [replay_s, pick_last_handover_s, *all_trip_ends] if t is not None],
        default=duration_s,
    )
    if dispatch.get("all_orders_finish_seconds") is not None:
        system_clear_s = max(system_clear_s, float(dispatch["all_orders_finish_seconds"]))

    in_shift_handover_boxes = pick_in_shift_boxes
    in_shift_complete_truck_boxes = sum(
        qty for oid, qty in order_boxes.items() if order_done_in_shift[oid] >= qty
    )
    in_shift_partial_truck_boxes = max(0, in_shift_handover_boxes - in_shift_complete_truck_boxes)
    total_plant_boxes = pick_target_boxes
    trucks_completed_in_shift = sum(
        1 for oid, qty in order_boxes.items() if order_done_in_shift[oid] >= qty
    )
    total_trucks = len(order_boxes)

    if shipping:
        trucks_raw = shipping.get("trucks") or []
        total_trucks = len(trucks_raw)
        total_plant_boxes = sum(int(r["target"]) for r in trucks_raw)
        # Recompute direct & pick delivery trips per truck directly from vehicles
        trips_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
        all_delivery_trips: list[dict[str, Any]] = []
        for v in vehicles:
            for j in v.get("trips", []):
                if j.get("mission") in ("direct", "wip_to_loading"):
                    all_delivery_trips.append(j)
                    oid = j.get("order_id")
                    if oid is not None:
                        trips_by_order[str(oid)].append(j)

        if all_delivery_trips:
            last_pallet_handover_s = max(float(j["end"]) for j in all_delivery_trips)
            in_shift_handover_boxes = sum(
                int(j.get("boxes", 0)) for j in all_delivery_trips if float(j["end"]) <= shift_s + 1e-9
            )
        if trucks_raw:
            last_truck_complete_s = max(float(r["end"]) for r in trucks_raw)
            trucks_completed_in_shift = sum(1 for r in trucks_raw if float(r["end"]) <= shift_s + 1e-9)
            in_shift_complete_truck_boxes = sum(
                int(r["target"]) for r in trucks_raw if float(r["end"]) <= shift_s + 1e-9
            )
            in_shift_partial_truck_boxes = max(0, in_shift_handover_boxes - in_shift_complete_truck_boxes)

        lane_occ_intervals: dict[int, list[tuple[float, float]]] = defaultdict(list)
        lane_work_intervals: dict[int, list[tuple[float, float]]] = defaultdict(list)
        lane_trucks: dict[int, list[dict[str, Any]]] = defaultdict(list)

        for r in trucks_raw:
            oid = str(r["order_id"])
            lane = int(r["lane"])
            t_start = float(r["start"])
            t_end = float(r["end"])
            occ_s = max(0.0, t_end - t_start)
            o_trips = trips_by_order.get(oid, [])
            direct_ends = [float(j["end"]) for j in o_trips if j["mission"] == "direct"]
            pick_ends = [float(j["end"]) for j in o_trips if j["mission"] == "wip_to_loading"]
            direct_last = max(direct_ends) if direct_ends else None
            pick_last = max(pick_ends) if pick_ends else None
            if direct_last is not None and pick_last is not None:
                sync_gap_s: float | None = round(pick_last - direct_last, 3)
                gating = "pick" if sync_gap_s > 1e-3 else ("direct" if sync_gap_s < -1e-3 else "balanced")
            elif direct_last is not None:
                sync_gap_s = None
                gating = "direct_only"
            elif pick_last is not None:
                sync_gap_s = None
                gating = "pick_only"
            else:
                sync_gap_s = None
                gating = "unverified"

            dock_ivs = [
                (
                    max(t_start, float(j["end"]) - float(j.get("drop_dock", j.get("dock", 0.0)))),
                    float(j["end"]),
                )
                for j in o_trips
            ]
            active_dock_s = union_interval_seconds(dock_ivs)
            idle_hold_s = max(0.0, round(occ_s - active_dock_s, 3))
            lane_occ_intervals[lane].append((t_start, t_end))
            lane_work_intervals[lane].extend(dock_ivs)

            rec = {
                "order_id": oid,
                "batch": int(r["batch"]),
                "lane": lane,
                "target_boxes": int(r["target"]),
                "direct_boxes": int(r["direct"]),
                "pick_boxes": int(r["pick"]),
                "pallets": int(r["pallets"]),
                "start_s": round(t_start, 3),
                "end_s": round(t_end, 3),
                "lane_occupancy_s": round(occ_s, 3),
                "active_dock_s": active_dock_s,
                "lane_idle_hold_s": idle_hold_s,
                "direct_last_s": round(direct_last, 3) if direct_last is not None else None,
                "pick_last_s": round(pick_last, 3) if pick_last is not None else None,
                "sync_gap_s": sync_gap_s,
                "gating_path": gating,
                "within_shift": t_end <= shift_s + 1e-9,
            }
            truck_drilldown.append(rec)
            lane_trucks[lane].append(rec)

        lane_count = len(dispatch.get("loading_dock_boxes") or []) or (max(lane_trucks, default=-1) + 1)
        for lane in range(lane_count):
            lt = lane_trucks.get(lane, [])
            occ_u = union_interval_seconds(lane_occ_intervals.get(lane, []))
            work_u = union_interval_seconds(lane_work_intervals.get(lane, []))
            in_shift_occ = union_interval_seconds(
                [(max(0.0, a), min(shift_s, b)) for a, b in lane_occ_intervals.get(lane, []) if a < shift_s]
            )
            lane_drilldown.append(
                {
                    "lane": lane,
                    "lane_label": f"L{lane + 1}",
                    "trucks": len(lt),
                    "direct_boxes": sum(x["direct_boxes"] for x in lt),
                    "pick_boxes": sum(x["pick_boxes"] for x in lt),
                    "pallets": sum(x["pallets"] for x in lt),
                    "occupancy_union_s": occ_u,
                    "active_dock_union_s": work_u,
                    "idle_hold_s": round(max(0.0, occ_u - work_u), 3),
                    "idle_hold_ratio": round(max(0.0, occ_u - work_u) / occ_u, 4) if occ_u > 0 else None,
                    "occupancy_in_shift_ratio": round(in_shift_occ / shift_s, 4) if shift_s > 0 else None,
                }
            )

    # 3. Vehicle & fleet accounting
    agv_diag = _recompute_vehicle_metrics(vehicles, shift_s, system_clear_s)

    # 4. Depalletizer, palletizer, buffer & conveyor breakdown
    depal_states = dispatch.get("depalletizer_state_seconds") or []
    depal_blocked_s = [float(x) for x in (dispatch.get("outfeed_blocked_seconds") or [])]
    depal_starved_s = [
        round(
            sum(
                float(st.get(k, 0.0))
                for k in ("waiting_supply", "waiting_return", "waiting_sku_drain", "waiting_task")
            ),
            3,
        )
        for st in depal_states
    ]
    robot_rack_wait = [float(x) for x in (dispatch.get("robot_rack_agv_wait_seconds") or [])]
    sku_runs = list(dispatch.get("sku_runs") or [])

    # 5. Batch drilldown & capacity lower bounds vs theoretical ceilings
    batches_raw = dispatch.get("batches") or []
    batch_drilldown: list[dict[str, Any]] = []
    for b in batches_raw:
        wh = float(b.get("window_hours", 0.0))
        ws_sec = wh * 3600.0
        elapsed = float(b.get("elapsed_seconds", 0.0))
        pick_b = int(b.get("pick_boxes", 0))
        tot_b = int(b.get("total_boxes", pick_b))
        batch_drilldown.append(
            {
                "batch": int(b["batch"]),
                "vehicles": int(b.get("vehicles", 0)),
                "orders": int(b.get("orders", 0)),
                "total_boxes": tot_b,
                "pick_boxes": pick_b,
                "loaded_pallets": b.get("loaded_pallets"),
                "outbound_pallets": b.get("outbound_pallets"),
                "window_hours": wh,
                "start_s": float(b.get("start_seconds", 0.0)),
                "finish_s": float(b.get("finish_seconds", 0.0)),
                "elapsed_s": elapsed,
                "within_window": bool(b.get("within_window")),
                "overtime_s": round(max(0.0, elapsed - ws_sec), 3),
                "required_pick_bph": round(pick_b / wh, 2) if wh > 0 else None,
                "required_total_bph": round(tot_b / wh, 2) if wh > 0 else None,
                "realized_pick_bph": round(pick_b / (elapsed / 3600.0), 2) if elapsed > 0 else None,
            }
        )

    # Theoretical equipment ceilings from snapshot params/layout
    params = snap.get("params") or {}
    layout = snap.get("layout") or {}
    equip = params.get("equipment") or {}
    stations = layout.get("stations") or []
    n_depals = sum(1 for s in stations if s.get("kind") == "depalletizer")
    n_pals = sum(1 for s in stations if s.get("kind") == "palletizer")
    rules = (snap.get("process") or {}).get("rules") or {}
    station_bpm = rules.get("station_bpm") or {}
    depal_theo_bph = (
        round(
            sum(
                float(station_bpm.get(s["id"], equip.get("depalletizer_bpm", 0.0))) * 60.0
                for s in stations
                if s.get("kind") == "depalletizer"
            ),
            2,
        )
        if n_depals and equip.get("depalletizer_bpm")
        else None
    )
    pal_theo_bph = (
        round(
            sum(
                float(station_bpm.get(s["id"], equip.get("palletizer_bpm", 0.0))) * 60.0
                for s in stations
                if s.get("kind") == "palletizer"
            ),
            2,
        )
        if n_pals and equip.get("palletizer_bpm")
        else None
    )

    busiest_batch = max(batch_drilldown, key=lambda x: x["required_pick_bph"] or 0.0) if batch_drilldown else None
    lane_count_eff = len(lane_drilldown)
    busiest_lane_pph = None
    if shipping and shipping.get("peak_lane_pph") is not None:
        busiest_lane_pph = round(float(shipping["peak_lane_pph"]), 2)
    elif lane_drilldown and shift_h > 0:
        busiest_lane_pph = round(max(x["pallets"] for x in lane_drilldown) / shift_h, 2)

    capacity_analysis = {
        "note": "必要需求下限（需求/窗口）不等于可实现产能；需与设备理论上限和离散仿真实际吞吐对照分析。",
        "overall_required_pick_bph": round(pick_target_boxes / shift_h, 2) if shift_h > 0 else None,
        "overall_required_total_bph": round(total_plant_boxes / shift_h, 2) if shift_h > 0 else None,
        "busiest_batch_id": busiest_batch["batch"] if busiest_batch else None,
        "busiest_batch_required_pick_bph": busiest_batch["required_pick_bph"] if busiest_batch else None,
        "busiest_batch_required_total_bph": busiest_batch["required_total_bph"] if busiest_batch else None,
        "busiest_batch_outbound_pph": round(float(shipping["peak_outbound_pph"]), 2)
        if shipping and shipping.get("peak_outbound_pph") is not None
        else None,
        "busiest_batch_loading_pph": round(float(shipping["peak_loading_pph"]), 2)
        if shipping and shipping.get("peak_loading_pph") is not None
        else None,
        "busiest_actual_lane_pph": busiest_lane_pph,
        "realized_in_shift_pick_bph": round(pick_in_shift_boxes / shift_h, 2) if shift_h > 0 else None,
        "realized_in_shift_total_bph": round(in_shift_handover_boxes / shift_h, 2) if shift_h > 0 else None,
        "realized_full_clear_pick_bph": round(pick_target_boxes / (system_clear_s / 3600.0), 2)
        if system_clear_s > 0
        else None,
        "theoretical_depalletizer_ceiling_bph": depal_theo_bph,
        "theoretical_palletizer_ceiling_bph": pal_theo_bph,
        "busiest_batch_exceeds_palletizer_ceiling": (
            bool(
                busiest_batch
                and busiest_batch["required_pick_bph"] is not None
                and pal_theo_bph is not None
                and busiest_batch["required_pick_bph"] > pal_theo_bph
            )
            if busiest_batch and pal_theo_bph is not None
            else None
        ),
    }

    # 6. Time-slice drilldown (hourly buckets, capped at 72 slices)
    slice_s = 3600.0 if system_clear_s > 600.0 else max(10.0, system_clear_s / 6.0 if system_clear_s > 0 else 60.0)
    slice_s = max(slice_s, system_clear_s / 72)
    n_slices = max(1, int(math.ceil(system_clear_s / slice_s)))
    time_slices: list[dict[str, Any]] = []
    direct_done_ts = [
        (float(j["end"]), int(j.get("boxes", 0)))
        for v in vehicles
        for j in v.get("trips", [])
        if j.get("mission") == "direct"
    ]
    truck_done_ts = [float(r["end_s"]) for r in truck_drilldown]
    for idx in range(n_slices):
        t0 = idx * slice_s
        t1 = (idx + 1) * slice_s
        p_cnt = sum(1 for t in done_times if t0 < t <= t1)
        d_cnt = sum(b for t, b in direct_done_ts if t0 < t <= t1)
        tr_cnt = sum(1 for t in truck_done_ts if t0 < t <= t1)
        time_slices.append(
            {
                "index": idx + 1,
                "start_s": round(t0, 2),
                "end_s": round(t1, 2),
                "pick_handover_boxes": p_cnt,
                "direct_handover_boxes": d_cnt,
                "total_handover_boxes": p_cnt + d_cnt,
                "trucks_completed": tr_cnt,
            }
        )

    # 7. Canonical structured metric table (with explicit units, windows, denominators, coverage)
    win_label = f"shift:0..{shift_s:g}s"
    clear_label = f"clear:0..{round(system_clear_s, 3)}s"
    metrics: dict[str, dict[str, Any]] = {
        "last_pallet_handover_s": make_metric(
            "last_pallet_handover_s",
            round(last_pallet_handover_s, 3) if last_pallet_handover_s is not None else None,
            unit="s",
            direction="min",
            time_window=clear_label,
            source_ref=source_ref,
            missing_reason=None if last_pallet_handover_s is not None else "无托盘/箱件交接记录",
        ),
        "last_truck_complete_s": make_metric(
            "last_truck_complete_s",
            round(last_truck_complete_s, 3) if last_truck_complete_s is not None else None,
            unit="s",
            direction="min",
            time_window=clear_label,
            source_ref=source_ref,
            missing_reason=None if last_truck_complete_s is not None else "无完整车次/订单完成记录",
        ),
        "system_clear_s": make_metric(
            "system_clear_s",
            round(system_clear_s, 3),
            unit="s",
            direction="min",
            time_window=clear_label,
            source_ref=source_ref,
        ),
        "in_shift_handover_boxes": make_metric(
            "in_shift_handover_boxes",
            in_shift_handover_boxes,
            unit="boxes",
            direction="max",
            time_window=win_label,
            denominator=total_plant_boxes,
            source_ref=source_ref,
        ),
        "in_shift_complete_truck_boxes": make_metric(
            "in_shift_complete_truck_boxes",
            in_shift_complete_truck_boxes,
            unit="boxes",
            direction="max",
            time_window=win_label,
            denominator=total_plant_boxes,
            source_ref=source_ref,
        ),
        "in_shift_partial_truck_boxes": make_metric(
            "in_shift_partial_truck_boxes",
            in_shift_partial_truck_boxes,
            unit="boxes",
            direction="info",
            time_window=win_label,
            denominator=total_plant_boxes,
            source_ref=source_ref,
        ),
        "in_shift_pick_boxes": make_metric(
            "in_shift_pick_boxes",
            pick_in_shift_boxes,
            unit="boxes",
            direction="max",
            time_window=win_label,
            denominator=pick_target_boxes,
            source_ref=source_ref,
        ),
        "trucks_completed_in_shift": make_metric(
            "trucks_completed_in_shift",
            trucks_completed_in_shift,
            unit="trucks",
            direction="max",
            time_window=win_label,
            denominator=total_trucks,
            source_ref=source_ref,
        ),
        "all_batches_within_window": make_metric(
            "all_batches_within_window",
            all(b["within_window"] for b in batch_drilldown) if batch_drilldown else None,
            unit="bool",
            direction="max",
            time_window=clear_label,
            denominator=len(batch_drilldown) if batch_drilldown else None,
            source_ref=source_ref,
            evidence_coverage="full" if batch_drilldown else "not_applicable",
            missing_reason=None if batch_drilldown else "非分批调度模式",
        ),
        "max_batch_overtime_s": make_metric(
            "max_batch_overtime_s",
            max((b["overtime_s"] for b in batch_drilldown), default=None),
            unit="s",
            direction="min",
            time_window=clear_label,
            denominator=len(batch_drilldown) if batch_drilldown else None,
            source_ref=source_ref,
            evidence_coverage="full" if batch_drilldown else "not_applicable",
            missing_reason=None if batch_drilldown else "非分批调度模式",
        ),
        "order_wait_union_s": make_metric(
            "order_wait_union_s",
            order_wait_union_s,
            unit="s",
            direction="min",
            time_window=clear_label,
            denominator=len(order_release),
            source_ref=source_ref,
        ),
        "agv_utilization_in_shift": make_metric(
            "agv_utilization_in_shift",
            agv_diag["utilization_in_shift"],
            unit="ratio",
            direction="info",
            time_window=win_label,
            denominator=f"{agv_diag['total_vehicles']}*{shift_s:g}s" if agv_diag["total_vehicles"] else None,
            source_ref=source_ref,
            evidence_coverage="full" if agv_diag["total_vehicles"] else "not_applicable",
            missing_reason=None if agv_diag["total_vehicles"] else "本运行无 AGV 车队",
        ),
        "agv_deadhead_ratio": make_metric(
            "agv_deadhead_ratio",
            agv_diag["deadhead_ratio"],
            unit="ratio",
            direction="min",
            time_window=clear_label,
            source_ref=source_ref,
            evidence_coverage="full" if agv_diag["total_trips"] else "not_applicable",
            missing_reason=None if agv_diag["total_trips"] else "本运行无 AGV 行程",
        ),
        "dispatch_overflow_count": make_metric(
            "dispatch_overflow_count",
            int(dispatch["dispatch_overflow"]) if "dispatch_overflow" in dispatch else None,
            unit="pallets",
            direction="min",
            time_window=clear_label,
            source_ref=source_ref,
            evidence_coverage="full" if "dispatch_overflow" in dispatch else "not_applicable",
            missing_reason=None if "dispatch_overflow" in dispatch else "非双线余料缓存模式",
        ),
        "return_to_dispatch_pallets": make_metric(
            "return_to_dispatch_pallets",
            int(dispatch["return_to_dispatch_pallets"]) if "return_to_dispatch_pallets" in dispatch else None,
            unit="pallets",
            direction="info",
            time_window=clear_label,
            source_ref=source_ref,
            evidence_coverage="full" if "return_to_dispatch_pallets" in dispatch else "not_applicable",
            missing_reason=None if "return_to_dispatch_pallets" in dispatch else "非双线余料缓存模式",
        ),
    }

    if not shipping:
        for key in ("last_truck_complete_s", "trucks_completed_in_shift", "in_shift_complete_truck_boxes",
                    "in_shift_partial_truck_boxes"):
            metrics[key].update(value=None, evidence_coverage="not_applicable", missing_reason="没有装车任务")
    if len(done_times) < pick_target_boxes:
        metrics["system_clear_s"].update(value=None, evidence_coverage="unverified", missing_reason="订单未全部交接")
        capacity_analysis["realized_full_clear_pick_bph"] = None

    # 8. Build falsifiable diagnostic findings (observation -> evidence -> candidate cause -> controlled experiment)
    findings: list[dict[str, Any]] = []

    if lane_drilldown:
        avg_idle_ratio = sum(x["idle_hold_ratio"] or 0.0 for x in lane_drilldown) / max(len(lane_drilldown), 1)
        mixed_gaps = [t for t in truck_drilldown if t["sync_gap_s"] is not None]
        pick_gated = [t for t in mixed_gaps if t["sync_gap_s"] > 60.0]
        if avg_idle_ratio > 0.7 or pick_gated:
            top_trucks = sorted(
                truck_drilldown, key=lambda t: t["lane_idle_hold_s"], reverse=True
            )[:5]
            findings.append(
                {
                    "finding_id": "F-LANE-HOLD",
                    "title": "装车线占线时间远大于实际装卸作业时长，且双路交接存在时差",
                    "observation": (
                        f"{len(lane_drilldown)} 条装车线平均空闲占线比 {avg_idle_ratio * 100:.1f}%；"
                        f"{len(pick_gated)}/{len(mixed_gaps)} 辆混合车由配零末托晚于直发末托超 60 秒拖尾。"
                    ),
                    "raw_evidence": {
                        "source_ref": source_ref,
                        "lane_summary": lane_drilldown,
                        "top_holding_trucks": [
                            {
                                "order_id": t["order_id"],
                                "batch": t["batch"],
                                "lane": t["lane"],
                                "lane_occupancy_s": t["lane_occupancy_s"],
                                "active_dock_s": t["active_dock_s"],
                                "sync_gap_s": t["sync_gap_s"],
                                "gating_path": t["gating_path"],
                            }
                            for t in top_trucks
                        ],
                    },
                    "candidate_cause": (
                        "待验证假设：订单放行即独占装车线，同时把配零入场绑定到装车线空位，"
                        "导致配零生产尚未齐套时提前占用装车线并反向压低上游码垛并行度。"
                    ),
                    "controlled_experiment": (
                        "保持订单、批次与全部设备资源不变（Layer A），对比现行放行即占线与延迟占线/齐套触发放行策略。"
                    ),
                    "affected_metrics": [
                        "system_clear_s",
                        "max_batch_overtime_s",
                        "trucks_completed_in_shift",
                        "in_shift_complete_truck_boxes",
                        "wip_buffer_peak",
                    ],
                }
            )

    overflow = dispatch.get("dispatch_overflow", 0)
    if overflow and overflow > 0:
        findings.append(
            {
                "finding_id": "F-DISPATCH-OVERFLOW",
                "title": "拆垛调度缓存区发生满位溢流，余料托盘被迫回库",
                "observation": (
                    f"共发生 {overflow} 次缓存满位溢流（回缓存 {dispatch.get('return_to_dispatch_pallets', 0)} 托，"
                    f"回立库 {dispatch.get('return_to_asrs_pallets', 0)} 托，峰值 {dispatch.get('peak_dispatch_buffer_pallets', 0)} 托）。"
                ),
                "raw_evidence": {
                    "source_ref": source_ref,
                    "dispatch_overflow": overflow,
                    "return_to_dispatch_pallets": dispatch.get("return_to_dispatch_pallets", 0),
                    "return_to_asrs_pallets": dispatch.get("return_to_asrs_pallets", 0),
                    "dispatch_buffer_hits": dispatch.get("dispatch_buffer_hits", 0),
                    "peak_dispatch_buffer_pallets": dispatch.get("peak_dispatch_buffer_pallets", 0),
                },
                "candidate_cause": (
                    "待验证假设：当前拆垛选 SKU 与订单入场顺序未能及时消化留存余料托盘，导致缓存占满并产生额外往返立库搬运。"
                ),
                "controlled_experiment": (
                    "保持缓存容量与车队数量不变（Layer A），启用优先消耗缓存余料 SKU 策略或提高重合 SKU 订单入场权重。"
                ),
                "affected_metrics": [
                    "dispatch_overflow_count",
                    "agv_utilization_in_shift",
                    "system_clear_s",
                ],
            }
        )

    overtime_batches = [b for b in batch_drilldown if not b["within_window"]]
    if overtime_batches:
        pal_u = (trace.get("kpis") or {}).get("palletizer_utilization")
        exceeds = capacity_analysis.get("busiest_batch_exceeds_palletizer_ceiling")
        findings.append(
            {
                "finding_id": "F-BATCH-OVERTIME",
                "title": f"{len(overtime_batches)}/{len(batch_drilldown)} 个批次超出备货窗口",
                "observation": (
                    f"超时批次 {[b['batch'] for b in overtime_batches]}，最大超时 "
                    f"{max(b['overtime_s'] for b in overtime_batches) / 3600:.2f} h；"
                    f"码垛机班内利用率 {pal_u * 100:.1f}%（理论码垛上限 {pal_theo_bph} 箱/h，最忙批次需求 "
                    f"{capacity_analysis.get('busiest_batch_required_pick_bph')} 箱/h）。"
                    if pal_u is not None
                    else f"超时批次 {[b['batch'] for b in overtime_batches]}。"
                ),
                "raw_evidence": {
                    "source_ref": source_ref,
                    "overtime_batches": overtime_batches,
                    "capacity_analysis": capacity_analysis,
                },
                "candidate_cause": (
                    "待验证假设：最忙批次配零需求已超过现有码垛设备理论上限，纯算法难以单靠调度完全消除超时，需在 A 层测清上限后评估 B 层授权资源。"
                    if exceeds
                    else "待验证假设：最忙批次配零需求低于码垛理论上限，但当前调度/入场/放线约束导致设备有效利用率偏低，需先在 A 层固定资源下做对照实验。"
                ),
                "controlled_experiment": (
                    "先在 Layer A 固定资源下逐一对比排序、缓存、放线与组合策略；若仍未达标，再在用户获准范围内进行 Layer B 资源临界配置验证。"
                ),
                "affected_metrics": [
                    "max_batch_overtime_s",
                    "all_batches_within_window",
                    "system_clear_s",
                    "in_shift_complete_truck_boxes",
                ],
            }
        )

    if mode == "conveyor" and not findings:
        ev_bundle = extract_events_from_native_trace(trace, exact_times=True)
        op_spans: dict[str, list[tuple[float, float]]] = defaultdict(list)
        starts: dict[tuple[str, str], float] = {}
        for ev in ev_bundle["events"]:
            if ev["action"] == "station_start":
                starts[(ev["object_id"], ev["resource_id"])] = ev["time_s"]
            elif ev["action"] == "station_end":
                st = starts.pop((ev["object_id"], ev["resource_id"]), None)
                if st is not None:
                    op_spans[ev["resource_id"]].append((st, ev["time_s"]))
        if op_spans:
            busiest_op, busiest_iv = max(
                op_spans.items(), key=lambda kv: union_interval_seconds(kv[1])
            )
            findings.append(
                {
                    "finding_id": "F-CONVEYOR-STATION",
                    "title": f"输送工序 {busiest_op} 累计占用时间最长（待对照确认是否为主瓶颈）",
                    "observation": (
                        f"工序 {busiest_op} 区间并集占用 {union_interval_seconds(busiest_iv):.2f} s，"
                        f"系统总耗时 {system_clear_s:.2f} s。"
                    ),
                    "raw_evidence": {
                        "source_ref": source_ref,
                        "station_union_seconds": {
                            k: union_interval_seconds(v) for k, v in sorted(op_spans.items())
                        },
                    },
                    "candidate_cause": (
                        f"待验证假设：{busiest_op} 节拍或并行工位数限制了下游交接节拍（高占用仅作线索，需对照试验验证）。"
                    ),
                    "controlled_experiment": (
                        f"保持订单与输送速度不变，分别对比排序策略或评估 {busiest_op} 并行工位/节拍变化对总耗时的边际影响。"
                    ),
                    "affected_metrics": ["system_clear_s", "in_shift_handover_boxes"],
                }
            )

    return {
        "run_id": run_id,
        "mode": mode,
        "methodology_note": (
            "所有指标均直接由原始事件、运输链与逐车记录独立重算；并行等待按区间并集统计；"
            "最高利用率仅作排查线索而非因果断言；配零指标与全厂出货指标严格分离。"
        ),
        "metrics": metrics,
        "waiting_and_blocking": {
            "order_wait_union_s": order_wait_union_s,
            "order_wait_max_s": max(order_waits_s.values(), default=0.0),
            "depalletizer_blocked_s": depal_blocked_s,
            "depalletizer_starved_s": depal_starved_s,
            "depalletizer_states": depal_states,
            "robot_rack_agv_wait_s": robot_rack_wait,
            "sku_runs": sku_runs,
            "dispatch_buffer": {
                "peak": dispatch.get("peak_dispatch_buffer_pallets"),
                "hits": dispatch.get("dispatch_buffer_hits"),
                "return_to_dispatch": dispatch.get("return_to_dispatch_pallets"),
                "overflow": dispatch.get("dispatch_overflow"),
                "return_to_asrs": dispatch.get("return_to_asrs_pallets"),
            }
            if dispatch
            else None,
            "wip_buffer": {
                "peak": dispatch.get("peak_wip_buffer_pallets"),
                "moves": dispatch.get("wip_buffer_moves"),
                "finished_to_wip_moves": dispatch.get("finished_to_wip_moves"),
                "wip_to_loading_moves": dispatch.get("wip_to_loading_moves"),
            }
            if dispatch
            else None,
        },
        "capacity_analysis": capacity_analysis,
        "drilldown": {
            "batches": batch_drilldown,
            "lanes": lane_drilldown,
            "fleets": agv_diag,
            "trucks_count": len(truck_drilldown),
            "trucks_top_idle": sorted(
                truck_drilldown, key=lambda t: t["lane_idle_hold_s"], reverse=True
            )[:15],
            "time_slices": time_slices,
        },
        "findings": findings,
    }


def _eval_goal(metric_val: Any, op: str, target: Any) -> bool | None:
    if metric_val is None:
        return None
    if isinstance(target, bool) or isinstance(metric_val, bool):
        if op == "==":
            return bool(metric_val) == bool(target)
        return None
    a, b = float(metric_val), float(target)
    if op == "<=":
        return a <= b + 1e-9
    if op == "<":
        return a < b - 1e-9
    if op == ">=":
        return a >= b - 1e-9
    if op == ">":
        return a > b + 1e-9
    if op == "==":
        return abs(a - b) <= 1e-9
    return None


def audit_experiment_run(
    trace: dict[str, Any],
    *,
    baseline_snapshot: dict[str, Any] | None = None,
    spec: dict[str, Any] | None = None,
    candidate_layer: str = "A_strategy",
) -> dict[str, Any]:
    """Independent experiment-grade audit separating physical validity, business feasibility, and evidence sufficiency.

    Detects forged KPIs, missing trucks, wrong lanes/fleets, silent deadline relaxation,
    buffer capacity overflow, phantom inventory, non-monotonic time, and geometry breaks.
    """
    checks: list[dict[str, Any]] = []
    missing_top: list[str] = []
    if not isinstance(trace, dict) or not trace.get("snapshot"):
        missing_top.append("trace.snapshot")
        checks.append(
            _make_check(
                check_id="Q06.experiment_snapshot",
                group="Q06",
                status="unverified",
                severity="blocker",
                applicable_scope="experiment:attempt",
                required_evidence=["trace.snapshot"],
                missing_evidence=missing_top,
                expected="frozen_snapshot_present",
                actual=None,
                violation_count=0,
                reason="缺少运行快照，无法独立核对实验结果",
            )
        )
        return {
            "physically_valid": "fail",
            "business_feasible": "not_applicable",
            "evidence_sufficient": "unverified",
            "checks": checks,
            "goal_evaluations": [],
            "diagnosis_metrics": {},
            "summary": summarize_checks(checks),
        }

    # 1. Standard independent run audit (conservation, time/resource mutex, replay consistency, shipping, conveyor)
    try:
        base_audit = audit_trace(trace)
        checks.extend(base_audit["checks"])
        if base_audit.get("geometry_check") is None:
            checks.append(
                _make_check(
                    check_id="Q02.experiment_geometry",
                    group="Q02",
                    status="fail",
                    severity="blocker",
                    applicable_scope="experiment:attempt",
                    required_evidence=["geometry_check"],
                    expected="valid_geometry",
                    actual=None,
                    violation_count=1,
                    first_violation={"reason": "geometry_check_failed"},
                    reason="几何核验失败",
                )
            )
    except ValueError as exc:
        checks.append(
            _make_check(
                check_id="Q07.snapshot_integrity",
                group="Q07",
                status="fail",
                severity="blocker",
                applicable_scope="experiment:attempt",
                required_evidence=["snapshot", "snapshot_key", "geometry_check"],
                expected="intact_snapshot_and_geometry",
                actual=str(exc),
                violation_count=1,
                first_violation={"reason": "snapshot_or_geometry_tampered", "detail": str(exc)},
                reason=f"快照或几何一致性校验失败：{exc}",
            )
        )

    # 2. Independent KPI anti-tampering check (recompute from raw movements/vehicles/shipping)
    diag = diagnose_trace(trace, snapshot=trace.get("snapshot"))
    dm = diag["metrics"]
    if spec:
        from cad2sim.core.experiments import _attach_cost_and_energy_metrics
        snap = trace["snapshot"]
        _attach_cost_and_energy_metrics(dm, spec, snap["params"], snap["process"], trace, "audit")
    kpi = trace.get("kpis") or {}
    kpi_errors: list[dict[str, Any]] = []

    raw_pick_in_shift = dm["in_shift_pick_boxes"]["value"]
    if raw_pick_in_shift is not None and int(kpi.get("delivered_boxes", -1)) != int(raw_pick_in_shift):
        kpi_errors.append(
            {
                "reason": "forged_delivered_boxes",
                "reported": kpi.get("delivered_boxes"),
                "recomputed": raw_pick_in_shift,
            }
        )
    raw_target = sum(int(r.get("boxes", 0)) for r in (trace.get("lines") or []))
    if int(kpi.get("target_boxes", -1)) != raw_target:
        kpi_errors.append(
            {
                "reason": "forged_target_boxes",
                "reported": kpi.get("target_boxes"),
                "recomputed": raw_target,
            }
        )
    if raw_target > 0 and raw_pick_in_shift is not None:
        expected_pct = round(100.0 * raw_pick_in_shift / raw_target, 2)
        if abs(float(kpi.get("completion_pct", -1.0)) - expected_pct) > 0.05:
            kpi_errors.append(
                {
                    "reason": "forged_completion_pct",
                    "reported": kpi.get("completion_pct"),
                    "recomputed": expected_pct,
                }
            )
    dispatch = trace.get("dispatch") or {}
    shipping = dispatch.get("shipping")
    if shipping:
        if int(shipping.get("in_shift", -1)) != int(dm["in_shift_handover_boxes"]["value"]):
            kpi_errors.append(
                {
                    "reason": "forged_shipping_in_shift",
                    "reported": shipping.get("in_shift"),
                    "recomputed": dm["in_shift_handover_boxes"]["value"],
                }
            )
        if int(shipping.get("trucks_in_shift", -1)) != int(dm["trucks_completed_in_shift"]["value"]):
            kpi_errors.append(
                {
                    "reason": "forged_trucks_in_shift",
                    "reported": shipping.get("trucks_in_shift"),
                    "recomputed": dm["trucks_completed_in_shift"]["value"],
                }
            )
    # Check for fake zero waiting when raw AGV trips clearly have port waits
    agv_diag = diag["drilldown"]["fleets"]
    if dispatch.get("average_resource_queue_seconds", {}).get("agv_fleet") == 0 and (
        agv_diag["port_pick_wait_s"] + agv_diag["port_drop_wait_s"] > 10.0
    ):
        pass  # Note: average_resource_queue_seconds measures dispatch queue, separate from port wait.
    # Verify vehicle timestamps are strictly monotonic and non-negative
    for v in trace.get("vehicles") or []:
        prev_end = -1e-9
        for j in v.get("trips") or []:
            st, pk, en = float(j["start"]), float(j["pickup"]), float(j["end"])
            if st < prev_end - 1e-6 or pk < st - 1e-6 or en < pk - 1e-6:
                kpi_errors.append(
                    {
                        "reason": "non_monotonic_vehicle_time",
                        "vehicle_id": v.get("id"),
                        "start": st,
                        "pickup": pk,
                        "end": en,
                    }
                )
                break
            prev_end = en

    checks.append(
        _make_check(
            check_id="Q06.kpi_integrity",
            group="Q06",
            status="fail" if kpi_errors else "pass",
            severity="blocker" if kpi_errors else "info",
            applicable_scope="experiment:attempt",
            required_evidence=["movements", "vehicles", "kpis"],
            expected="reported_kpis_match_raw_trace",
            actual={"mismatch_count": len(kpi_errors)},
            violation_count=len(kpi_errors),
            first_violation=kpi_errors[0] if kpi_errors else None,
            reason="" if not kpi_errors else "检测到自报 KPI 与原始轨迹重算不一致或存在时序倒序",
        )
    )

    # 3. Buffer capacity & cross-batch integrity check
    cap_errors: list[dict[str, Any]] = []
    snap = trace["snapshot"]
    geom = (snap.get("layout") or {}).get("line_geometry") or {}
    if dispatch and geom:
        disp_cap = len((geom.get("dispatch_buffer") or {}).get("slots") or [])
        wip_cap = len((geom.get("wip_buffer") or {}).get("slots") or [])
        if disp_cap and int(dispatch.get("peak_dispatch_buffer_pallets", 0)) > disp_cap:
            cap_errors.append(
                {
                    "reason": "dispatch_buffer_capacity_exceeded",
                    "peak": dispatch.get("peak_dispatch_buffer_pallets"),
                    "capacity": disp_cap,
                }
            )
        if wip_cap and int(dispatch.get("peak_wip_buffer_pallets", 0)) > wip_cap:
            cap_errors.append(
                {
                    "reason": "wip_buffer_capacity_exceeded",
                    "peak": dispatch.get("peak_wip_buffer_pallets"),
                    "capacity": wip_cap,
                }
            )
        # Verify each truck appears in exactly one batch and batch windows match rules
        batches = dispatch.get("batches") or []
        rules_window = float(((snap.get("process") or {}).get("rules") or {}).get("window_hours", 0.0))
        seen_trucks: set[str] = set()
        for b in batches:
            if rules_window > 0 and abs(float(b.get("window_hours", 0.0)) - rules_window) > 1e-6:
                cap_errors.append(
                    {
                        "reason": "batch_window_mismatch",
                        "batch": b.get("batch"),
                        "actual": b.get("window_hours"),
                        "expected": rules_window,
                    }
                )
            for tid in b.get("truck_ids") or []:
                if tid in seen_trucks:
                    cap_errors.append({"reason": "duplicate_truck_across_batches", "truck_id": tid})
                seen_trucks.add(tid)
        if shipping and seen_trucks:
            actual_truck_batch = {r["order_id"]: r["batch"] for r in shipping.get("trucks", [])}
            for b in batches:
                for tid in b.get("truck_ids") or []:
                    if actual_truck_batch.get(tid) != b["batch"]:
                        cap_errors.append(
                            {
                                "reason": "cross_batch_truck_violation",
                                "truck_id": tid,
                                "expected_batch": b["batch"],
                                "actual_batch": actual_truck_batch.get(tid),
                            }
                        )
    checks.append(
        _make_check(
            check_id="Q05.buffer_and_batch_bounds",
            group="Q05",
            status="fail" if cap_errors else "pass",
            severity="blocker" if cap_errors else "info",
            applicable_scope="experiment:attempt",
            required_evidence=["snapshot.layout", "dispatch"],
            expected="buffer_within_capacity_and_batch_partition_valid",
            actual={"violations": len(cap_errors)},
            violation_count=len(cap_errors),
            first_violation=cap_errors[0] if cap_errors else None,
            reason="" if not cap_errors else "检测到缓存超容、批次窗口篡改或跨批违规",
        )
    )

    # 4. Cross-candidate comparability against frozen baseline snapshot
    comp_errors: list[dict[str, Any]] = []
    if baseline_snapshot:
        base_params = baseline_snapshot.get("effective_params") or baseline_snapshot.get("params") or {}
        cand_params = snap.get("params") or {}
        base_demand = base_params.get("demand") or {}
        cand_demand = cand_params.get("demand") or {}
        for field in ("target_pick_boxes", "total_boxes", "excluded_boxes", "orders", "shipping_manifest"):
            if base_demand.get(field) != cand_demand.get(field):
                comp_errors.append({"reason": "demand_mutated", "field": field})
        if abs(float(base_params.get("shift_hours", 0.0)) - float(cand_params.get("shift_hours", 0.0))) > 1e-6:
            comp_errors.append(
                {
                    "reason": "shift_hours_relaxed_or_mutated",
                    "baseline": base_params.get("shift_hours"),
                    "candidate": cand_params.get("shift_hours"),
                }
            )
        base_rules = (baseline_snapshot.get("process") or {}).get("rules") or {}
        cand_rules = (snap.get("process") or {}).get("rules") or {}
        for rfield in ("window_hours", "batch_count"):
            if rfield in base_rules and base_rules.get(rfield) != cand_rules.get(rfield):
                comp_errors.append(
                    {
                        "reason": "deadline_or_batch_rule_mutated",
                        "field": rfield,
                        "baseline": base_rules.get(rfield),
                        "candidate": cand_rules.get(rfield),
                    }
                )
        if candidate_layer == "A_strategy":
            # Layer A must NEVER alter physical resources!
            for sect in ("agv", "equipment", "physical"):
                if base_params.get(sect) != cand_params.get(sect):
                    comp_errors.append({"reason": "layer_a_resource_mutation", "section": sect})
            for rf in ("loading_fleet", "direct_fleet", "station_bpm", "source_buffer_pallets_per_side"):
                if base_rules.get(rf) != cand_rules.get(rf):
                    comp_errors.append({"reason": "layer_a_rule_resource_mutation", "field": rf})

    checks.append(
        _make_check(
            check_id="Q07.experiment_comparability",
            group="Q07",
            status="fail" if comp_errors else "pass",
            severity="blocker" if comp_errors else "info",
            applicable_scope=f"experiment:{candidate_layer}",
            required_evidence=["baseline_snapshot", "candidate_snapshot"],
            expected="same_demand_deadline_and_layer_permissions",
            actual={"violations": len(comp_errors)},
            violation_count=len(comp_errors),
            first_violation=comp_errors[0] if comp_errors else None,
            reason="" if not comp_errors else "候选运行篡改了冻结需求、交期窗口或越权修改了资源层",
        )
    )

    # 5. Evaluate goal constraints (business feasibility, separate from physical validity!)
    goal_evals: list[dict[str, Any]] = []
    goals = (spec or {}).get("goal_constraints") or []
    for g in goals:
        mid = g["metric_id"]
        m_obj = dm.get(mid)
        m_val = m_obj["value"] if m_obj else None
        passed = _eval_goal(m_val, g["op"], g["value"])
        goal_evals.append(
            {
                "metric_id": mid,
                "op": g["op"],
                "target": g["value"],
                "unit": g["unit"],
                "actual": m_val,
                "status": "pass" if passed is True else ("fail" if passed is False else "unverified"),
                "hard": bool(g.get("hard", True)),
            }
        )

    has_fail = any(c["status"] == "fail" for c in checks)
    has_unverified = any(c["status"] == "unverified" for c in checks)
    physically_valid = "fail" if has_fail else "pass"
    evidence_sufficient = "unverified" if has_unverified else "pass"
    if not goal_evals:
        business_feasible = "not_applicable"
    elif physically_valid != "pass":
        business_feasible = "fail"
    elif any(ge["status"] == "fail" and ge["hard"] for ge in goal_evals):
        business_feasible = "fail"
    elif any(ge["status"] == "unverified" and ge["hard"] for ge in goal_evals):
        business_feasible = "unverified"
    else:
        business_feasible = "pass"

    return {
        "physically_valid": physically_valid,
        "business_feasible": business_feasible,
        "evidence_sufficient": evidence_sufficient,
        "checks": checks,
        "goal_evaluations": goal_evals,
        "diagnosis_metrics": dm,
        "summary": summarize_checks(checks),
    }
