"""Reconcile a pallet study from its event clock, independently of the simulator."""

import itertools
from collections import defaultdict
from math import isclose
from cad2sim.kernel.exchange import EPS


def audit_exchange(c, trace):
    errors = []

    def check(ok, code, ref):
        if not ok:
            errors.append({"code": code, "ref": ref})

    def near(a, b):
        return isclose(a, b, abs_tol=1e-6, rel_tol=1e-11)

    end = c["duration_s"]
    events = trace["events"]
    jobs = trace["jobs"]
    k = trace["kpi"]
    lines = {l["name"]: l for l in c["lines"]}
    phases = ("pickup", "drop", "empty", "refill", "return")
    rates = {
        "wait": -c["idle_pct_min"],
        "charge": c["charge_pct_min"],
        "taper": c["taper_pct_min"],
        "full": 0,
        "depleted": 0,
        "dock": -c["drain_pct_min"],
        "undock": -c["drain_pct_min"],
    }
    rates.update(dict.fromkeys(phases, -c["drain_pct_min"]))
    last = 0
    level = low = c["initial_pct"]
    used = gained = 0
    seconds = defaultdict(float)
    groups = defaultdict(list)
    depletion = 0 if level == 0 else None
    at_dock = False
    started = 0

    def required(j):
        travel = sum((leg.get("distance_2_m", leg["distance_m"]) if j["slot"] == 2 else leg["distance_m"])
                     / c["speed_mps"] + leg["turn_s"] for leg in lines[j["line"]]["legs"])
        seconds = (travel + 4 * c["transfer_s"]) * (1 + c["margin"]) + c["dock_s"]
        return seconds * c["drain_pct_min"] / 60

    for i, e in enumerate(events):
        a = e["action"]
        dt = e["end"] - e["start"]
        check(dt > 0 and near(last, e["start"]) and near(level, e["from_pct"]), "event_gap", i)
        check(
            a in rates and 0 <= e["to_pct"] <= 100 and near(level + dt * rates.get(a, 0) / 60, e["to_pct"]),
            "soc_rate",
            i,
        )
        if a in ("dock", "undock") and e["end"] < end and e["to_pct"] > 0:
            check(near(dt, c["dock_s"]), "dock_duration", i)
        if c["dock_s"] > 0 and a != "depleted":
            check(at_dock == (a in ("charge", "taper", "full", "undock")), "dock_state", i)
            if a in ("dock", "undock"):
                at_dock = a == "dock"
        if a == "charge":
            check(e["to_pct"] <= c["taper_pct"] + 1e-6, "charge_knee", i)
        if a == "taper":
            check(level >= c["taper_pct"] - 1e-6, "taper_knee", i)
        if a == "full":
            check(near(level, 100), "full_charge", i)
        if a == "depleted":
            check(near(level, 0), "depleted", i)
        if a == "dock":
            needed = c["trigger_pct"]
            if started < len(jobs) and jobs[started]["ready"] <= last + EPS and jobs[started]["line"] in lines:
                needed = max(needed, required(jobs[started]))
            check(level <= needed + 1e-6, "charge_trigger", i)
        if a == "pickup":
            if started < len(jobs) and jobs[started]["line"] in lines:
                check(level > required(jobs[started]), "insufficient_trip_charge", i)
            started += 1
        if a in phases:
            check(isinstance(e["job"], int) and 1 <= e["job"] <= len(jobs), "unknown_job", i)
            groups[e["job"]].append(e)
        last = e["end"]
        level = e["to_pct"]
        if level == 0 and depletion is None:
            depletion = last
        low = min(low, level)
        seconds[a] += dt
        diff = dt * rates.get(a, 0) * c["battery_wh"] / 6000
        used += max(-diff, 0)
        gained += max(diff, 0)
    check(
        near(last, end)
        and set(k["seconds"]) == set(rates)
        and all(near(seconds[key], v) for key, v in k["seconds"].items())
        and near(k["busy_pct"], 100 * sum(seconds[a] for a in phases) / end),
        "time_budget",
        last,
    )
    check(
        depletion == k["depleted_at"]
        and near(level, k["end_pct"])
        and near(low, k["min_pct"])
        and near(used, k["consumed_wh"])
        and near(gained, k["charged_wh"]),
        "energy_budget",
        level,
    )
    arrivals = defaultdict(list)
    deadline = 0
    for i, j in enumerate(jobs, 1):
        check(j["id"] == i and j["line"] in lines and j["ready"] <= end, "job_identity", i)
        arrivals[j["line"]].append(j)
        seq = groups[i]
        if not seq:
            check(j["start"] is None and all(j[p] is None for p in phases), "phantom_service", i)
            deadline = end
            continue
        check([e["action"] for e in seq] == list(phases[: len(seq)]), "phase_order", i)
        check(
            j["start"] is not None
            and near(seq[0]["start"], j["start"])
            and seq[0]["start"] + 1e-6 >= max(deadline, j["ready"]),
            "dispatch",
            i,
        )
        deadline = seq[-1]["end"]
        check(all(near(a["end"], b["start"]) for a, b in itertools.pairwise(seq)), "interrupted_trip", i)
        if len(seq) < len(phases):
            check(near(deadline, end) or near(seq[-1]["to_pct"], 0), "abandoned_trip", i)
        if j["line"] not in lines:
            continue
        for n, a in enumerate(phases):
            if n >= len(seq):
                check(j[a] is None, "missing_event", i)
                continue
            leg = lines[j["line"]]["legs"][n]
            distance = leg.get("distance_2_m", leg["distance_m"]) if j["slot"] == 2 else leg["distance_m"]
            expected = (
                distance / c["speed_mps"] + leg["turn_s"] + (0 if n == 4 else c["transfer_s"])
            ) * (1 + c["margin"])
            e = seq[n]
            if j[a] is None:
                check(near(e["end"], end) or near(e["to_pct"], 0), "unfinished", i)
            else:
                check(near(j[a], e["end"]) and near(e["end"] - e["start"], expected), "phase_time", i)
    blocked = 0
    stop_count = 0
    for key, line in lines.items():
        due = line["phase_s"] + line["period_s"]
        group = arrivals[key]
        check(
            k["lines"][key]["produced"] == len(group)
            and k["lines"][key]["delivered"] == sum(j["drop"] is not None for j in group),
            "line_count",
            key,
        )
        line_blocked = 0
        for n, j in enumerate(group):
            check(j["slot"] == 1 + n % 2 and near(j["ready"], due), "production_clock", j["id"])
            free = 0 if not n else group[n - 1]["refill"] or end
            if free > due + EPS:
                blocked += free - due
                line_blocked += free - due
                stop_count += 1
            due = max(due, free) + line["period_s"]
        check(near(line_blocked, k["lines"][key]["blocked_s"]), "line_blocked", key)
        check(due > end - EPS, "missing_production", key)
    check(
        near(blocked, k["blocked_line_s"]) and len(trace["stops"]) == k["stops"] == stop_count,
        "blocking",
        blocked,
    )
    check(
        k["produced"] == len(jobs)
        and all(
            k[field] == sum(j[a] is not None for j in jobs)
            for field, a in (("delivered", "drop"), ("refilled", "refill"), ("returned", "return"))
        )
        and k["pending"] + k["delivered"] == len(jobs),
        "count_balance",
        len(jobs),
    )
    waits = [j["start"] - j["ready"] for j in jobs if j["start"] is not None]
    for field, value in (("max_wait_s", max(waits, default=None)),
                         ("mean_wait_s", sum(waits)/len(waits) if waits else None)):
        check(k[field] == value or (k[field] is not None and value is not None and near(k[field], value)), field, value)
    return {
        "status": "fail" if errors else "pass",
        "violations": len(errors),
        "examples": errors[:5],
        "events_checked": len(events),
        "jobs_checked": len(jobs),
    }
