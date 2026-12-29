"""Single vehicle serving independent, alternating two-position producers."""

from collections import deque
from math import isfinite

from cad2sim.core.validator import validate_document

LEGS = ("pickup", "drop", "empty", "refill", "return")
EPS = 1e-8


def simulate_exchange(c):
    errors = validate_document("exchange", c)
    if errors:
        raise ValueError(f"{errors[0].path} {errors[0].message}")
    numbers = [v for k, v in c.items() if k != "lines"]
    numbers.extend(v for line in c["lines"] for v in (line["phase_s"], line["period_s"]))
    if not all(isfinite(v) for v in numbers):
        raise ValueError("仿真参数必须为有限数")
    lines = {row["name"]: row for row in c["lines"]}
    if len(lines) != len(c["lines"]):
        raise ValueError("产线编号重复")
    end = c["duration_s"]
    if sum(end / row["period_s"] for row in lines.values()) > 20000:
        raise ValueError("单次计算上限为 20000 托，请缩短统计区间")
    costs = {}
    for key, line in lines.items():
        for slot in (1, 2):
            costs[key, slot] = []
            for i, leg in enumerate(line["legs"]):
                distance = (
                    leg.get("distance_2_m", leg["distance_m"])
                    if slot == 2
                    else leg["distance_m"]
                )
                seconds = (
                    distance / c["speed_mps"]
                    + leg["turn_s"]
                    + (c["transfer_s"] if i < 4 else 0)
                ) * (1 + c["margin"])
                if not isfinite(seconds) or seconds <= EPS:
                    raise ValueError("每段用时必须为有限正数")
                costs[key, slot].append(seconds)
    now = 0.0
    soc = c["initial_pct"]
    charge = c["charge_pct_min"] / 60
    taper = c["taper_pct_min"] / 60
    threshold = c["taper_pct"]
    due = {k: v["phase_s"] + v["period_s"] for k, v in lines.items()}
    slots = {k: 1 for k in lines}
    occupied = set()
    blocked = {}
    queue = deque()
    stops = []
    events = []
    jobs = []
    dead = 0 if soc == 0 else None
    at_dock = False
    active = None
    phase = 0
    inf = float("inf")

    def stop(line, until):
        since = blocked.pop(line)
        if until - since > EPS:
            stops.append({"line": line, "start": since, "end": until})

    def produce(until):
        # A vehicle leg is non-preemptible. Collect independent arrivals during it.
        while True:
            t = min(due.values())
            if t > until + EPS:
                break
            t = min(t, until)
            for key in sorted(k for k in due if due[k] <= t + EPS):
                slot = slots[key]
                occupied.add((key, slot))
                jobs.append(
                    {
                        "id": len(jobs) + 1,
                        "line": key,
                        "slot": slot,
                        "ready": t,
                        "start": None,
                        "pickup": None,
                        "drop": None,
                        "empty": None,
                        "refill": None,
                        "return": None,
                    }
                )
                queue.append(jobs[-1])
                slots[key] = 3 - slot
                if (key, slots[key]) in occupied:
                    blocked[key] = t
                    due[key] = inf
                else:
                    due[key] = t + lines[key]["period_s"]

    def span(action, duration, rate, job=None):
        nonlocal now, soc, dead
        limit = min(end, now + duration)
        if rate < 0 and soc + rate * (limit - now) <= 0:
            limit = min(limit, now + soc / -rate)
            dead = limit
        after = 0.0 if dead is not None else max(0, min(100, soc + rate * (limit - now)))
        if limit > now:
            events.append(
                {
                    "start": now,
                    "end": limit,
                    "action": action,
                    "job": job and job["id"],
                    "from_pct": soc,
                    "to_pct": after,
                }
            )
        complete = limit >= now + duration - EPS
        now, soc = limit, after
        produce(now)
        return complete

    working = -c["drain_pct_min"] / 60
    while now < end and dead is None:
        if active is not None:
            key = active["line"]
            action = LEGS[phase]
            if span(action, costs[key, active["slot"]][phase], working, active):
                active[action] = now
                if action == "refill":
                    occupied.remove((key, active["slot"]))
                    if key in blocked:
                        stop(key, now)
                        due[key] = now + lines[key]["period_s"]
                phase += 1
                if phase == len(LEGS):
                    active = None
            continue
        if queue:
            first = queue[0]
            task_s = sum(costs[first["line"], first["slot"]])
            reserve = -working * (task_s + c["dock_s"])
            depart = reserve - working * c["dock_s"]
            if not at_dock and soc <= reserve + EPS:
                span("dock", c["dock_s"], working)
                at_dock = True
                continue
            if at_dock and soc <= depart + EPS:
                if depart >= 100 - EPS:
                    raise ValueError("满电不足以完成离桩、换盘并返回充电桩")
                if soc < threshold - EPS:
                    span("charge", (threshold - soc) / charge, charge)
                else:
                    span("taper", (100 - soc) / taper, taper)
                continue
            if at_dock:
                span("undock", c["dock_s"], working)
                at_dock = False
            else:
                active = queue.popleft()
                active["start"] = now
                phase = 0
            continue
        delay = min(min(due.values()), end) - now
        if at_dock:
            if soc >= 100 - EPS:
                span("full", delay, 0)
            elif soc < threshold - EPS:
                span("charge", min(delay, (threshold - soc) / charge), charge)
            else:
                span("taper", min(delay, (100 - soc) / taper), taper)
        elif soc <= c["trigger_pct"] + EPS:
            span("dock", c["dock_s"], working)
            at_dock = True
        else:
            idle = c["idle_pct_min"] / 60
            if idle:
                delay = min(delay, (soc - c["trigger_pct"]) / idle)
            span("wait", delay, -idle)
    if now < end:
        span("depleted", end - now, 0)
    for line in list(blocked):
        stop(line, end)
    seconds = {a: 0.0 for a in (*LEGS, "wait", "dock", "undock", "charge", "taper", "full", "depleted")}
    for e in events:
        seconds[e["action"]] += e["end"] - e["start"]
    consumption = sum(max(0, e["from_pct"] - e["to_pct"]) for e in events)
    replenished = sum(max(0, e["to_pct"] - e["from_pct"]) for e in events)
    waits = [j["start"] - j["ready"] for j in jobs if j["start"] is not None]
    counts = {a: sum(j[a] is not None for j in jobs) for a in LEGS}
    line_stats = {}
    for key, line in lines.items():
        group = [j for j in jobs if j["line"] == key]
        line_stats[key] = {
            "produced": len(group),
            "delivered": sum(j["drop"] is not None for j in group),
            "blocked_s": sum(s["end"] - s["start"] for s in stops if s["line"] == key),
            "cycle_s": (sum(costs[key, 1]) + sum(costs[key, 2])) / 2,
        }
    kpi = {
        "produced": len(jobs),
        "delivered": counts["drop"],
        "refilled": counts["refill"],
        "returned": counts["return"],
        "pending": len(jobs) - counts["drop"],
        "stops": len(stops),
        "blocked_line_s": sum(v["blocked_s"] for v in line_stats.values()),
        "end_pct": soc,
        "min_pct": min([c["initial_pct"]] + [e["to_pct"] for e in events]),
        "depleted_at": dead,
        "max_wait_s": max(waits, default=None),
        "mean_wait_s": sum(waits) / len(waits) if waits else None,
        "consumed_wh": consumption * c["battery_wh"] / 100,
        "charged_wh": replenished * c["battery_wh"] / 100,
        "busy_pct": 100 * sum(seconds[a] for a in LEGS) / end,
        "seconds": seconds,
        "lines": line_stats,
    }
    return {"kpi": kpi, "events": events, "jobs": jobs, "stops": stops}
