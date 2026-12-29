"""Reconcile vehicle orders against physical AGV legs, independent of the scheduler."""

import itertools
from collections import Counter, defaultdict


def shipping_errors(trace):
    snap = trace["snapshot"]
    rules = snap["process"]["rules"]
    params = snap["params"]
    manifest = params["demand"]["shipping_manifest"]
    report = trace["dispatch"]
    data = report["shipping"]
    errors = []

    def check(test, reason, oid=None):
        if not test:
            errors.append({"reason": reason, "order_id": oid})

    trucks = {r["order_id"]: r for r in data["trucks"]}
    expected = set(manifest["totals"])
    if rules.get("batch"):
        expected = set(report["batches"][0]["truck_ids"])
    check(len(data["trucks"]) == len(trucks) and set(trucks) == expected, "truck_set")
    expected_direct = Counter()
    for oid in expected:
        for lot in manifest["direct"].get(oid, []):
            expected_direct[oid, lot["sku"], lot["size"]] += lot["pallets"]
    counts = Counter(v["fleet"] for v in trace["vehicles"])
    check(
        counts
        == {
            "direct": rules["direct_fleet"],
            "loading": rules["loading_fleet"],
            "pick": params["agv"]["count"]
            - rules["direct_fleet"]
            - rules["loading_fleet"],
        },
        "fleet_size",
    )
    check(
        len({v["id"] for v in trace["vehicles"]}) == len(trace["vehicles"]),
        "duplicate_vehicle",
    )
    actual = Counter()
    by_order = defaultdict(list)
    windows = defaultdict(list)
    ports = defaultdict(list)
    staged = {}
    delivered = {}
    outbound = 0
    for vehicle in trace["vehicles"]:
        free = 0
        for j in vehicle["trips"]:
            m = j["mission"]
            check(
                vehicle["fleet"]
                == {"direct": "direct", "wip_to_loading": "loading"}.get(m, "pick"),
                "wrong_fleet",
            )
            check(
                free - 1e-6 <= j["start"] <= j["pickup"] <= j["end"], "vehicle_overlap"
            )
            free = j["end"]
            start, end = j["loaded"][0], j["loaded"][-1]
            oid = j.get("order_id")
            if start == "asrs_out":
                outbound += 1
                ports[start].append(
                    (j["pickup"] - j["dock"] + j["pick_wait"], j["pickup"])
                )
            if m == "finished_to_wip":
                check(
                    start.startswith("rack:")
                    and end.startswith("wip:")
                    and j["cargo"] not in staged,
                    "wip_store",
                    oid,
                )
                staged[j["cargo"]] = j
            if m not in ("direct", "wip_to_loading"):
                continue
            rec = trucks.get(oid)
            check(
                rec
                and end == "loading:" + str(rec["lane"])
                and rec["start"] <= j["start"]
                and j["end"] <= rec["end"] + 1e-6,
                "lane_or_time",
                oid,
            )
            ports[end].append((j["end"] - j["drop_dock"] + j["drop_wait"], j["end"]))
            by_order[oid].append(j)
            if m == "direct":
                check(start == "asrs_out", "direct_source", oid)
                actual[oid, j["sku"], j["boxes"]] += 1
            else:
                check(j["cargo"] not in delivered, "duplicate_wip", oid)
                delivered[j["cargo"]] = j
    check(actual == expected_direct, "direct_manifest")
    check(staged.keys() == delivered.keys(), "wip_set")
    for cargo in staged.keys() & delivered.keys():
        a, b = staged[cargo], delivered[cargo]
        check(
            a["end"] <= b["start"] + 1e-6
            and a["loaded"][-1] == b["loaded"][0]
            and (a["order_id"], a["boxes"]) == (b["order_id"], b["boxes"]),
            "wip_chain",
            a["order_id"],
        )
    for oid, r in trucks.items():
        jobs = by_order[oid]
        windows[r["lane"]].append((r["start"], r["end"]))
        check(
            sum(j["boxes"] for j in jobs) == manifest["totals"].get(oid) == r["target"]
            and sum(j["boxes"] for j in jobs if j["mission"] == "direct") == r["direct"]
            and r["pick"] == r["target"] - r["direct"]
            and len(jobs) == r["pallets"]
            and jobs
            and abs(max(j["end"] for j in jobs) - r["end"]) < 1e-6,
            "truck_closure",
            oid,
        )
    lanes = len(report["loading_dock_boxes"])
    check(all(0 <= i < lanes for i in windows), "unknown_lane")
    check(
        [
            sum(r["target"] for r in trucks.values() if r["lane"] == i)
            for i in range(lanes)
        ]
        == report["loading_dock_boxes"],
        "lane_boxes",
    )
    check(
        [
            sum(r["pallets"] for r in trucks.values() if r["lane"] == i)
            for i in range(lanes)
        ]
        == report["loading_dock_pallets"],
        "lane_pallets",
    )
    check(
        sum(r["end"] <= trace["shift_s"] for r in trucks.values())
        == data["trucks_in_shift"]
        and sum(r["direct"] for r in trucks.values()) == data["direct_boxes"]
        and sum(actual.values()) == data["direct_pallets"]
        and data["excluded"] == manifest["excluded"],
        "shipment_totals",
    )
    for intervals in [*windows.values(), *ports.values()]:
        intervals.sort()
        check(
            all(a[1] <= b[0] + 1e-6 for a, b in itertools.pairwise(intervals)),
            "port_overlap",
        )
    check(
        outbound == data["outbound_pallets"]
        and sum(map(len, by_order.values())) == data["loaded_pallets"]
        and sum(
            j["boxes"]
            for jobs in by_order.values()
            for j in jobs
            if j["end"] <= trace["shift_s"]
        )
        == data["in_shift"]
        and sum(manifest["totals"][key] for key in expected) == data["boxes"],
        "shipping_kpi",
    )
    return errors
