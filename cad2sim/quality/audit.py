"""Read-only audits of a saved run. Derive expectations from the frozen inputs."""

from collections import Counter, defaultdict
from math import dist, isclose

from cad2sim.core.design import process_mode
from cad2sim.quality.checks import (
    _make_check,
    check_replay_consistency,
    check_time_and_resource,
    summarize_checks,
)
from cad2sim.quality.events import extract_events_from_native_trace
from cad2sim.quality.geometry import ConveyorStepError, check_run


def _result(code, expected, actual, errors, missing=None):
    return _make_check(
        check_id=code,
        group=code[:3],
        applicable_scope="run:snapshot",
        status="fail" if errors else "unverified" if missing else "pass",
        severity="blocker" if errors or missing else "info",
        required_evidence=["snapshot", "events"],
        missing_evidence=missing,
        expected=expected,
        actual=actual,
        violation_count=len(errors),
        first_violation=errors[0] if errors else None,
    )


def _expected_paths(snapshot):
    """Reconstruct declared routes without reading the kernel's compiled steps."""
    belts = snapshot["layout"]["conveyors"]
    rules = snapshot["process"].get("rules", {})
    paths = rules.get("paths")
    if not paths:
        following = {tuple(c["start"]): c for c in belts}
        sources = set(following) - {tuple(c["end"]) for c in belts}
        if len(sources) != 1 or len(following) != len(belts):
            return {}
        node = sources.pop()
        ids = []
        while node in following:
            c = following.pop(node)
            ids.append(c["id"])
            node = tuple(c["end"])
        if following:
            return {}
        paths = [{"segments": ids}]
    result = {}
    for path in paths:
        for sku in path.get("skus") or [None]:
            result[sku] = path["segments"]
    return result


def _conveyor_checks(snapshot, events, step_errors):
    layout, process = snapshot["layout"], snapshot["process"]
    phy = snapshot["params"]["physical"]
    paths = _expected_paths(snapshot)
    belts = {c["id"]: c for c in layout["conveyors"]}
    ops = process.get("rules", {}).get("operations", [])
    groups = defaultdict(list)
    for e in events:
        if e["object_type"] == "box":
            groups[e["object_id"]].append(e)

    order_errors, time_errors = [], []
    reserved = defaultdict(list)
    for oid, rows in groups.items():
        sku = rows[0]["sku"]
        segments = paths.get(sku, paths.get(None, []))
        expected = [("enter_system", "source")]
        plan = []
        for i, sid in enumerate(segments, 1):
            expected.append(("enter_segment", sid))
            belt = belts[sid]
            travel = dist(belt["start"], belt["end"]) * layout["unit_m"] / phy["conveyor_speed_mps"]
            plan.append((sid, travel, None))
            for j, op in enumerate(ops):
                if op["after"] in (i, sid):
                    expected.extend([("station_start", op["name"]), ("station_end", op["name"])])
                    plan.append(((sid, j), op["seconds"], op))
        expected.append(("handover", "sink"))
        seen = [(e["action"], e["resource_id"]) for e in rows]
        if expected != seen or not segments:
            order_errors.append(
                {
                    "object_id": oid,
                    "time_s": rows[0]["time_s"],
                    "sku": sku,
                    "reason": "route_or_operation_mismatch",
                    "expected": expected,
                    "observed": seen,
                }
            )
            continue
        t = rows[0]["time_s"]
        pos = 1
        for key, span, op in plan:
            start = rows[pos]["time_s"]
            errors = []
            if abs(t - start) > 2e-6:
                errors.append("unexpected_start")
            if op:
                end = rows[pos + 1]["time_s"]
                if abs(end - start - span) > 2e-6:
                    errors.append("wrong_cycle")
                if any(start < b - 1e-6 and end > a + 1e-6 for a, b in op.get("pauses", [])):
                    errors.append("work_during_pause")
                reserved[key].append((start, end, oid, op.get("parallel", 1)))
                pos += 2
            else:
                reserved[key].append((start, start + phy["item_pitch_m"] / phy["conveyor_speed_mps"], oid, 1))
                pos += 1
            if errors:
                time_errors.append(
                    {
                        "object_id": oid,
                        "resource_id": rows[pos - 1]["resource_id"],
                        "time_s": start,
                        "reason": errors,
                    }
                )
            t += span
        if not isclose(t, rows[-1]["time_s"], abs_tol=2e-6):
            time_errors.append(
                {"object_id": oid, "reason": "wrong_handover_time", "time_s": rows[-1]["time_s"]}
            )
    for key, bookings in reserved.items():
        active = []
        for start, end, oid, capacity in sorted(bookings):
            active = [t for t in active if t > start + 2e-6]
            if len(active) >= capacity:
                time_errors.append(dict(object_id=oid, resource_id=key, time_s=start,
                                        reason=["parallel_limit" if isinstance(key, tuple) else "belt_headway"]))
            active.append(end)
    missing = [] if groups and paths else ["box_events_or_declared_routes"]
    return [
        _result("Q04.route_execution", "SKU 路径、各工序起止和唯一交接", len(groups), step_errors + order_errors, missing),
        _result(
            "Q05.station_capacity",
            "节拍、停机、并行数与箱距约束",
            len(groups) - len(order_errors),
            time_errors,
            missing or (["matching_routes"] if order_errors else []),
        ),
    ]


