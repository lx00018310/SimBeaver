"""Order-bound shipping lanes for the dual-line event clock."""

from collections import Counter, deque

from cad2sim.kernel.topology import require


def validate_manifest(manifest, rows, total):
    require(manifest and manifest.get("totals"), "缺少按车整板清单，请重新导入排车明细")
    expected = Counter()
    for row in rows:
        expected[row["order_id"]] += row["boxes"]
    for oid, lots in manifest["direct"].items():
        for lot in lots:
            require(
                lot["sku"]
                and all(
                    type(lot[k]) is int and lot[k] > 0 for k in ("size", "pallets")
                ),
                "直发整板规格或数量错误",
            )
            expected[oid] += lot["size"] * lot["pallets"]
    require(
        dict(expected) == manifest["totals"]
        and sum(expected.values()) + manifest["excluded"] == total,
        "整板、配零、排除量与原始订单不守恒",
    )


class Shipping:
    def __init__(self, sim, orders):
        self.sim = sim
        self.manifest = sim.config["shipping_manifest"]
        self.picks = {o.order_id: o.boxes for o in orders}
        self.free = deque(range(len(sim.loading_dock_boxes)))
        self.active = {}
        self.history = []
        self.whole = {}
        self.serial = 0
        self.next_batch()

    def next_batch(self):
        self.whole = deque(
            oid
            for oid in self.sim.batches[self.sim.batch_index]["truck_ids"]
            if oid not in self.picks
        )
        while self.free and self.whole:
            self.admit(self.whole.popleft())

    def admit(self, oid):
        sim = self.sim
        lane = self.free.popleft()
        pick = self.picks.get(oid, 0)
        record = {
            "order_id": oid,
            "lane": lane,
            "batch": sim.batches[sim.batch_index]["batch"],
            "start": sim.clock.now,
            "target": self.manifest["totals"][oid],
            "pick_target": pick,
            "pick": 0,
            "direct": 0,
            "pallets": 0,
        }
        self.active[oid] = record
        self.history.append(record)
        rank = 0
        for lot in self.manifest["direct"].get(oid, []):
            for _ in range(lot["pallets"]):
                self.serial += 1
                sim.serve_agv(
                    "direct",
                    "asrs_out",
                    f"loading:{lane}",
                    self.receive,
                    oid,
                    "direct",
                    lot["size"],
                    priority=rank,
                    carrying={
                        "id": f"D{self.serial:06}",
                        "boxes": lot["size"],
                        "order_id": oid,
                        "sku": lot["sku"],
                    },
                )
                rank += 1

    def receive(self, oid, kind, boxes):
        record = self.active[oid]
        lane = record["lane"]
        record[kind] += boxes
        record["pallets"] += 1
        if kind == "direct":
            self.sim.loading_dock_pallets[lane] += 1
            self.sim.loading_dock_boxes[lane] += boxes
        require(
            record["pick"] <= record["pick_target"]
            and record["direct"] <= record["target"] - record["pick_target"],
            "车辆超装",
        )
        if record["direct"] + record["pick"] == record["target"]:
            record["end"] = self.sim.clock.now
            del self.active[oid]
            self.free.append(lane)
            if self.whole:
                self.admit(self.whole.popleft())
        self.sim.schedule_dispatch()

    def report(self, report, vehicles):
        sim = self.sim
        cutoff = sim.clock.cutoff
        require(
            not self.active
            and not self.whole
            and len(self.history) == sum(b["vehicles"] for b in sim.batches),
            "车辆未全部装完",
        )
        jobs = [j for v in vehicles for j in v["trips"]]
        out = [j for j in jobs if j["loaded"][0] == "asrs_out"]
        loaded = [j for j in jobs if j["mission"] in ("direct", "wip_to_loading")]
        summary = {}
        for name, fleet in sim.fleets.items():
            summary[name] = {
                "count": fleet.capacity,
                "trips": fleet.completed,
                "utilization": fleet.busy_in_shift / (fleet.capacity * cutoff),
                "total_utilization": fleet.busy_total
                / (fleet.capacity * sim.clock.now),
            }
        report["agv_fleet_summary"] = [
            r for f in sim.fleets.values() for r in f.summary(sim.clock.now, cutoff)
        ]
        for key, attr, seconds in (
            ("utilization_in_window", "busy_in_shift", cutoff),
            ("utilization_total", "busy_total", sim.clock.now),
        ):
            report[key]["agv_fleet"] = round(
                sum(getattr(f, attr) for f in sim.fleets.values())
                / len(vehicles)
                / seconds,
                4,
            )
        report["average_resource_queue_seconds"]["agv_fleet"] = round(
            sum(f.wait_seconds for f in sim.fleets.values()) / len(jobs), 2
        )
        report["agv_deadhead_ratio"] = round(
            sum(u.deadhead_seconds for f in sim.fleets.values() for u in f.units)
            / sum(f.busy_total for f in sim.fleets.values()),
            4,
        )
        for b in report["batches"]:
            trucks = [r for r in self.history if r["batch"] == b["batch"]]
            b["loaded_pallets"] = sum(r["pallets"] for r in trucks)
            b["outbound_pallets"] = sum(
                b["start_seconds"] < round(j["pickup"], 6) <= b["finish_seconds"]
                for j in out
            )
        lane_count = len(sim.loading_dock_boxes)
        hours = cutoff / 3600
        peak_load = max(
            b["loaded_pallets"] / b["window_hours"] for b in report["batches"]
        )
        peak_out = max(
            b["outbound_pallets"] / b["window_hours"] for b in report["batches"]
        )
        report["shipping"] = {
            "fleets": summary,
            "trucks": self.history,
            "excluded": self.manifest["excluded"],
            "raw_pallets": len(out) - self.serial,
            "direct_pallets": self.serial,
            "direct_boxes": sum(r["direct"] for r in self.history),
            "boxes": sum(r["target"] for r in self.history),
            "loaded_pallets": len(loaded),
            "outbound_pallets": len(out),
            "in_shift": sum(j["boxes"] for j in loaded if j["end"] <= cutoff),
            "direct_in_shift": sum(
                j["boxes"]
                for j in loaded
                if j["mission"] == "direct" and j["end"] <= cutoff
            ),
            "trucks_in_shift": sum(r["end"] <= cutoff for r in self.history),
            "completed_s": max(r["end"] for r in self.history),
            "outbound_pph": len(out) / hours,
            "loading_pph": len(loaded) / hours,
            "peak_outbound_pph": peak_out,
            "peak_loading_pph": peak_load,
            "peak_lane_pph": max(
                sum(
                    r["pallets"]
                    for r in self.history
                    if r["lane"] == i and r["batch"] == b["batch"]
                )
                / b["window_hours"]
                for b in report["batches"]
                for i in range(lane_count)
            ),
        }
