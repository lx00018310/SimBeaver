"""Unified read-only event adapters for CAD2Sim Trace 2.0 and OpenFlow3D 1.0.0 runs.

Every normalized event carries:
  event_id, time_s, object_id, object_type, order_id, sku, resource_id,
  action, source, parent_id, children_ids, details
"""

from __future__ import annotations

from typing import Any


def extract_events_from_native_trace(
    trace: dict[str, Any],
    *,
    source: str = "engine-native",
    exact_times: bool = False,
) -> dict[str, Any]:
    """Extract normalized business events from a CAD2Sim Trace 2.0 payload."""
    events: list[dict[str, Any]] = []
    eid = 0
    topology = trace.get("topology") or {}
    mode = topology.get("mode", trace.get("mode", "conveyor"))
    routes = topology.get("routes", trace.get("routes", []))
    orders = trace.get("lines", trace.get("orders", []))
    movements = trace.get("movements", [])
    racks = trace.get("racks", [])

    def emit(
        time_s: float,
        object_id: str,
        object_type: str,
        resource_id: str,
        action: str,
        *,
        order_id: str = "",
        sku: str = "",
        parent_id: str | None = None,
        children_ids: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        nonlocal eid
        eid += 1
        events.append(
            {
                "event_id": f"ev-{eid:06d}",
                "time_s": float(time_s) if exact_times else round(float(time_s), 6),
                "object_id": object_id,
                "object_type": object_type,
                "order_id": order_id,
                "sku": sku,
                "resource_id": resource_id,
                "action": action,
                "source": source,
                "parent_id": parent_id,
                "children_ids": children_ids or [],
                "details": details or {},
            }
        )

    if mode == "conveyor":
        for idx, mv in enumerate(movements):
            # movement: [entry, start, finish, route_idx, line_idx, slot, rack, delivered]
            entry_t = float(mv[0])
            ri = int(mv[3]) if len(mv) > 3 else 0
            line_idx = int(mv[4]) if len(mv) > 4 else 0
            done_t = mv[7] if len(mv) > 7 else mv[-1]
            row = orders[line_idx] if 0 <= line_idx < len(orders) else {}
            order_id = str(row.get("order_id", f"order-{line_idx + 1}"))
            sku = str(row.get("sku", ""))
            box_id = f"box-{idx + 1}"

            emit(entry_t, box_id, "box", "source", "enter_system", order_id=order_id, sku=sku)
            if 0 <= ri < len(routes):
                steps = routes[ri].get("steps", [])
                seg_idx = 0
                for step in steps:
                    if len(step) >= 5:
                        # Station step: [offset_start, offset_end, pt, pt, op_name]
                        op_name = str(step[4])
                        emit(
                            entry_t + float(step[0]),
                            box_id,
                            "box",
                            op_name,
                            "station_start",
                            order_id=order_id,
                            sku=sku,
                        )
                        emit(
                            entry_t + float(step[1]),
                            box_id,
                            "box",
                            op_name,
                            "station_end",
                            order_id=order_id,
                            sku=sku,
                        )
                    else:
                        segs = routes[ri].get("segments", [])
                        seg_id = segs[seg_idx] if seg_idx < len(segs) else f"seg-{seg_idx + 1}"
                        seg_idx += 1
                        emit(
                            entry_t + float(step[0]),
                            box_id,
                            "box",
                            seg_id,
                            "enter_segment",
                            order_id=order_id,
                            sku=sku,
                        )
            if done_t is not None:
                emit(float(done_t), box_id, "box", "sink", "handover", order_id=order_id, sku=sku)
    else:
        # Palletizing / AGV / dual_line mode: preserve box -> pallet parent-child links
        from collections import defaultdict, deque
        pallet_boxes = defaultdict(deque)
        children_by_rack = defaultdict(list)
        parent_by_box = {}
        for r_idx, rack in sorted(enumerate(racks), key=lambda pair: pair[1]["end"]):
            if "movement_indices" in rack:
                if len(rack["movement_indices"]) != rack["boxes"]:
                    raise ValueError("托盘箱数与箱索引不符")
                for idx in rack["movement_indices"]:
                    if type(idx) is not int or not 0 <= idx < len(movements) or idx in parent_by_box:
                        raise ValueError("托盘箱索引无效或重复")
                    mv = movements[idx]
                    if str(orders[mv[4]]["order_id"]) != str(rack["order"]) or mv[2] > rack["end"] + 1e-6:
                        raise ValueError("托盘箱订单或封托时间不符")
                    children_by_rack[r_idx].append(f"box-{idx+1}")
                    parent_by_box[idx] = f"pallet-{r_idx+1}"
                continue
            key = (str(rack.get("order", "")), rack.get("pal"), rack.get("rack"))
            pallet_boxes[key].append((rack["end"], r_idx, rack["boxes"]))
        for idx, mv in sorted(enumerate(movements), key=lambda pair: pair[1][2]):
            if idx in parent_by_box or len(mv) < 8 or not 0 <= mv[3] < len(routes) or not 0 <= mv[4] < len(orders):
                continue
            key = (str(orders[mv[4]].get("order_id", "")), routes[mv[3]].get("pal"), mv[6])
            queue = pallet_boxes[key]
            while queue and queue[0][0] < mv[2]:
                queue.popleft()
            if queue:
                _, r_idx, boxes = queue[0]
                children_by_rack[r_idx].append(f"box-{idx+1}")
                parent_by_box[idx] = f"pallet-{r_idx+1}"
                if len(children_by_rack[r_idx]) == boxes:
                    queue.popleft()
        for idx, mv in enumerate(movements):
            entry_t = float(mv[0])
            pick_t = float(mv[1])
            pack_t = float(mv[2])
            ri = int(mv[3]) if len(mv) > 3 else -1
            line_idx = int(mv[4]) if len(mv) > 4 else 0
            done_t = mv[7] if len(mv) > 7 else None
            row = orders[line_idx] if 0 <= line_idx < len(orders) else {}
            order_id = str(row.get("order_id", f"order-{line_idx + 1}"))
            sku = str(row.get("sku", ""))
            box_id = f"box-{idx + 1}"
            pal_id = routes[ri].get("pal", "palletizer") if 0 <= ri < len(routes) else "palletizer"

            if mode == "agv":
                emit(entry_t, box_id, "box", "origin", "enter_system", order_id=order_id, sku=sku)
                if done_t is not None:
                    emit(float(done_t), box_id, "box", "destination", "handover", order_id=order_id, sku=sku)
                continue
            depal = routes[ri].get("depal", "depalletizer") if 0 <= ri < len(routes) else "depalletizer"
            emit(entry_t, box_id, "box", depal, "enter_system", order_id=order_id, sku=sku)
            emit(pick_t, box_id, "box", pal_id, "station_start", order_id=order_id, sku=sku)
            emit(pack_t, box_id, "box", pal_id, "station_end", order_id=order_id, sku=sku, parent_id=parent_by_box.get(idx))
            if done_t is not None:
                emit(float(done_t), box_id, "box", "handover", "handover", order_id=order_id, sku=sku)

        for r_idx, rack in enumerate(racks):
            if rack.get("unfinished"):
                continue
            pallet_id = f"pallet-{r_idx + 1}"
            order_id = str(rack.get("order", ""))
            children = children_by_rack[r_idx]
            emit(
                float(rack.get("end", 0.0)),
                pallet_id,
                "pallet",
                str(rack.get("pal", "palletizer")),
                "pallet_closed",
                order_id=order_id,
                children_ids=children,
                details={"boxes": rack.get("boxes", len(children)), "rack": rack.get("rack")},
            )

    # Also include any explicit rework events recorded on trace (T05)
    for rw in trace.get("rework_events", []):
        emit(
            float(rw.get("time_s", 0.0)),
            str(rw["object_id"]),
            "box",
            str(rw.get("resource_id", "")),
            str(rw["action"]),
            order_id=str(rw.get("order_id", "")),
            sku=str(rw.get("sku", "")),
            details=dict(rw.get("details", {})),
        )

    for vehicle in trace.get("vehicles", []):
        for trip in vehicle.get("trips", []):
            for end, dock, wait, index in (("pickup", "dock", "pick_wait", 0), ("end", "drop_dock", "drop_wait", -1)):
                delay = trip.get(wait, 0)
                if delay > 0:
                    arrival = trip[end] - trip[dock]
                    emit(arrival, vehicle["id"], "agv", trip["loaded"][index], "port_wait",
                         order_id=trip.get("order_id") or "", details={"duration_s": delay, "until_s": arrival + delay})
            if trip.get("request", trip["start"]) < trip["start"]:
                emit(trip["request"], vehicle["id"], "agv", trip["mission"], "vehicle_wait",
                     details={"until_s": trip["start"], "duration_s": trip["start"] - trip["request"]})
            for key, action in (("start", "dispatch"), ("pickup", "pickup"), ("end", "dropoff")):
                emit(trip[key], vehicle["id"], "agv", trip["mission"], action,
                     order_id=trip.get("order_id") or "", sku=trip.get("sku") or "",
                     details={"cargo": trip.get("cargo"), "boxes": trip.get("boxes", 0)})
    events.sort(key=lambda e: e["time_s"])
    return {
        "source": source,
        "run_id": trace.get("run_id"),
        "event_count": len(events),
        "events": events,
        "uncovered_metrics": [],
    }


def extract_events_from_openflow3d(
    of3d_result: dict[str, Any],
    *,
    id_map: dict[str, Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Normalize OpenFlow3D 1.0.0 historyCSV rows into CAD2Sim unified event records."""
    of3d_to_cad = (id_map or of3d_result.get("id_map") or {}).get("of3d_to_cad2sim", {})
    rows = of3d_result.get("history_rows")
    if rows is None:
        return {
            "source": "engine-openflow3d",
            "run_id": run_id,
            "event_count": 0,
            "events": [],
            "uncovered_metrics": ["missing_history_rows: OpenFlow3D 未输出 historyCSV，无法证明逐箱工序经过"],
        }

    events: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, 1):
        t_val = float(row.get("t", 0.0))
        load_id = str(row.get("load", ""))
        kind = str(row.get("kind", "box"))
        node_raw = str(row.get("at", ""))
        node_name = str(of3d_to_cad.get(node_raw, node_raw))
        ev_raw = str(row.get("event", "")).lower()

        # Map OpenFlow3D history verbs to unified actions
        if ev_raw == "created":
            action = "enter_system"
        elif ev_raw == "consumed":
            action = "handover"
        elif ev_raw == "enter" and (node_raw.startswith("belt_") or node_raw.lower().startswith("track")):
            action = "enter_segment"
        elif ev_raw in ("enter", "arrive", "start", "in", "process_start"):
            action = "station_start"
        elif ev_raw in ("processed", "done", "complete", "finish", "out", "process_end"):
            action = "station_end"
        else:
            action = ev_raw or "visit"

        events.append(
            {
                "event_id": f"of3d-{idx:06d}",
                "time_s": round(t_val, 6),
                "object_id": load_id,
                "object_type": kind or "box",
                "order_id": (id_map or {}).get("order_id", ""),
                "sku": (id_map or {}).get("sku", ""),
                "resource_id": node_name,
                "action": action,
                "source": "engine-openflow3d",
                "parent_id": None,
                "children_ids": [],
                "details": {"raw_node": node_raw, "raw_event": row.get("event", "")},
            }
        )

    uncovered: list[str] = []
    if not events:
        uncovered.append("empty_history: 运行未产生任何物件历史事件，禁止用画面插值证明实际交接")

    return {
        "source": "engine-openflow3d",
        "run_id": run_id,
        "event_count": len(events),
        "events": events,
        "uncovered_metrics": uncovered,
    }


def get_events_page(
    events: list[dict[str, Any]],
    *,
    object_id: str | None = None,
    resource_id: str | None = None,
    order_id: str | None = None,
    action: str | None = None,
    t_min: float | None = None,
    t_max: float | None = None,
    limit: int = 500,
    offset: int = 0,
) -> dict[str, Any]:
    """Count matches without retaining more than the requested page."""
    total = 0
    if offset < 0 or limit < 1 or (t_min is not None and t_max is not None and t_min > t_max):
        raise ValueError("分页或时间范围无效")
    out: list[dict[str, Any]] = []
    for ev in events:
        if object_id and ev.get("object_id") != object_id:
            continue
        if resource_id and ev.get("resource_id") != resource_id:
            continue
        if order_id and ev.get("order_id") != order_id:
            continue
        if action and ev.get("action") != action:
            continue
        t = float(ev.get("time_s", 0.0))
        if t_min is not None and t < t_min:
            continue
        if t_max is not None and t > t_max:
            continue
        if offset <= total < offset + limit:
            out.append(ev)
        total += 1
    more = total > offset + len(out)
    return dict(events=out, total_matched=total, truncated=more, next_offset=offset + limit if more else None)


def get_events(events: list[dict[str, Any]], **filters) -> list[dict[str, Any]]:
    return get_events_page(events, **filters)["events"]


def trace_load(events: list[dict[str, Any]], object_id: str) -> dict[str, Any]:
    """Return ordered lifecycle timeline and parent/child relations for one load."""
    matched = [ev for ev in events if ev.get("object_id") == object_id]
    matched.sort(key=lambda e: (e["time_s"], e["event_id"]))
    parents = list(dict.fromkeys([ev["object_id"] for ev in events if object_id in (ev.get("children_ids") or [])]
                                 + [ev["parent_id"] for ev in matched if ev.get("parent_id")]))
    children = list(dict.fromkeys(ev["object_id"] for ev in events if ev.get("parent_id") == object_id))
    for ev in matched:
        for ch in ev.get("children_ids") or []:
            if ch not in children:
                children.append(ch)
    return {
        "object_id": object_id,
        "found": len(matched) > 0,
        "event_count": len(matched),
        "first_time_s": matched[0]["time_s"] if matched else None,
        "last_time_s": matched[-1]["time_s"] if matched else None,
        "visited_resources": [ev["resource_id"] for ev in matched],
        "parents": parents,
        "children": children,
        "events": matched,
    }


_EVIDENCE_WAIT_ACTIONS = {
    "port_wait": "port_occupied",
    "vehicle_wait": "vehicle_unavailable",
    "blocked": "downstream_blocked",
    "starved": "upstream_starved",
    "fault": "equipment_fault",
    "waiting_empty_pallet": "waiting_empty_pallet",
    "mutex_wait": "shared_segment_mutex_wait",
}


def explain_wait(
    events: list[dict[str, Any]],
    target_id: str,
    *,
    t_s: float | None = None,
    window_s: float = 30.0,
) -> dict[str, Any]:
    """Explain wait/delay for an object or resource, strictly separating event evidence from speculation."""
    related = [
        ev
        for ev in events
        if ev.get("object_id") == target_id or ev.get("resource_id") == target_id
    ]
    if window_s < 0:
        raise ValueError("时间窗口不能为负数")
    if t_s is not None:
        def distance(ev):
            return max(0, ev["time_s"] - t_s, t_s - (ev.get("details") or {}).get("until_s", ev["time_s"]))
        related = sorted((ev for ev in related if distance(ev) <= window_s), key=distance)
    else:
        related.sort(key=lambda e: (e["time_s"], e["event_id"]))

    evidenced_causes: list[dict[str, Any]] = []
    for ev in related:
        act = str(ev.get("action", ""))
        if act in _EVIDENCE_WAIT_ACTIONS:
            evidenced_causes.append(
                {
                    "basis": "event_evidence",
                    "cause": _EVIDENCE_WAIT_ACTIONS[act],
                    "time_s": ev["time_s"],
                    "event_id": ev["event_id"],
                    "resource_id": ev["resource_id"],
                    "object_id": ev["object_id"],
                    "details": ev.get("details", {}),
                }
            )

    if evidenced_causes:
        return {
            "target_id": target_id,
            "t_s": t_s,
            "evidence_backed": True,
            "primary_cause": evidenced_causes[0],
            "evidenced_causes": evidenced_causes,
            "speculative_clues": [],
            "nearby_events": related[:20],
        }

    return {
        "target_id": target_id,
        "t_s": t_s,
        "evidence_backed": False,
        "primary_cause": None,
        "evidenced_causes": [],
        "speculative_clues": [
            {
                "basis": "speculative_clue_only",
                "message": f"时间窗口内未记录 {target_id} 的显式阻塞/缺料/故障/互斥等待事件；高利用率仅作排查线索，不能直接断言根因。",
            }
        ],
        "nearby_events": related[:20],
    }


def inspect_issue(
    events: list[dict[str, Any]],
    checks_report: dict[str, Any],
    *,
    window_s: float = 15.0,
) -> dict[str, Any]:
    """Locate the earliest failing check anomaly and attach nearby events."""
    if window_s < 0:
        raise ValueError("时间窗口不能为负数")
    checks = checks_report.get("data", checks_report).get("checks")
    if not isinstance(checks, list) or not all(isinstance(c, dict) and "status" in c for c in checks):
        raise ValueError("请传入包含 checks 数组的审查结果")
    failing = [c for c in checks if c["status"] in ("fail", "unverified")]
    if not failing:
        return {"has_issue": False, "first_issue": None, "check_id": None, "status": None,
                "reason": "", "first_violation": {}, "nearby_events": []}
    first = min(failing, key=lambda c: (c["status"] != "fail",
                (c.get("first_violation") or {}).get("time_s", float("inf"))))
    fv = first.get("first_violation") or {}
    fields = ("object_id", "resource_id", "id", "vehicle_id", "order_id")
    ids = {fv[k] for k in fields if fv.get(k)}
    ids.update(a for a in fv.get("actors", []) if isinstance(a, str))
    t_s = fv.get("time_s")
    nearby = [e for e in events if (not ids or any(e.get(k) in ids for k in fields))
              and (t_s is None or abs(e["time_s"] - t_s) <= window_s)] if ids or t_s is not None else []
    if t_s is not None:
        nearby.sort(key=lambda e: abs(e["time_s"] - t_s))
    return {
        "has_issue": True, "first_issue": first,
        "check_id": first.get("check_id", first.get("id")),
        "status": first["status"],
        "reason": first.get("reason", ""),
        "first_violation": fv,
        "nearby_events": nearby[:20],
    }
