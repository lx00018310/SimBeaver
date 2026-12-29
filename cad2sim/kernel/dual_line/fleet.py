"""Embodied multi-AGV fleet scheduler and road-network trip accounting."""

from __future__ import annotations
from collections import Counter, deque
from dataclasses import dataclass, field
import heapq
from itertools import count
from bisect import bisect_left, insort
import math
from cad2sim.kernel.router import DirectedRoadRouter


@dataclass
class AGVUnit:
    """单台潜伏式 AGV 实体，维护实时位置、行驶轨迹与累计工时统计。"""

    index: int
    agv_id: str
    node: str
    home_node: str
    busy: bool = False
    dropoff_node: str = ""
    busy_in_shift: float = 0.0
    busy_total: float = 0.0
    deadhead_seconds: float = 0.0
    loaded_seconds: float = 0.0
    dock_seconds: float = 0.0
    trips: Counter = field(default_factory=Counter)


class AGVFleet:
    """具身化多车 AGV 车队调度器：按 CAD 有向路网计算空驶+对接+载货用时，最近空闲车派单。"""

    def __init__(
        self,
        clock,
        capacity,
        router,
        speed_mps,
        dock_seconds,
        *,
        mode="layout",
        service_factor=1.0,
        fixed_times=None,
        on_idle=None,
        dispatch_policy="default",
        aging_scale_s=30.0,
        hook_recorder=None,
        custom_agv_fn=None,
    ):
        self.clock = clock
        self.capacity = capacity
        self.router = router
        self.speed_mps = speed_mps
        self.dock_seconds = dock_seconds
        self.mode = mode
        self.service_factor = service_factor
        self.fixed_times = dict(fixed_times or {})
        self.on_idle = on_idle
        self.dispatch_policy = str(dispatch_policy or "default")
        self.aging_scale_s = float(aging_scale_s or 30.0)
        self.hook_recorder = hook_recorder
        self.custom_agv_fn = custom_agv_fn
        self.ports = None
        self.log = [[] for _ in range(capacity)]
        self.units = [
            AGVUnit(
                index=i,
                agv_id=f"AGV-{i + 1}",
                node=router.home_nodes[i % len(router.home_nodes)],
                home_node=router.home_nodes[i % len(router.home_nodes)],
            )
            for i in range(capacity)
        ]
        self.queue = []
        self.sequence = count()
        self.busy = 0
        self.completed = 0
        self.busy_in_shift = 0.0
        self.busy_total = 0.0
        self.wait_seconds = 0.0

    def request(
        self,
        trip,
        pickup_node,
        dropoff_node,
        complete,
        *args,
        priority=0,
        on_picked=None,
        carrying=None,
    ):
        task = (trip, pickup_node, dropoff_node, complete, args, on_picked, carrying)
        heapq.heappush(self.queue, (priority, next(self.sequence), self.clock.now, task))
        self.dispatch_tasks()

    def _port_wait(self, node, arrival, duration, reserve=False):
        slots = self.ports.setdefault(node, [])
        at = arrival
        i = max(0, bisect_left(slots, (arrival,)) - 1)
        while i < len(slots):
            start, end = slots[i]
            if at + duration <= start:
                break
            at = max(at, end)
            i += 1
        if reserve and duration:
            insort(slots, (at, at + duration))
        return at - arrival

    def _trip_timings(self, trip, unit_node, pickup_node, dropoff_node):
        deadhead_path, deadhead_m = self.router.route(unit_node, pickup_node)
        loaded_path, loaded_m = self.router.route(pickup_node, dropoff_node)
        if self.mode == "fixed":
            total = self.fixed_times.get(trip)
            if total is None:
                total = (
                    (deadhead_m + loaded_m) / self.speed_mps + 2 * self.dock_seconds
                ) * self.service_factor
            # 固定耗时模式下保留路径绘制，将时长按 15% 空驶对接 / 85% 载货分配（零空驶则直接取货）
            if deadhead_m <= 1e-6:
                deadhead_s, dock_pick_s = 0.0, min(total * 0.1, self.dock_seconds * self.service_factor)
            else:
                deadhead_s = total * 0.15
                dock_pick_s = min(total * 0.05, self.dock_seconds * self.service_factor)
            remain = max(0.0, total - deadhead_s - dock_pick_s)
            dock_drop_s = min(remain * 0.1, self.dock_seconds * self.service_factor)
            loaded_s = max(0.0, remain - dock_drop_s)
            return deadhead_path, loaded_path, deadhead_s, dock_pick_s, loaded_s, dock_drop_s
        factor = self.service_factor
        deadhead_s = (deadhead_m / self.speed_mps) * factor
        dock_pick_s = self.dock_seconds * factor
        loaded_s = (loaded_m / self.speed_mps) * factor
        dock_drop_s = self.dock_seconds * factor
        return deadhead_path, loaded_path, deadhead_s, dock_pick_s, loaded_s, dock_drop_s

    def dispatch_tasks(self):
        while self.queue and self.busy < self.capacity:
            idle_units = [u for u in self.units if not u.busy]
            now = self.clock.now
            if self.dispatch_policy == "default" and self.custom_agv_fn is None:
                _, _, entered, task = heapq.heappop(self.queue)
                trip, pickup_node, dropoff_node, complete, args, on_picked, carrying = task
                unit = min(idle_units, key=lambda u: (self.router.distance_m(u.node, pickup_node), u.index))
                if self.hook_recorder is not None and (self.queue or len(idle_units) > 1):
                    self.hook_recorder.record(
                        "agv_dispatch",
                        time_s=now,
                        default_choice=(trip, unit.agv_id),
                        chosen=(trip, unit.agv_id),
                        reason="default",
                        feasible_count=(len(self.queue) + 1) * len(idle_units),
                    )
            else:
                from cad2sim.plugins.strategies.policies import select_agv_dispatch

                ordered_q = sorted(self.queue, key=lambda item: (item[0], item[1]))
                queued_snaps = []
                for prio, seq, ent, t_obj in ordered_q:
                    t_trip, t_pick, t_drop, _, _, _, t_carry = t_obj
                    dists = [self.router.distance_m(u.node, t_pick) for u in idle_units]
                    est_fin = []
                    for u in idle_units:
                        _, _, d_s, dp_s, l_s, dd_s = self._trip_timings(t_trip, u.node, t_pick, t_drop)
                        pw = self._port_wait(t_pick, now + d_s, dp_s) if (self.ports is not None and t_pick == "asrs_out") else 0.0
                        arr = now + d_s + dp_s + pw + l_s
                        dw = self._port_wait(t_drop, arr, dd_s) if (self.ports is not None and t_drop.startswith("loading:")) else 0.0
                        est_fin.append(now + d_s + dp_s + pw + l_s + dd_s + dw)
                    queued_snaps.append(
                        {
                            "priority": prio,
                            "seq": seq,
                            "trip": t_trip,
                            "pickup": t_pick,
                            "dropoff": t_drop,
                            "wait_s": max(0.0, now - ent),
                            "boxes": (t_carry or {}).get("boxes", 0),
                            "distances_m": dists,
                            "est_finish_s": est_fin,
                        }
                    )
                unit_snaps = [
                    {"unit_index": u.index, "agv_id": u.agv_id, "node": u.node}
                    for u in idle_units
                ]
                def_u_idx = min(
                    range(len(idle_units)),
                    key=lambda j: (queued_snaps[0]["distances_m"][j], idle_units[j].index),
                )
                (chosen_t_idx, chosen_u_idx), reason = select_agv_dispatch(
                    self.dispatch_policy,
                    queued_snaps,
                    unit_snaps,
                    (0, def_u_idx),
                    aging_scale_s=self.aging_scale_s,
                    custom_fn=self.custom_agv_fn,
                )
                chosen_item = ordered_q[chosen_t_idx]
                self.queue.remove(chosen_item)
                heapq.heapify(self.queue)
                _, _, entered, task = chosen_item
                trip, pickup_node, dropoff_node, complete, args, on_picked, carrying = task
                unit = idle_units[chosen_u_idx]
                if self.hook_recorder is not None and (len(ordered_q) > 1 or len(idle_units) > 1):
                    self.hook_recorder.record(
                        "agv_dispatch",
                        time_s=now,
                        default_choice=(queued_snaps[0]["trip"], idle_units[def_u_idx].agv_id),
                        chosen=(trip, unit.agv_id),
                        reason=reason,
                        feasible_count=len(ordered_q) * len(idle_units),
                    )
            self.wait_seconds += now - entered
            deadhead_path, loaded_path, deadhead_s, dock_pick_s, loaded_s, dock_drop_s = self._trip_timings(
                trip, unit.node, pickup_node, dropoff_node
            )
            pick_wait = drop_wait = 0
            if self.ports is not None:
                if pickup_node == "asrs_out":
                    pick_wait = self._port_wait(pickup_node, now + deadhead_s, dock_pick_s, True)
                    dock_pick_s += pick_wait
                if dropoff_node.startswith("loading:"):
                    arrival = now + deadhead_s + dock_pick_s + loaded_s
                    drop_wait = self._port_wait(dropoff_node, arrival, dock_drop_s, True)
                    dock_drop_s += drop_wait
            total_s = deadhead_s + dock_pick_s + loaded_s + dock_drop_s
            in_shift_s = self.clock.within_shift(total_s)
            self.busy += 1
            self.busy_total += total_s
            self.busy_in_shift += in_shift_s
            unit.busy = True
            unit.busy_total += total_s
            unit.busy_in_shift += in_shift_s
            unit.deadhead_seconds += deadhead_s
            unit.loaded_seconds += loaded_s
            unit.dock_seconds += dock_pick_s + dock_drop_s - pick_wait - drop_wait
            unit.trips[trip] += 1
            unit.dropoff_node = dropoff_node
            self.log[unit.index].append(
                dict(
                    start=now,
                    pickup=now + (deadhead_s + dock_pick_s),
                    end=now + (deadhead_s + dock_pick_s) + (loaded_s + dock_drop_s),
                    empty=deadhead_path,
                    loaded=loaded_path,
                    dock=dock_pick_s,
                    drop_dock=dock_drop_s,
                    boxes=(carrying or {}).get("boxes", 0),
                    cargo=(carrying or {}).get("id"),
                    **({"order_id": (carrying or {}).get("order_id"), "sku": (carrying or {}).get("sku"),
                        "pick_wait": pick_wait, "drop_wait": drop_wait} if self.ports is not None else {}),
                    mission="finished" if trip == "finished_pickup" else trip,
                )
            )
            self.clock.after(
                deadhead_s + dock_pick_s,
                self._picked,
                unit,
                task,
                loaded_path,
                loaded_s,
                dock_drop_s,
            )

    def _picked(self, unit, task, loaded_path, loaded_s, dock_drop_s):
        _, pickup_node, _, complete, args, on_picked, _ = task
        unit.node = pickup_node
        if on_picked is not None:
            on_picked(unit, loaded_s + dock_drop_s, loaded_path)
        self.clock.after(loaded_s + dock_drop_s, self._dropped, unit, complete, args)

    def _dropped(self, unit, complete, args):
        unit.node = unit.dropoff_node
        unit.busy = False
        self.busy -= 1
        self.completed += 1
        complete(*args)
        self.dispatch_tasks()
        if not unit.busy and not self.queue and self.on_idle is not None:
            self.on_idle()

    def summary(self, total_seconds, horizon):
        return [
            {
                "id": u.agv_id,
                "utilization_total": round(u.busy_total / total_seconds, 4) if total_seconds > 0 else 0.0,
                "utilization_in_window": round(u.busy_in_shift / horizon, 4) if horizon > 0 else 0.0,
                "deadhead_seconds": round(u.deadhead_seconds, 2),
                "loaded_seconds": round(u.loaded_seconds, 2),
                "dock_seconds": round(u.dock_seconds, 2),
                "trips": dict(u.trips),
                "trips_total": u.trips.total(),
            }
            for u in self.units
        ]