def audit_trace(trace):
    step_errors = []
    try:
        geometry = check_run(trace)
    except ConveyorStepError as exc:
        step_errors.append({"reason": str(exc)})
        geometry = None
    snapshot = trace["snapshot"]

    mode = process_mode(snapshot["process"])
    if mode != trace.get("topology", {}).get("mode"):
        raise ValueError("轨迹模式与封存工艺不一致")
    events = extract_events_from_native_trace(trace, exact_times=True)["events"]
    demand = snapshot["params"]["demand"]
    ordered = Counter()
    rules = snapshot["process"].get("rules", {})
    rows = demand.get("orders", [])
    if rules.get("batch") and rules.get("scheduler") == "dual_line":
        from cad2sim.kernel.dispatch import Dispatch, partition
        orders, _ = partition([r for r in rows if r.get("flow", "pick") == "pick"],
                              demand.get("vehicle_totals"), Dispatch(**rules))
        ids = {o.order_id for o in orders}
        rows = [o for o in rows if o["order_id"] in ids]
    for o in rows:
        if o.get("flow", "pick") == "pick":
            ordered[str(o["order_id"]), str(o["sku"])] += o["boxes"]
    expected = sum(ordered.values()) if ordered or rules.get("batch") else demand.get("target_pick_boxes")
    issued = Counter()
    boxes, handed = set(), set()
    errors = []
    within = 0
    for e in events:
        if e["object_type"] != "box":
            continue
        oid = e["object_id"]
        if e["action"] == "enter_system":
            issued[e["order_id"], e["sku"]] += 1
            boxes.add(oid)
        if e["action"] == "handover":
            if oid not in boxes or oid in handed:
                errors.append({"object_id": oid, "reason": "unexpected_handover", "time_s": e["time_s"]})
            handed.add(oid)
            within += e["time_s"] <= trace["shift_s"]
    kpi = trace["kpis"]
    if not isclose(snapshot["params"]["shift_hours"] * 3600, trace["shift_s"], abs_tol=1e-6):
        errors.append({"reason": "shift_duration_mismatch", "actual": trace["shift_s"]})
    for pair, count in issued.items():
        if ordered and count > ordered[pair]:
            errors.append(
                {"order_id": pair[0], "sku": pair[1], "reason": "unexpected_order_quantity", "actual": count}
            )
    if expected is not None and expected != kpi["target_boxes"]:
        errors.append({"reason": "target_mismatch", "actual": kpi["target_boxes"]})
    admitted = sum(e["action"] == "enter_system" and e["time_s"] <= trace["shift_s"] for e in events)
    if (
        within != kpi["delivered_boxes"]
        or admitted - within != kpi["in_transit_boxes"]
        or kpi["target_boxes"] - admitted != kpi["remaining_boxes"]
    ):
        errors.append({"reason": "shift_balance", "observed": within, "expected": kpi["delivered_boxes"]})
    for oid in sorted(boxes - handed):
        if trace["topology"]["mode"] == "conveyor":
            errors.append({"object_id": oid, "reason": "missing_handover"})
    checks = [
        _result(
            "Q06.order_balance",
            expected,
            {"issued": len(boxes), "delivered_in_shift": within, "handed_over": len(handed)},
            errors,
            [] if (boxes or expected == 0) and expected is not None else ["order_or_box_evidence"],
        ),
        check_time_and_resource(events),
        check_replay_consistency(trace.get("frames"), events, target_boxes=expected),
    ]
    if mode != "conveyor":
        conflicts = []
        for v in trace.get("vehicles", []):
            free = 0.0
            for trip in v["trips"]:
                if not (free - 1e-6 <= trip["start"] <= trip["pickup"] <= trip["end"]):
                    conflicts.append(dict(object_id=v["id"], time_s=trip["start"], reason="vehicle_overlap_or_time"))
                free = trip["end"]
        busy_until = {}
        for row in sorted(trace["movements"], key=lambda m: m[1]):
            if not (0 <= row[0] <= row[1] + 1e-6 and row[1] <= row[2] and (row[7] is None or row[2] <= row[7]+1e-6)):
                conflicts.append(dict(time_s=row[0], reason="invalid_box_time"))
            if row[3] >= 0:
                pal = trace["topology"]["routes"][row[3]]["pal"]
                if row[1] + 1e-6 < busy_until.get(pal, 0):
                    conflicts.append(dict(resource_id=pal, time_s=row[1], reason="palletizer_overlap"))
                busy_until[pal] = row[2]
        checks.append(_result("Q05.station_capacity", "车辆和码垛机占用时序", len(trace["movements"]), conflicts))
    if snapshot["process"].get("rules", {}).get("loading_fleet"):
        from cad2sim.quality.shipping import shipping_errors
        checks.append(_result("Q06.shipping", "车队分工、整板清单、中转链、逐车独占装车线与交接量",
                              trace["dispatch"]["shipping"]["boxes"], shipping_errors(trace)))
    if trace.get("topology", {}).get("mode") == "conveyor":
        checks.extend(_conveyor_checks(snapshot, events, step_errors))
    return {
        "run_id": trace["run_id"],
        "model_revision": trace.get("model_revision"),
        "geometry_check": geometry,
        "event_count": len(events),
        "checks": checks,
        "summary": summarize_checks(checks),
        "scope": "按快照核对已放行物料、班内数量和回放。输送模式另核对路径与工位约束。未审核未声明的业务规则。",
    }
