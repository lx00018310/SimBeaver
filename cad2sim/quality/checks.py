"""Independent Quality Checks strictly conforming to cad2sim/spec/check.schema.json.

Every check evaluates raw evidence independently of engine self-reported status.
Conclusions: pass | fail | warn | unverified | not_applicable.
"""

from __future__ import annotations

import math
from typing import Any

from cad2sim.core.validator import validate_document


def _make_check(
    *,
    check_id: str,
    group: str,
    status: str,
    severity: str,
    applicable_scope: str,
    required_evidence: list[str],
    expected: Any,
    actual: Any,
    violation_count: int,
    first_violation: dict[str, Any] | None = None,
    missing_evidence: list[str] | None = None,
    coverage: dict[str, int] | None = None,
    retest_command: str = "",
    reason: str = "",
    version: str = "1.0.0",
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "check_id": check_id,
        "version": version,
        "group": group,
        "status": status,
        "severity": severity,
        "applicable_scope": applicable_scope,
        "required_evidence": required_evidence,
        "expected": expected,
        "actual": actual,
        "violation_count": int(violation_count),
        "first_violation": first_violation,
    }
    if missing_evidence:
        result["missing_evidence"] = missing_evidence
    if coverage is not None:
        result["coverage"] = coverage
    if retest_command:
        result["retest_command"] = retest_command
    if reason:
        result["reason"] = reason
    issues = validate_document("check", result)
    if issues:
        raise ValueError(f"Check '{check_id}' violated check.schema.json: {issues[0].path} {issues[0].message}")
    return result


def check_required_sequence(
    events: list[dict[str, Any]] | None,
    required_sequence: list[str],
    *,
    expected_loads: int | None = None,
    scope: str = "run:events",
) -> dict[str, Any]:
    """Q04.required_sequence: Verify every load traverses required_sequence in strict order without duplicate handover."""
    if not required_sequence:
        return _make_check(
            check_id="Q04.required_sequence",
            group="Q04",
            status="not_applicable",
            severity="info",
            applicable_scope=scope,
            required_evidence=["events", "required_sequence"],
            expected=[],
            actual="no_required_sequence_declared",
            violation_count=0,
            reason="当前工程未声明必经工序序列",
        )
    if not events:
        return _make_check(
            check_id="Q04.required_sequence",
            group="Q04",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["events", "required_sequence"],
            missing_evidence=["events"],
            expected={"required_sequence": required_sequence},
            actual=None,
            violation_count=0,
            reason="缺少箱级事件轨迹，无法验证逐箱必经工序",
        )

    per_load_resources: dict[str, list[str]] = {}
    handover_counts: dict[str, int] = {}
    for ev in events:
        if ev.get("object_type") not in ("box", "case", "load", ""):
            continue
        oid = str(ev.get("object_id", ""))
        if not oid:
            continue
        res = str(ev.get("resource_id", ""))
        act = str(ev.get("action", ""))
        seq = per_load_resources.setdefault(oid, [])
        if act != "station_start" and res and (not seq or seq[-1] != res):
            seq.append(res)
        if act == "handover":
            handover_counts[oid] = handover_counts.get(oid, 0) + 1

    if not per_load_resources:
        return _make_check(
            check_id="Q04.required_sequence",
            group="Q04",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["events", "required_sequence"],
            missing_evidence=["box_events"],
            expected={"required_sequence": required_sequence},
            actual=0,
            violation_count=0,
            reason="事件流中不包含箱级物件记录",
        )

    violations: list[dict[str, Any]] = []
    for oid, observed in sorted(per_load_resources.items()):
        cursor = 0
        missing: list[str] = []
        for req in required_sequence:
            try:
                idx = observed.index(req, cursor)
                cursor = idx + 1
            except ValueError:
                missing.append(req)
        if missing:
            # Distinguish swapped order vs completely missing
            all_present = all(req in observed for req in required_sequence)
            violations.append(
                {
                    "object_id": oid,
                    "reason": "order_swapped" if all_present else "missing_required_step",
                    "missing_or_out_of_order": missing,
                    "observed_sequence": observed,
                }
            )
        elif handover_counts.get(oid, 0) > 1:
            violations.append(
                {
                    "object_id": oid,
                    "reason": "duplicate_handover",
                    "handover_count": handover_counts[oid],
                    "observed_sequence": observed,
                }
            )

    total = expected_loads if expected_loads is not None else len(per_load_resources)
    if total != len(per_load_resources):
        violations.append(dict(reason="load_count_mismatch", expected=total, observed=len(per_load_resources)))
    status = "pass" if not violations else "fail"
    return _make_check(
        check_id="Q04.required_sequence",
        group="Q04",
        status=status,
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["events", "required_sequence"],
        expected={"required_sequence": required_sequence, "no_duplicate_handover": True},
        actual={
            "checked_loads": len(per_load_resources),
            "violation_count": len(violations),
        },
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": len(per_load_resources), "total": max(total, len(per_load_resources))},
        retest_command="cad2sim tool call run_checks",
        reason="" if status == "pass" else f"共 {len(violations)} 个箱件未按必经顺序经过 {required_sequence}",
    )


