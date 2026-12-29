"""Order-bound shipping lanes for the dual-line event clock, supporting immediate and delayed lane occupancy."""

from __future__ import annotations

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
        self.whole = deque()
        self.serial = 0

        # Delayed lane occupancy state (7-event separation: release -> pick -> wip_stage -> lane_occupy -> direct_dispatch -> handover -> lane_release)
        self.policy = str(sim.config.get("lane_release_policy", "immediate"))
        self.kit_ratio = float(sim.config.get("lane_release_kit_ratio", 0.5))
        self.max_wait_s = sim.config.get("lane_release_max_wait_s")
        self.delayed = self.policy != "immediate"
        self.pending_batch: list[str] = []
        self.wip_staged_boxes: Counter[str] = Counter()
        self.wip_staged_pallets: dict[str, list[tuple[int, tuple]]] = {}
        self.first_staged_at: dict[str, float] = {}
        self.lane_events: list[dict] = []
        self._starvation_wakes: set[str] = set()
        self.next_batch()

    def next_batch(self):
        truck_ids = list(self.sim.batches[self.sim.batch_index]["truck_ids"])
        self.whole = deque(oid for oid in truck_ids if oid not in self.picks)
        if self.delayed:
            self.pending_batch = list(truck_ids)
            self.try_occupy_lanes()
        else:
            while self.free and self.whole:
                self.admit(self.whole.popleft())

    def _is_truck_eligible(self, oid: str) -> tuple[bool, str]:
        pick_target = self.picks.get(oid, 0)
        if pick_target <= 0:
            return True, "pure_direct_truck_ready"
        staged = self.wip_staged_boxes.get(oid, 0)
        if staged <= 0:
            return False, "no_pick_pallet_staged"
        if staged >= pick_target:
            return True, "all_pick_pallets_staged"

        # Anti-starvation override only when explicitly configured
        if self.max_wait_s is not None and oid in self.first_staged_at:
            if self.sim.clock.now - self.first_staged_at[oid] >= float(self.max_wait_s) - 1e-9:
                return True, f"max_wait_s({self.max_wait_s})_reached"

        if self.policy == "first_pallet_ready":
            return True, "first_pallet_ready"
        if self.policy == "kit_ratio":
            ratio = staged / pick_target
            if ratio >= self.kit_ratio - 1e-9:
                return True, f"kit_ratio({ratio:.2f}>={self.kit_ratio:.2f})"
            return False, f"waiting_kit_ratio({ratio:.2f}<{self.kit_ratio:.2f})"
        if self.policy == "sync_estimated":
            direct_lots = self.manifest["direct"].get(oid, [])
            direct_pallets = sum(lot["pallets"] for lot in direct_lots)
            # Estimate direct transfer duration vs remaining pick production duration
            speed = max(0.1, float(self.sim.config.get("agv_speed_mps", 1.2)))
            dock = float(self.sim.config.get("agv_dock_seconds", 8.0))
            direct_fleet = max(1, int(self.sim.config.get("direct_fleet", 1)))
            cycle_m = 0.0
            if direct_pallets:
                lane = f"loading:{self.free[0]}"
                distance = self.sim.router.distance_m
                cycle_m = distance("asrs_out", lane) + distance(lane, "asrs_out")
            est_direct_s = direct_pallets * (cycle_m / speed + 2.0 * dock) / direct_fleet
            avg_robot_s = sum(self.sim.robot_time) / max(1, len(self.sim.robot_time))
            est_rem_pick_s = max(0, pick_target - staged) * avg_robot_s
            if est_rem_pick_s <= est_direct_s + 1e-6:
                return True, f"sync_estimated(rem_pick={est_rem_pick_s:.1f}s<=direct={est_direct_s:.1f}s)"
            return False, f"waiting_sync(rem_pick={est_rem_pick_s:.1f}s>direct={est_direct_s:.1f}s)"
        return False, "unknown_policy"

    def on_wip_staged(self, oid: str, wip_idx: int, payload: tuple) -> None:
        """Called when a finished pick pallet arrives at physical WIP slot wip:<wip_idx>."""
        boxes = payload[5]
        self.wip_staged_boxes[oid] += boxes
        if oid not in self.first_staged_at:
            self.first_staged_at[oid] = self.sim.clock.now
            if self.max_wait_s is not None and oid not in self._starvation_wakes:
                self._starvation_wakes.add(oid)
                self.sim.clock.after(float(self.max_wait_s), self._starvation_wake, oid)
        if oid in self.active:
            lane = self.active[oid]["lane"]
            self.sim._dispatch_wip_to_loading(wip_idx, payload, lane)
            return
        self.wip_staged_pallets.setdefault(oid, []).append((wip_idx, payload))
        self.try_occupy_lanes()

    def _starvation_wake(self, oid: str) -> None:
        self._starvation_wakes.discard(oid)
        if oid in self.pending_batch:
            self.try_occupy_lanes()

    def try_occupy_lanes(self) -> None:
        """Assign free loading lanes to eligible pending trucks in delayed lane-release modes."""
        if not self.delayed:
            return
        while self.free and self.pending_batch:
            eligible: list[tuple[str, str]] = []
            for oid in self.pending_batch:
                ok, reason = self._is_truck_eligible(oid)
                if ok:
                    eligible.append((oid, reason))
            if not eligible:
                break
            # Default immediate choice would have been pending_batch[0]
            default_oid = self.pending_batch[0]
            # Prefer trucks with highest completion readiness (fully staged pick / pure direct first), then earliest staged, then original order
            def _rank(item: tuple[str, str]):
                oid, _ = item
                pt = self.picks.get(oid, 0)
                staged = self.wip_staged_boxes.get(oid, 0)
                readiness = 1.0 if pt == 0 else min(1.0, staged / pt)
                first_t = self.first_staged_at.get(oid, 0.0)
                return (-round(readiness, 6), first_t, self.pending_batch.index(oid))

            chosen_oid, chosen_reason = min(eligible, key=_rank)
            if getattr(self.sim, "hook_recorder", None) is not None:
                self.sim.hook_recorder.record(
                    "lane_release",
                    time_s=self.sim.clock.now,
                    default_choice=default_oid,
                    chosen=chosen_oid,
                    reason=f"{self.policy}:{chosen_reason}",
                    feasible_count=len(eligible),
                )
            self.pending_batch.remove(chosen_oid)
            if chosen_oid in self.whole:
                self.whole.remove(chosen_oid)
            self.admit(chosen_oid)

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
        self.lane_events.append(
            {
                "event": "lane_occupied",
                "time_s": round(sim.clock.now, 6),
                "order_id": oid,
                "lane": lane,
                "policy": self.policy,
                "staged_pick_boxes": self.wip_staged_boxes.get(oid, 0),
                "pick_target": pick,
            }
        )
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
        # Flush any pick pallets already staged in physical WIP slots for this truck
        staged_list = self.wip_staged_pallets.pop(oid, [])
        for wip_idx, payload in staged_list:
            sim._dispatch_wip_to_loading(wip_idx, payload, lane)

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
            self.lane_events.append(
                {
                    "event": "lane_released",
                    "time_s": round(self.sim.clock.now, 6),
                    "order_id": oid,
                    "lane": lane,
                }
            )
            if self.delayed:
                self.try_occupy_lanes()
            elif self.whole:
                self.admit(self.whole.popleft())
        self.sim.schedule_dispatch()

    def report(self, report, vehicles):
        sim = self.sim
        cutoff = sim.clock.cutoff
        require(
            not self.active
            and not self.whole
            and not self.pending_batch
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
                (b["start_seconds"] < round(j["pickup"], 6) <= b["finish_seconds"]
                 or b["start_seconds"] == j["pickup"] == 0)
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
            "lane_release_policy": self.policy,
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
