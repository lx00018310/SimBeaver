"""Directed SKU paths with no intermediate accumulation.

Reserve a complete path before release. A blocked segment, full work cell
or scheduled break holds the box upstream at the source.
"""

from __future__ import annotations

import math
from bisect import bisect_left, insort
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

from cad2sim.kernel.topology import require

Name = Annotated[str, Field(min_length=1)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class PathRule(Strict):
    segments: list[Name] = Field(min_length=1)
    skus: list[Name] = []


class Operation(Strict):
    name: Name
    after: Name | PositiveInt
    seconds: PositiveFloat
    parallel: int = Field(default=1, ge=1, le=256)
    pauses: list[list[float]] = []


class Rules(Strict):
    paths: list[PathRule] = []
    operations: list[Operation] = []


def compile_operations(belts, params, rules):
    rules = Rules(**rules)
    by_id = {b["id"]: b for b in belts}
    if not rules.paths:
        following = {tuple(b["start"]): b for b in belts}
        heads = set(following) - {tuple(b["end"]) for b in belts}
        require(
            len(following) == len(belts) and len(heads) == 1,
            "连续输送需一条有向链，存在分支时请按 SKU 指定 paths",
        )
        current = heads.pop()
        ids = []
        while current in following:
            belt = following.pop(current)
            ids.append(belt["id"])
            current = tuple(belt["end"])
        require(not following, "输送中心线断开或分叉，请核对端点和方向")
        rules.paths = [PathRule(segments=ids)]
    seen, used = set(), set()
    default = False
    routes = []
    for path in rules.paths:
        ids = path.segments
        require(len(set(ids)) == len(ids) and all(i in by_id for i in ids), "路径含有重复或不存在的输送段")
        require(
            len(set(path.skus)) == len(path.skus) and not seen.intersection(path.skus),
            "同一 SKU 不能分配到多条路径",
        )
        require(path.skus or not default, "只能有一条未指定 SKU 的默认路径")
        seen.update(path.skus)
        used.update(ids)
        default = default or not path.skus
        points = [by_id[ids[0]]["start"]]
        for i in ids:
            b = by_id[i]
            require(points[-1] == b["start"], f"路径在 {i} 处断开或方向不对")
            points.append(b["end"])
        routes.append(dict(points=points, segments=ids, skus=path.skus, operations=[]))
    require(set(by_id) == used, "存在未分配路径的输送段，请补充路径或忽略无关图元")
    needed = {r["sku"] for r in params["demand"].get("orders", []) if r.get("flow", "pick") == "pick"}
    require(default or needed and needed <= seen, "请为所有订单 SKU 指定路径，或提供默认路径")
    for op in rules.operations:
        key = op.after
        if type(key) is int:
            require(
                len(routes) == 1 and key <= len(routes[0]["segments"]),
                "多路径请使用输送段 ID，单路径序号不能超过总段数",
            )
            key = routes[0]["segments"][key - 1]
        require(key in used, f"{op.name} 指定的输送段不存在")
        require(
            all(len(pair) == 2 and 0 <= pair[0] < pair[1] for pair in op.pauses),
            "停机时间需为起止秒数数组，结束须晚于开始",
        )
        for route in routes:
            if key in route["segments"]:
                route["operations"].append(dict(op.model_dump(), after=key, point=by_id[key]["end"]))
    return routes


def schedule_paths(rows, routes, physical, unit, shift, factor=1.0):
    speed = physical["conveyor_speed_mps"] * factor
    headway = physical["item_pitch_m"] / speed
    lookup, default = {}, None
    resources = {}
    plans = []
    for index, r in enumerate(routes):
        if not r["skus"]:
            default = index
        lookup.update(dict.fromkeys(r["skus"], index))
        offset = 0
        reservations = []
        steps = []
        for j, key in enumerate(r["segments"]):
            lane = resources.setdefault((key, 0), [[]])
            reservations.append((lane, offset, headway, []))
            a, b = r["points"][j : j + 2]
            t = math.dist(a, b) * unit / speed
            steps.append([offset, offset + t, a, b])
            offset += t
            ops = [op for op in r["operations"] if op["after"] == key]
            for k, op in enumerate(ops, 1):
                slots = resources.setdefault((key, k), [[] for _ in range(op["parallel"])])
                seconds = op["seconds"] / factor
                reservations.append((slots, offset, seconds, op["pauses"]))
                steps.append([offset, offset + seconds, b, b, op["name"]])
                offset += seconds
        r.update(steps=steps, travel=offset)
        plans.append(reservations)

    moves = []
    def available(intervals, at, span):
        i = max(0, bisect_left(intervals, (at,)) - 1)
        while i < len(intervals):
            a, b = intervals[i]
            if at + span <= a + 1e-9:
                break
            at = max(at, b)
            i += 1
        return at

    next_entry = {}
    for line, row in enumerate(rows):
        ri = lookup.get(row["sku"], default)
        entry = routes[ri]["segments"][0]
        start = max(next_entry.get(entry, 0), row.get("release_minute", 0) * 60 + headway)
        for _ in range(row["boxes"]):
            while start <= shift:
                holds = []
                prior = start
                for slots, offset, span, pauses in plans[ri]:
                    at = start + offset
                    slot_time, idx = min((available(slot, at, span), i) for i, slot in enumerate(slots))
                    start = max(start, slot_time - offset)
                    for a, b in pauses:
                        if start < b - offset and start > a - offset - span:
                            start = b - offset
                    holds.append((slots[idx], offset, span))
                if start <= prior + 1e-9:
                    break
            if start > shift:
                break
            for slot, offset, span in holds:
                insort(slot, (start + offset, start + offset + span))
            finish = start + routes[ri]["travel"]
            moves.append([start, finish, finish, ri, line, 0, 0, finish])
            start += headway
            next_entry[entry] = start
    return moves


def validate_rework_spec(spec: dict) -> dict:
    """Validate rework loop specification; missing criteria/route/exit must block execution."""
    missing: list[str] = []
    if not spec.get("trigger_station"):
        missing.append("trigger_station（触发返工的判定工位）")
    if not spec.get("return_to"):
        missing.append("return_to（返工回流目标工位或路线）")
    if not spec.get("reject_exit"):
        missing.append("reject_exit（超过返工上限后的异常出口）")
    if type(spec.get("max_rework")) is not int or spec["max_rework"] < 0:
        missing.append("max_rework（非负整数返工上限）")
    if not spec.get("fail_rule") and spec.get("fail_sequence") is None:
        missing.append("fail_rule / fail_sequence（失败判定条件或确定性失败序列）")

    if missing:
        return {
            "status": "needs_confirmation",
            "ready": False,
            "missing": missing,
            "reason": "返工规则缺少必要字段，不得凭空假定回流路线或异常出口：" + "、".join(missing),
        }
    return {"status": "ok", "ready": True, "missing": [], "reason": ""}


def simulate_rework_loop(
    *,
    boxes: int,
    scan_s: float = 2.0,
    weigh_s: float = 3.0,
    rework_return_s: float = 4.0,
    max_rework: int = 2,
    reject_exit: str = "reject_chute",
    fail_sequence: dict[str, list[bool]] | None = None,
    return_to: str = "扫码",
    trigger_station: str = "称重",
) -> dict:
    """Deterministic rework loop simulator with bounded retries and reject exit (zero infinite loops).

    fail_sequence maps box_id (e.g. 'box-1') to a list of booleans where True means check failed on that attempt.
    """
    check = validate_rework_spec(
        {
            "trigger_station": trigger_station,
            "return_to": return_to,
            "reject_exit": reject_exit,
            "max_rework": max_rework,
            "fail_sequence": fail_sequence if fail_sequence is not None else {},
        }
    )
    if not check["ready"]:
        raise ValueError(check["reason"])

    fail_map = fail_sequence or {}
    events: list[dict] = []
    eid = 0
    delivered = 0
    rejected = 0
    total_reworks = 0

    def emit(t: float, oid: str, res: str, act: str, details: dict | None = None) -> None:
        nonlocal eid
        eid += 1
        events.append(
            {
                "event_id": f"rw-{eid:06d}",
                "time_s": round(t, 6),
                "object_id": oid,
                "object_type": "box",
                "order_id": "rework-order",
                "sku": "SKU-RW",
                "resource_id": res,
                "action": act,
                "source": "engine-native",
                "parent_id": None,
                "children_ids": [],
                "details": details or {},
            }
        )

    for i in range(1, boxes + 1):
        oid = f"box-{i}"
        t = (i - 1) * 0.5
        emit(t, oid, "source", "enter_system")
        seq = list(fail_map.get(oid, []))
        reworks = 0
        attempt = 0
        while True:
            # Traverse return_to (scan) -> trigger_station (weigh)
            emit(t, oid, return_to, "station_start", {"attempt": attempt + 1})
            t += scan_s
            emit(t, oid, return_to, "station_end", {"attempt": attempt + 1})
            emit(t, oid, trigger_station, "station_start", {"attempt": attempt + 1})
            t += weigh_s
            emit(t, oid, trigger_station, "station_end", {"attempt": attempt + 1})

            failed = bool(seq[attempt]) if attempt < len(seq) else False
            attempt += 1
            if not failed:
                emit(t, oid, "sink", "handover", {"reworks": reworks})
                delivered += 1
                break
            emit(t, oid, trigger_station, "check_failed", {"attempt": attempt, "reworks": reworks})
            if reworks < max_rework:
                reworks += 1
                total_reworks += 1
                emit(t, oid, return_to, "rework_return", {"rework_index": reworks})
                t += rework_return_s
            else:
                emit(t, oid, reject_exit, "reject_exit", {"reworks": reworks, "total_failures": attempt})
                rejected += 1
                break

    return {
        "status": "ok",
        "boxes": boxes,
        "delivered": delivered,
        "rejected": rejected,
        "total_reworks": total_reworks,
        "reject_exit": reject_exit,
        "max_rework": max_rework,
        "events": sorted(events, key=lambda e: e["time_s"]),
    }