def check_rework_limit(
    events: list[dict[str, Any]] | None,
    *,
    max_rework: int,
    reject_exit: str,
    scope: str = "run:rework",
) -> dict[str, Any]:
    """Q04.rework_limit: Verify rework retries never exceed max_rework and overflow exits to reject_exit."""
    if not events or not any(e.get("action") in ("check_failed", "check_passed", "rework", "rework_return", "reject_exit") for e in events):
        return _make_check(
            check_id="Q04.rework_limit",
            group="Q04",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["events", "max_rework", "reject_exit"],
            missing_evidence=["events"],
            expected={"max_rework": max_rework, "reject_exit": reject_exit},
            actual=None,
            violation_count=0,
            reason="缺少返工事件记录，无法核对返工上限与异常出口",
        )

    rework_counts: dict[str, int] = {}
    fail_counts: dict[str, int] = {}
    exits: dict[str, str] = {}
    for ev in events:
        oid = str(ev.get("object_id", ""))
        act = str(ev.get("action", ""))
        if act in ("rework", "rework_return"):
            rework_counts[oid] = rework_counts.get(oid, 0) + 1
        elif act == "check_failed":
            fail_counts[oid] = fail_counts.get(oid, 0) + 1
        elif act in ("reject_exit", "handover", "exit"):
            exits[oid] = str(ev.get("resource_id", ""))

    violations: list[dict[str, Any]] = []
    all_oids = sorted(set(rework_counts) | set(fail_counts) | set(exits))
    for oid in all_oids:
        rw = rework_counts.get(oid, 0)
        fails = fail_counts.get(oid, 0)
        ex = exits.get(oid, "")
        if rw > max_rework:
            violations.append(
                {
                    "object_id": oid,
                    "reason": "rework_exceeded_limit",
                    "rework_count": rw,
                    "max_rework": max_rework,
                }
            )
        elif fails > max_rework and ex != reject_exit:
            violations.append(
                {
                    "object_id": oid,
                    "reason": "overflow_not_routed_to_reject_exit",
                    "fail_count": fails,
                    "actual_exit": ex,
                    "expected_reject_exit": reject_exit,
                }
            )

    return _make_check(
        check_id="Q04.rework_limit",
        group="Q04",
        status="pass" if not violations else "fail",
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["events", "max_rework", "reject_exit"],
        expected={"max_rework": max_rework, "reject_exit": reject_exit},
        actual={"checked_loads": len(all_oids), "max_observed_rework": max(rework_counts.values(), default=0)},
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": len(all_oids), "total": len(all_oids)},
        reason="" if not violations else f"发现 {len(violations)} 个箱件违反返工上限或异常出口规则",
    )


def check_order_tail_closure(
    *,
    order_boxes: int,
    boxes_per_pallet: int,
    delivered_pallets: int | None,
    stranded_cases: int | None,
    allow_cross_order_mix: bool = False,
    scope: str = "run:order_closure",
) -> dict[str, Any]:
    """Q06.order_tail_closure: Verify finite orders close and hand over partial tail pallets with 0 stranded cases."""
    if (boxes_per_pallet is not None and boxes_per_pallet <= 0) or (order_boxes is not None and order_boxes < 0):
        raise ValueError("每托容量必须为正数，订单箱数不能为负")
    if None in (order_boxes, boxes_per_pallet, delivered_pallets, stranded_cases):
        return _make_check(
            check_id="Q06.order_tail_closure",
            group="Q06",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["order_boxes", "boxes_per_pallet", "delivered_pallets", "stranded_cases"],
            missing_evidence=[k for k, v in {"order_boxes": order_boxes, "boxes_per_pallet": boxes_per_pallet,
                              "delivered_pallets": delivered_pallets, "stranded_cases": stranded_cases}.items() if v is None],
            expected={"order_boxes": order_boxes, "boxes_per_pallet": boxes_per_pallet},
            actual=None,
            violation_count=0,
            reason="缺少交接托数或系统滞留箱数证据",
        )
    if allow_cross_order_mix:
        return _make_check(
            check_id="Q06.order_tail_closure",
            group="Q06",
            status="not_applicable",
            severity="info",
            applicable_scope=scope,
            required_evidence=["order_boxes", "boxes_per_pallet"],
            expected="cross_order_mix_allowed",
            actual={"delivered_pallets": delivered_pallets, "stranded_cases": stranded_cases},
            violation_count=0,
            reason="业务允许跨单混托，不要求单尾强制封托",
        )

    expected_full = order_boxes // boxes_per_pallet
    tail_boxes = order_boxes % boxes_per_pallet
    expected_pallets = math.ceil(order_boxes / boxes_per_pallet)
    violations: list[dict[str, Any]] = []
    if stranded_cases != 0:
        violations.append(
            {
                "reason": "tail_pallet_not_closed_cases_stranded",
                "stranded_cases": stranded_cases,
                "expected_tail_boxes": tail_boxes,
                "expected_pallets": expected_pallets,
                "delivered_pallets": delivered_pallets,
            }
        )
    if delivered_pallets != expected_pallets:
        violations.append(
            {
                "reason": "delivered_pallet_count_mismatch",
                "expected_pallets": expected_pallets,
                "expected_full_pallets": expected_full,
                "expected_tail_pallets": 1 if tail_boxes else 0,
                "delivered_pallets": delivered_pallets,
            }
        )

    return _make_check(
        check_id="Q06.order_tail_closure",
        group="Q06",
        status="pass" if not violations else "fail",
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["order_boxes", "boxes_per_pallet", "delivered_pallets", "stranded_cases"],
        expected={
            "order_boxes": order_boxes,
            "full_pallets": expected_full,
            "tail_pallets": 1 if tail_boxes else 0,
            "total_pallets": expected_pallets,
            "stranded_cases": 0,
        },
        actual={
            "delivered_pallets": delivered_pallets,
            "stranded_cases": stranded_cases,
        },
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": 1, "total": 1},
        reason=""
        if not violations
        else f"订单 {order_boxes} 箱应交接 {expected_pallets} 托（滞留 0 箱），实际交接 {delivered_pallets} 托、滞留 {stranded_cases} 箱",
    )


def _diff_nodes_and_fields(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Compute precise structural changes across OpenFlow3D or CAD2Sim documents."""
    diffs: list[dict[str, Any]] = []
    # OpenFlow3D scenario node-level diff
    if isinstance(before.get("nodes"), list) and isinstance(after.get("nodes"), list):
        b_nodes = {n["id"]: n for n in before["nodes"] if isinstance(n, dict) and "id" in n}
        a_nodes = {n["id"]: n for n in after["nodes"] if isinstance(n, dict) and "id" in n}
        if len(b_nodes) != len(before["nodes"]) or len(a_nodes) != len(after["nodes"]):
            raise ValueError("节点编号缺失或重复")
        for nid in sorted(set(b_nodes) - set(a_nodes)):
            diffs.append({"path": f"nodes.{nid}", "op": "remove", "before": b_nodes[nid], "after": None})
        for nid in sorted(set(a_nodes) - set(b_nodes)):
            diffs.append({"path": f"nodes.{nid}", "op": "add", "before": None, "after": a_nodes[nid]})
        for nid in sorted(set(b_nodes) & set(a_nodes)):
            bn, an = b_nodes[nid], a_nodes[nid]
            for k in sorted(set(bn) | set(an)):
                if k not in bn or k not in an or bn[k] != an[k]:
                    diffs.append({"path": f"nodes.{nid}.{k}", "op": "set", "before": bn.get(k), "after": an.get(k)})
        before = {k: v for k, v in before.items() if k != "nodes"}
        after = {k: v for k, v in after.items() if k != "nodes"}

    # Generic recursive dict diff
    def walk(b: Any, a: Any, prefix: str) -> None:
        if isinstance(b, dict) and isinstance(a, dict):
            for k in sorted(set(b) | set(a)):
                p = f"{prefix}.{k}" if prefix else str(k)
                if k not in a:
                    diffs.append({"path": p, "op": "remove", "before": b[k], "after": None})
                elif k not in b:
                    diffs.append({"path": p, "op": "add", "before": None, "after": a[k]})
                else:
                    walk(b[k], a[k], p)
        elif b != a:
            diffs.append({"path": prefix, "op": "set", "before": b, "after": a})

    walk(before, after, "")
    return diffs


def check_change_scope(
    before_doc: dict[str, Any] | None,
    after_doc: dict[str, Any] | None,
    allowed_changes: list[str],
    *,
    scope: str = "revision:diff",
) -> dict[str, Any]:
    """Q07.change_scope: Verify every actual structural diff lies strictly inside allowed_changes."""
    if before_doc is None or after_doc is None:
        return _make_check(
            check_id="Q07.change_scope",
            group="Q07",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["before_doc", "after_doc", "allowed_changes"],
            missing_evidence=["before_doc/after_doc"],
            expected={"allowed_changes": allowed_changes},
            actual=None,
            violation_count=0,
            reason="缺少修改前后快照，无法核对变更范围",
        )

    diffs = _diff_nodes_and_fields(before_doc, after_doc)
    allowed_set = set(allowed_changes)
    out_of_scope = [d for d in diffs if d["path"] not in allowed_set]
    return _make_check(
        check_id="Q07.change_scope",
        group="Q07",
        status="pass" if not out_of_scope else "fail",
        severity="blocker" if out_of_scope else "info",
        applicable_scope=scope,
        required_evidence=["before_doc", "after_doc", "allowed_changes"],
        expected={"allowed_changes": allowed_changes},
        actual={
            "total_changes": len(diffs),
            "out_of_scope_count": len(out_of_scope),
            "changed_paths": [d["path"] for d in diffs],
        },
        violation_count=len(out_of_scope),
        first_violation=out_of_scope[0] if out_of_scope else None,
        coverage={"checked": len(diffs), "total": len(diffs)},
        reason=""
        if not out_of_scope
        else f"发现 {len(out_of_scope)} 项越界改动（总改动 {len(diffs)} 项），首例：{out_of_scope[0]['path']}",
    )


def check_replay_consistency(
    frames: list[dict[str, Any]] | None,
    events: list[dict[str, Any]] | None,
    *,
    sample_times: list[float] | None = None,
    scope: str = "deliver:replay",
    target_boxes: int | None = None,
) -> dict[str, Any]:
    """Q08.replay_consistency: Verify replay cumulative handovers match event-log handovers at sampled times."""
    if not frames or not events:
        return _make_check(
            check_id="Q08.replay_consistency",
            group="Q08",
            status="unverified",
            severity="error",
            applicable_scope=scope,
            required_evidence=["frames", "events"],
            missing_evidence=["frames" if not frames else "events"],
            expected="frame.delivered == count(handover events <= t)",
            actual=None,
            violation_count=0,
            reason="缺少回放帧或事件轨迹，无法验证画面与事件一致",
        )

    from bisect import bisect_right
    handover_times = sorted(float(e["time_s"]) for e in events if e.get("action") == "handover")
    entries = sorted(float(e["time_s"]) for e in events if e.get("action") == "enter_system")
    if not sample_times:
        sampled = frames
    else:
        sampled = []
        for st in sample_times:
            nearest = min(frames, key=lambda f: abs(float(f["t"]) - st))
            sampled.append(nearest)

    violations: list[dict[str, Any]] = []
    for fr in sampled:
        t = float(fr["t"])
        frame_deliv = fr.get("delivered")
        ev_deliv = bisect_right(handover_times, t)
        balance = {}
        if target_boxes is not None:
            admitted = bisect_right(entries, t)
            balance = dict(remaining=target_boxes-admitted, in_transit=admitted-ev_deliv)
        if frame_deliv != ev_deliv or any(fr.get(k) != v for k,v in balance.items()):
            violations.append(
                {
                    "time_s": t,
                    "frame_delivered": frame_deliv,
                    "event_delivered": ev_deliv,
                    "expected_balance": balance,
                    "frame_balance": {k:fr.get(k) for k in balance},
                }
            )

    return _make_check(
        check_id="Q08.replay_consistency",
        group="Q08",
        status="pass" if not violations else "fail",
        severity="error" if violations else "info",
        applicable_scope=scope,
        required_evidence=["frames", "events"],
        expected="frame.delivered == event_handovers(t)",
        actual={"sampled_points": len(sampled), "mismatches": len(violations)},
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": len(sampled), "total": len(sampled)},
        reason="" if not violations else f"回放有 {len(violations)} 个时刻数量与事件不一致",
    )


def check_capability_coverage(
    required_capabilities: list[str],
    engine_capabilities: dict[str, Any] | None,
    *,
    scope: str = "engine:coverage",
) -> dict[str, Any]:
    """Q09.capability_coverage: Verify the selected engine genuinely supports all required process rules."""
    if not required_capabilities:
        return _make_check(
            check_id="Q09.capability_coverage",
            group="Q09",
            status="not_applicable",
            severity="info",
            applicable_scope=scope,
            required_evidence=["required_capabilities", "engine_capabilities"],
            expected=[],
            actual="no_special_capabilities_required",
            violation_count=0,
        )
    if not engine_capabilities:
        return _make_check(
            check_id="Q09.capability_coverage",
            group="Q09",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["required_capabilities", "engine_capabilities"],
            missing_evidence=["engine_capabilities"],
            expected=required_capabilities,
            actual=None,
            violation_count=0,
            reason="缺少引擎能力声明",
        )
    supports = engine_capabilities.get("supports", {})
    unsupported = [cap for cap in required_capabilities if not supports.get(cap, False)]
    return _make_check(
        check_id="Q09.capability_coverage",
        group="Q09",
        status="pass" if not unsupported else "fail",
        severity="blocker" if unsupported else "info",
        applicable_scope=scope,
        required_evidence=["required_capabilities", "engine_capabilities"],
        expected={"required": required_capabilities},
        actual={"engine_id": engine_capabilities.get("engine_id"), "unsupported": unsupported},
        violation_count=len(unsupported),
        first_violation={"unsupported_capability": unsupported[0]} if unsupported else None,
        coverage={"checked": len(required_capabilities), "total": len(required_capabilities)},
        reason="" if not unsupported else f"所选引擎不支持必需能力：{', '.join(unsupported)}",
    )


def check_requirements_traceability(
    requirements: list[dict[str, Any]] | None,
    *,
    scope: str = "project:requirements",
) -> dict[str, Any]:
    """Q01.requirements_traceability: Verify every required requirement is implemented or explicitly excluded."""
    if requirements is None:
        return _make_check(
            check_id="Q01.requirements_traceability",
            group="Q01",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["requirements"],
            missing_evidence=["requirements"],
            expected="all required items implemented or explicitly excluded",
            actual=None,
            violation_count=0,
            reason="缺少需求台账，无法核验需求覆盖情况",
        )
    if not requirements:
        return _make_check(
            check_id="Q01.requirements_traceability",
            group="Q01",
            status="not_applicable",
            severity="info",
            applicable_scope=scope,
            required_evidence=["requirements"],
            expected=[],
            actual="empty_ledger",
            violation_count=0,
        )
    unresolved = [r for r in requirements if r.get("status") in ("pending_confirmation", "unsupported")]
    return _make_check(
        check_id="Q01.requirements_traceability",
        group="Q01",
        status="pass" if not unresolved else "fail",
        severity="blocker" if unresolved else "info",
        applicable_scope=scope,
        required_evidence=["requirements"],
        expected={"unresolved_count": 0},
        actual={"total": len(requirements), "unresolved": len(unresolved)},
        violation_count=len(unresolved),
        first_violation=unresolved[0] if unresolved else None,
        coverage={"checked": len(requirements), "total": len(requirements)},
        reason="" if not unresolved else f"仍有 {len(unresolved)} 条需求处于待确认或不支持状态",
    )


def _segment_hit(p1, p2, box, pad):
    """Clip the segment to both coordinate intervals and return the first contact."""
    lo, hi = 0.0, 1.0
    for i in (0, 1):
        lower, upper = box[i] - pad, box[i+2] + pad
        delta = p2[i] - p1[i]
        if not delta:
            if not lower <= p1[i] <= upper:
                return None
            continue
        a, b = (lower - p1[i]) / delta, (upper - p1[i]) / delta
        lo, hi = max(lo, min(a, b)), min(hi, max(a, b))
        if lo > hi:
            return None
    return [p1[i] + lo * (p2[i] - p1[i]) for i in (0, 1)]


def check_spatial_clearance(
    layout: dict[str, Any] | None,
    *,
    no_go_boxes: list[dict[str, Any]] | None = None,
    vehicle_width_m: float | None = None,
    scope: str = "layout:spatial",
) -> dict[str, Any]:
    """Q02.spatial_clearance: Check conveyor/road segments against no-go zones; require vehicle width for clearance."""
    if not layout:
        return _make_check(
            check_id="Q02.spatial_clearance",
            group="Q02",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["layout", "vehicle_width_m"],
            missing_evidence=["layout"],
            expected="no segment enters no-go zone",
            actual=None,
            violation_count=0,
            reason="缺少布局几何，无法进行空间净空审查",
        )
    if vehicle_width_m is None:
        return _make_check(
            check_id="Q02.spatial_clearance",
            group="Q02",
            status="unverified",
            severity="error",
            applicable_scope=scope,
            required_evidence=["layout", "vehicle_width_m"],
            missing_evidence=["vehicle_width_m"],
            expected="vehicle_width_m provided",
            actual=None,
            violation_count=0,
            reason="缺少车宽（vehicle_width_m）参数，禁止声称已验证整车净空",
        )
    boxes = no_go_boxes or []
    unit_m = float(layout.get("unit_m", 0.001))
    pad_raw = (float(vehicle_width_m) * 0.5) / unit_m if unit_m > 0 else 0.0
    violations: list[dict[str, Any]] = []
    # Check entire road and conveyor segments against no-go boxes
    nodes = {n["id"]: [float(n["x"]), float(n["y"])] for n in layout.get("road_network", {}).get("nodes", [])}
    for e in layout.get("road_network", {}).get("edges", []):
        p1, p2 = nodes.get(e["from"]), nodes.get(e["to"])
        if not p1 or not p2:
            continue
        for b in boxes:
            bbox = b["bbox"]
            if (contact := _segment_hit(p1, p2, bbox, pad_raw)) is not None:
                violations.append(
                    {"object_pair": [f"{e['from']}->{e['to']}", b.get("id", "no_go")], "point": contact, "reason": "road_enters_no_go_zone"}
                )
    for cv in layout.get("conveyors", []):
        p1, p2 = cv["start"], cv["end"]
        for b in boxes:
            bbox = b["bbox"]
            if (contact := _segment_hit(p1, p2, bbox, 0.0)) is not None:
                violations.append({"object_pair": [cv["id"], b.get("id", "no_go")], "point": contact, "reason": "conveyor_enters_no_go_zone"})

    return _make_check(
        check_id="Q02.spatial_clearance",
        group="Q02",
        status="pass" if not violations else "fail",
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["layout", "vehicle_width_m", "no_go_boxes"],
        expected={"collisions": 0, "vehicle_width_m": vehicle_width_m},
        actual={"collisions": len(violations)},
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": len(boxes), "total": len(boxes)},
        reason="" if not violations else f"发现 {len(violations)} 处通道/输送段侵入禁区或柱位",
    )


def check_topology_connectivity(
    layout: dict[str, Any] | None,
    *,
    scope: str = "layout:topology",
) -> dict[str, Any]:
    """Q03.topology_connectivity: Detect opposed/reversed segments, crossings, and isolated segments."""
    from cad2sim.core.spatial import analyze_connections

    if not layout:
        return _make_check(
            check_id="Q03.topology_connectivity",
            group="Q03",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["layout"],
            missing_evidence=["layout"],
            expected="directed connectivity valid",
            actual=None,
            violation_count=0,
            reason="缺少布局数据，无法检查拓扑连通性",
        )
    topo = analyze_connections(layout)
    violations: list[dict[str, Any]] = []
    for hc in topo["head_on_conflicts"]:
        violations.append({"reason": "opposed_direction_reversal", **hc})
    for cr in topo["crossings"]:
        violations.append({"reason": "unmodeled_conveyor_crossing", **cr})
    for iso in topo["isolated_segments"]:
        violations.append({"reason": "isolated_segment", "id": iso})

    return _make_check(
        check_id="Q03.topology_connectivity",
        group="Q03",
        status="pass" if not violations else "fail",
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["layout"],
        expected={"head_on_conflicts": 0, "crossings": 0, "isolated_segments": 0},
        actual={
            "head_on_conflicts": len(topo["head_on_conflicts"]),
            "crossings": len(topo["crossings"]),
            "isolated_segments": len(topo["isolated_segments"]),
        },
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": topo["conveyor_count"], "total": topo["conveyor_count"]},
        reason="" if not violations else f"拓扑检查发现 {len(violations)} 处反向/交叉/孤立连接异常",
    )


def check_time_and_resource(
    events: list[dict[str, Any]] | None,
    *,
    mutex_reservations: list[tuple[float, float, str]] | None = None,
    scope: str = "run:time_resource",
) -> dict[str, Any]:
    """Q05.time_and_resource: Verify monotonic timestamps and zero overlapping reservations on shared mutex."""
    if not events and mutex_reservations is None:
        return _make_check(
            check_id="Q05.time_and_resource",
            group="Q05",
            status="unverified",
            severity="blocker",
            applicable_scope=scope,
            required_evidence=["events"],
            missing_evidence=["events"],
            expected="monotonic times and mutex capacity <= 1",
            actual=None,
            violation_count=0,
            reason="缺少事件或互斥占用区间，无法核查时间与资源容量",
        )
    violations: list[dict[str, Any]] = []
    if events:
        prev_t = -1.0
        for ev in events:
            import math
            t = ev.get("time_s")
            if type(t) not in (float, int) or not math.isfinite(t) or t < 0:
                violations.append({"reason": "invalid_timestamp", "event_id": ev.get("event_id")})
                continue
            if t < prev_t - 1e-6:
                violations.append({"reason": "non_monotonic_timestamp", "event_id": ev.get("event_id"), "time_s": t, "prev_time_s": prev_t})
            prev_t = max(prev_t, t)
    if mutex_reservations:
        for start, end, actor in mutex_reservations:
            if not 0 <= start < end:
                violations.append({"reason": "invalid_mutex_interval", "actor": actor})
        ordered = sorted(mutex_reservations, key=lambda x: (x[0], x[1]))
        for i in range(len(ordered) - 1):
            s1, e1, a1 = ordered[i]
            s2, e2, a2 = ordered[i + 1]
            if s2 < e1 - 1e-6:
                violations.append(
                    {
                        "reason": "shared_mutex_overlap",
                        "actors": [a1, a2],
                        "overlap_interval": [s2, min(e1, e2)],
                    }
                )
    return _make_check(
        check_id="Q05.time_and_resource",
        group="Q05",
        status="pass" if not violations else "fail",
        severity="blocker" if violations else "info",
        applicable_scope=scope,
        required_evidence=["events"],
        expected={"violations": 0},
        actual={"violations": len(violations)},
        violation_count=len(violations),
        first_violation=violations[0] if violations else None,
        coverage={"checked": len(events or []) + len(mutex_reservations or []), "total": len(events or []) + len(mutex_reservations or [])},
        reason="" if not violations else f"发现 {len(violations)} 处时间单调性或共享通道互斥冲突",
    )


REGISTERED_CHECKS = [
    {"check_id": "Q01.requirements_traceability", "group": "Q01", "title_zh": "需求来源与落实状态追溯核查"},
    {"check_id": "Q02.spatial_clearance", "group": "Q02", "title_zh": "空间净空与禁区冲突核查"},
    {"check_id": "Q03.topology_connectivity", "group": "Q03", "title_zh": "有向拓扑连通与等长反向核查"},
    {"check_id": "Q04.required_sequence", "group": "Q04", "title_zh": "逐箱必经工序与顺序核查"},
    {"check_id": "Q04.rework_limit", "group": "Q04", "title_zh": "返工上限与异常出口核查"},
    {"check_id": "Q05.time_and_resource", "group": "Q05", "title_zh": "时间单调性与共享资源互斥核查"},
    {"check_id": "Q06.order_tail_closure", "group": "Q06", "title_zh": "有限订单尾托封托与交接守恒核查"},
    {"check_id": "Q07.change_scope", "group": "Q07", "title_zh": "局部变更范围与防越界核查"},
    {"check_id": "Q08.replay_consistency", "group": "Q08", "title_zh": "回放累计交接数与事件流一致核查"},
    {"check_id": "Q04.route_execution", "group":"Q04", "title_zh":"按运行快照复核逐箱路径及工序"},
    {"check_id": "Q05.station_capacity", "group":"Q05", "title_zh":"工位并行、节拍、停机和箱距"},
    {"check_id": "Q06.order_balance", "group":"Q06", "title_zh":"班次交接与订单数量核查"},
    {"check_id": "Q09.capability_coverage", "group": "Q09", "title_zh": "引擎能力覆盖与未建模约束核查"},
]


def list_checks() -> list[dict[str, Any]]:
    audit = {"Q04.route_execution", "Q05.station_capacity", "Q06.order_balance", "Q06.shipping"}
    rows = REGISTERED_CHECKS + [{"check_id": "Q06.shipping", "group": "Q06", "title_zh": "整车出货交接"}]
    return [dict(row, tool_id="audit_run" if row["check_id"] in audit else "run_checks") for row in rows]


def summarize_checks(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute 5-dimension report without weighted scores masking critical failures."""
    dim_map = {
        "Q01": "data_coverage",
        "Q02": "model_validity",
        "Q03": "model_validity",
        "Q04": "business_compliance",
        "Q05": "run_trustworthiness",
        "Q06": "business_compliance",
        "Q07": "model_validity",
        "Q08": "visual_consistency",
        "Q09": "run_trustworthiness",
    }
    dims: dict[str, list[str]] = {
        "data_coverage": [],
        "model_validity": [],
        "business_compliance": [],
        "run_trustworthiness": [],
        "visual_consistency": [],
    }
    for r in results:
        d = dim_map.get(r["group"], "run_trustworthiness")
        dims[d].append(r["status"])

    def agg(statuses: list[str]) -> str:
        if not statuses:
            return "not_applicable"
        if "fail" in statuses:
            return "fail"
        if "unverified" in statuses:
            return "unverified"
        if "warn" in statuses:
            return "warn"
        if all(s == "not_applicable" for s in statuses):
            return "not_applicable"
        return "pass"

    dimensions = {k: agg(v) for k, v in dims.items()}
    blocking_failures = [
        r["check_id"]
        for r in results
        if r["status"] in ("fail", "unverified") and r["severity"] in ("blocker", "error")
    ]
    return {
        "overall_status": "fail" if blocking_failures else (agg([r["status"] for r in results]) if results else "unverified"),
        "blocking_failures": blocking_failures,
        "dimensions": dimensions,
        "counts": {
            "total": len(results),
            "pass": sum(1 for r in results if r["status"] == "pass"),
            "fail": sum(1 for r in results if r["status"] == "fail"),
            "warn": sum(1 for r in results if r["status"] == "warn"),
            "unverified": sum(1 for r in results if r["status"] == "unverified"),
            "not_applicable": sum(1 for r in results if r["status"] == "not_applicable"),
        },
    }


def run_checks(spec: dict[str, Any]) -> dict[str, Any]:
    """Execute requested independent checks without short-circuiting unrelated checks."""
    results: list[dict[str, Any]] = []
    if "requirements" in spec:
        results.append(check_requirements_traceability(spec.get("requirements")))
    if "spatial_clearance" in spec:
        sc = spec["spatial_clearance"]
        results.append(
            check_spatial_clearance(
                sc.get("layout", spec.get("layout")),
                no_go_boxes=sc.get("no_go_boxes"),
                vehicle_width_m=sc.get("vehicle_width_m"),
            )
        )
    if "topology_connectivity" in spec:
        tc = spec["topology_connectivity"]
        lay = tc.get("layout", spec.get("layout")) if isinstance(tc, dict) else spec.get("layout")
        results.append(check_topology_connectivity(lay))
    if "required_sequence" in spec:
        results.append(
            check_required_sequence(
                spec.get("events"),
                list(spec["required_sequence"]),
                expected_loads=spec.get("expected_loads"),
            )
        )
    if "rework" in spec:
        rw = spec["rework"]
        results.append(
            check_rework_limit(
                spec.get("events"),
                max_rework=int(rw["max_rework"]),
                reject_exit=str(rw["reject_exit"]),
            )
        )
    if "time_and_resource" in spec:
        tr = spec["time_and_resource"]
        results.append(
            check_time_and_resource(
                tr.get("events", spec.get("events")),
                mutex_reservations=tr.get("mutex_reservations"),
            )
        )
    if "order_tail_closure" in spec:
        ot = spec["order_tail_closure"]
        results.append(
            check_order_tail_closure(
                order_boxes=ot.get("order_boxes"),
                boxes_per_pallet=ot.get("boxes_per_pallet"),
                delivered_pallets=ot.get("delivered_pallets"),
                stranded_cases=ot.get("stranded_cases"),
                allow_cross_order_mix=bool(ot.get("allow_cross_order_mix", False)),
            )
        )
    if "change_scope" in spec:
        cs = spec["change_scope"]
        results.append(
            check_change_scope(
                cs.get("before_doc"),
                cs.get("after_doc"),
                list(cs.get("allowed_changes", [])),
            )
        )
    if "replay_consistency" in spec:
        rc = spec["replay_consistency"]
        results.append(
            check_replay_consistency(
                rc.get("frames"),
                rc.get("events", spec.get("events")),
                sample_times=rc.get("sample_times"),
                target_boxes=rc.get("target_boxes"),
            )
        )
    if "capability_coverage" in spec:
        cc = spec["capability_coverage"]
        results.append(
            check_capability_coverage(
                list(cc.get("required_capabilities", [])),
                cc.get("engine_capabilities"),
            )
        )

    return {
        "checks": results,
        "summary": summarize_checks(results),
    }


def tail_evidence(events, expected):
    """Only pallets with known children and observed handovers count as delivered."""
    closed = [e for e in events if e["action"] == "pallet_closed"]
    handed = {e["object_id"] for e in events if e["action"] == "handover" and e["object_type"] == "box"}
    children = [child for e in closed for child in e["children_ids"]]
    complete = (bool(closed) and len(children) == len(set(children)) and
                all(len(e["children_ids"]) == e["details"]["boxes"] for e in closed))
    if complete and (handed - set(children) or len(handed) != sum(
            e["action"] == "handover" and e["object_type"] == "box" for e in events)):
        raise ValueError("检测到无法关联托盘的交接或重复交接")
    return dict(expected,
                delivered_pallets=sum(set(e["children_ids"]) <= handed for e in closed) if complete else None,
                stranded_cases=expected["order_boxes"] - len(handed) if complete else None)


def audit_requirements(requirements, events):
    checks = []
    for req in requirements:
        if req["status"] == "excluded":
            continue
        expected = req["expected"]
        method = req["check_method"]
        if method == "Q04.required_sequence" and isinstance(expected, list) and all(isinstance(v, str) for v in expected):
            result = check_required_sequence(events, expected)
        elif method == "Q06.order_tail_closure" and isinstance(expected, dict):
            oid = expected.get("order_id")
            if not oid or not all(isinstance(expected.get(k), int) and expected[k] > 0
                                  for k in ("order_boxes", "boxes_per_pallet")):
                raise ValueError("订单闭合需要明确的订单号、箱数和托容量")
            counts = {k:expected[k] for k in ("order_boxes", "boxes_per_pallet")}
            result = check_order_tail_closure(**tail_evidence([e for e in events if e["order_id"] == oid], counts))
        else:
            raise ValueError(f"需求 {req['req_id']} 未配置可执行的验收条件")
        if result["status"] != "pass":
            raise ValueError(f"需求 {req['req_id']} 未通过 {method} {result.get('first_violation') or result.get('reason')}")
        checks.append(dict(req_id=req["req_id"], result=result))
    return checks
