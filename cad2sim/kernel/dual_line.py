"""Dual infeed event scheduler for multi-line depalletizing-to-palletizing logistics.

All plant geometry, lane costs, SKU specifications and orders are supplied by
the project. The solver owns its event queue and its trace for a single run.
"""

from __future__ import annotations
from bisect import bisect_right, insort
from collections import Counter, deque
from dataclasses import dataclass, field
from functools import partial
import heapq
from itertools import combinations, count
import math
from statistics import mean
from cad2sim.kernel.router import DirectedRoadRouter

ORDER_ALGORITHMS = ("default", "continuous", "palletizing")


def staging_path(side, layout):
    rear, release = layout["staging_x"][side]
    y = layout["line_y"][side]
    return ((rear, y), (release, y))


def main_path(side, robot, layout):
    """From the release point at the end of the outfeed section to the branch inlet."""
    release = layout["staging_x"][side][1]
    y = layout["line_y"][side]
    x = layout["branch_x"][side][robot]
    return ((release, y), (x, y), (x, layout["branch_y"][side][0]))


def branch_length_m(side, layout):
    start, end = layout["branch_y"][side]
    return abs(end - start) * layout["unit_m"]


def conveyor_capacities(config, layout):
    """Carton positions implied by the CAD lengths and the configured carton pitch."""
    pitch = config["carton_pitch_m"]
    unit = layout["unit_m"]

    def boxes(length):
        # Small tolerance keeps exact multiples from being rounded down by floating point.
        return max(1, math.floor(length / pitch + 1e-9))

    staging = [path_length(staging_path(side, layout)) * unit for side in range(2)]
    main = [
        max(path_length(main_path(side, r, layout)) for r in range(len(layout["robot_x"]))) * unit
        for side in range(2)
    ]
    branch = [branch_length_m(side, layout) for side in range(2)]
    lines = [abs(b - a) * unit for a, b in layout["line_x"]]
    return {
        "drawing": layout["drawing"],
        "carton_pitch_m": pitch,
        "main_line_length_m": [round(value, 3) for value in lines],
        "staging_length_m": [round(value, 3) for value in staging],
        "staging_boxes": [boxes(value) for value in staging],
        "main_path_length_m": [round(value, 3) for value in main],
        "main_line_boxes": [boxes(value) for value in main],
        "branch_length_m": [round(value, 3) for value in branch],
        "branch_boxes": [boxes(value) for value in branch],
        "robot_buffer_boxes": sum(boxes(value) for value in branch),
        "robot_spacing_m": [
            round((b - a) * unit, 3) for a, b in zip(layout["robot_x"], layout["robot_x"][1:])
        ],
        "source_buffer_pallets_per_side": config["source_buffer_pallets_per_side"],
    }


def path_length(path):
    return sum(math.dist(a, b) for a, b in zip(path, path[1:]))


@dataclass
class Order:
    order_id: str
    release_second: float
    demand: Counter = field(default_factory=Counter)

    @property
    def boxes(self):
        return self.demand.total()


class Clock:
    def __init__(self, cutoff):
        self.now = 0.0
        self.cutoff = cutoff
        self.events = []
        self.sequence = count()

    def after(self, seconds, callback, *args):
        heapq.heappush(self.events, (self.now + seconds, next(self.sequence), callback, args))

    def run(self):
        while self.events:
            self.now, _, callback, args = heapq.heappop(self.events)
            callback(*args)

    def within_shift(self, duration):
        return min(duration, max(0.0, self.cutoff - self.now))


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
                        pw = max(0.0, self.ports.get(t_pick, 0.0) - (now + d_s)) if (self.ports is not None and t_pick == "asrs_out") else 0.0
                        arr = now + d_s + dp_s + pw + l_s
                        dw = max(0.0, self.ports.get(t_drop, 0.0) - arr) if (self.ports is not None and t_drop.startswith("loading:")) else 0.0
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
                    pick_wait = max(0, self.ports.get(pickup_node, 0) - (now + deadhead_s))
                    dock_pick_s += pick_wait
                    self.ports[pickup_node] = now + deadhead_s + dock_pick_s
                if dropoff_node.startswith("loading:"):
                    arrival = now + deadhead_s + dock_pick_s + loaded_s
                    drop_wait = max(0, self.ports.get(dropoff_node, 0) - arrival)
                    dock_drop_s += drop_wait
                    self.ports[dropoff_node] = arrival + dock_drop_s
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
            unit.dock_seconds += dock_pick_s + dock_drop_s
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


@dataclass
class DispatchEntry:
    """拆垛调度缓存区（南侧 57 地面托位）中的预拉整托或留存余料托。"""

    slot_index: int
    pallet_id: str
    sku: str
    initial_boxes: int
    layer_boxes: int
    arrived: bool = False
    reserved: bool = False
    reused: bool = False


@dataclass
class WipEntry:
    """配零盘中转缓存区（北侧 21 地面托位）中暂存的半成品托盘与订单绑定。"""

    slot_index: int
    assignment: Assignment
    arrived: bool = False
    recalling: bool = False


class Conveyor:
    """Single-file conveyor with reserved entry times."""

    def __init__(self, clock, speed, pitch, rate, metres_per_unit):
        self.clock = clock
        self.seconds_per_unit = metres_per_unit / speed
        self.headway = max(pitch / speed, 60 / rate)
        self.entries = []
        self.last_exit = 0.0
        self.busy_in_shift = 0.0
        self.busy_total = 0.0

    def travel_time(self, path):
        return path_length(path) * self.seconds_per_unit

    def available_at(self, earliest=None):
        now = self.clock.now
        del self.entries[: bisect_right(self.entries, now - self.headway)]
        start = now if earliest is None else max(now, earliest)
        for booked in self.entries:
            if start + self.headway <= booked + 1e-9:
                break
            start = max(start, booked + self.headway)
        return start

    def reserve(self, start):
        insort(self.entries, start)

    def begin_travel(self, seconds):
        start = self.clock.now
        finish_at = start + seconds
        # Overlapping journeys count once when measuring how long the belt is occupied.
        self.busy_in_shift += max(0.0, min(finish_at, self.clock.cutoff) - max(start, self.last_exit))
        self.busy_total += max(0.0, finish_at - max(start, self.last_exit))
        self.last_exit = max(self.last_exit, finish_at)


@dataclass(frozen=True, slots=True)
class BeltLeg:
    conveyor: Conveyor
    stage: str
    path: tuple
    status: str
    seconds: float


@dataclass
class Assignment:
    order: Order
    robot_index: int
    rack: int
    packed: int = 0
    pallet_boxes: int = 0
    pallet_id: str | None = None
    loaded: list = field(default_factory=list)
    unassigned: Counter = field(default_factory=Counter)
    dispatched_for_pallet: int = 0
    rack_locked: bool = False
    last_packed_at: float = 0.0
    wip_slot: int | None = None

    def __post_init__(self):
        self.unassigned = self.order.demand.copy()


@dataclass
class Pallet:
    pallet_id: str
    sku: str
    initial_boxes: int
    cases: deque
    layer_boxes: int
    taken: int = 0
    layer_number: int = 0
    at_table: bool = False
    returning: bool = False
    lifting: int = 0  # boxes counted in `taken` whose layer has not left `cases` yet
    returned_cartons: list = field(default_factory=list)
    dispatch_slot: int | None = None
    reused_from_dispatch: bool = False

    @property
    def unplanned_boxes(self):
        return self.initial_boxes - (self.taken - self.lifting) - len(self.cases)

    @property
    def remaining_boxes(self):
        return self.initial_boxes - self.taken + len(self.returned_cartons)


@dataclass(frozen=True, slots=True)
class Carton:
    carton_id: str
    sku: str
    source_pallet: str
    layer_number: int


@dataclass
class Station:
    """One pick position of a depalletizer. Each position holds one SKU at a time."""

    limit: int  # pallets that can be reserved at this position (conveyor slots or 1)
    pending: deque = field(default_factory=deque)
    table: deque = field(default_factory=deque)
    sku: str | None = None
    planned_unassigned: int = 0
    next_sku: str | None = None
    next_planned: int = 0
    active: Pallet | None = None
    sku_runs: int = 0
    run_robots: set = field(default_factory=set)
    peak_reserved: int = 0


@dataclass
class Lane:
    """One depalletizer (03 or 04) with its outfeed and main line."""

    stations: list = field(default_factory=list)
    next_robot: int = 0
    # Disassembly has ended, but the old SKU still has cartons in FIFO staging.
    draining: Counter = field(default_factory=Counter)
    draining_robots: dict = field(default_factory=dict)
    run_robot_counts: list = field(default_factory=list)
    staging_ready: deque = field(default_factory=deque)
    layer: deque = field(default_factory=deque)
    layer_pallet: Pallet | None = None
    layer_station: int = 0
    next_station: int = 0
    emitting: bool = False
    in_transit: int = 0
    peak_in_transit: int = 0
    staging_reserved: int = 0
    staging_last_release: float | None = None
    peak_staging: int = 0
    busy_in_shift: float = 0.0
    busy_total: float = 0.0
    depalletized_boxes: int = 0
    returned_excess_boxes: int = 0
    layer_cycles: int = 0
    state: str = "waiting_task"
    state_since: float = 0.0
    state_seconds: Counter = field(default_factory=Counter)
    main_exits: list = field(default_factory=list)
    peak_main: int = 0
    transport_wait: str = "waiting_receiver"


@dataclass
class BufferedCarton:
    source: int
    carton: Carton
    assignment: Assignment
    arrived: float = 0.0
    distance: float = 0.0


@dataclass
class CartonBuffer:
    """One accumulating branch conveyor in front of a robot."""

    capacity: int
    speed: float
    pitch: float
    buffer_length: float
    queue: deque = field(default_factory=deque)
    buffer_updated: float = 0.0
    buffer_reserved: int = 0
    peak_buffer_boxes: int = 0
    peak_buffer_reserved: int = 0
    arrivals: dict[str, float] = field(default_factory=dict)
    last_arrival: float = -math.inf

    def positions_at(self, second):
        advance = (second - self.buffer_updated) * self.speed
        limit = self.buffer_length
        for box in self.queue:
            distance = max(0.0, min(limit, box.distance + advance))
            yield distance
            limit = distance - self.pitch

    def advance_buffer(self, second):
        for box, distance in zip(self.queue, self.positions_at(second)):
            box.distance = distance
        self.buffer_updated = second

    def has_buffer_space(self):
        return self.buffer_reserved < self.capacity

    def reserve_buffer(self):
        self.buffer_reserved += 1
        self.peak_buffer_reserved = max(self.peak_buffer_reserved, self.buffer_reserved)

    def receive(self, second, entry):
        self.advance_buffer(second)
        self.queue.append(entry)
        self.peak_buffer_boxes = max(self.peak_buffer_boxes, len(self.queue))

    def booked(self):
        return len(self.queue) + len(self.arrivals)


@dataclass
class Robot:
    """A palletizing robot with one branch buffer from each main line (03, 04)."""

    branches: list
    buffer_wake: float | None = None
    working: Assignment | None = None
    working_until: float = 0.0
    busy_in_shift: float = 0.0
    busy_total: float = 0.0
    packed_boxes: int = 0
    rack_agv_wait_seconds: float = 0.0
    rack_lock_since: dict = field(default_factory=dict)

    @property
    def capacity(self):
        return sum(branch.capacity for branch in self.branches)

    def committed(self):
        """Cartons already bound to this robot: on a branch, on the way, or being packed."""
        return sum(branch.booked() for branch in self.branches) + (self.working is not None)


class LineSimulation:
    def __init__(
        self,
        config,
        orders,
        plant,
        rng=None,
        *,
        batches=None,
        algorithm="default",
        spread_by_batch=None,
        hook_recorder=None,
        custom_hooks=None,
    ):
        self.config = config
        self.hook_recorder = hook_recorder
        self.custom_hooks = dict(custom_hooks or {})
        self.admission_policy = str(config.get("admission_policy", "default"))
        self.admission_weights = dict(config.get("admission_weights") or {})
        self.sku_policy = str(config.get("sku_policy", "default"))
        self.palletizer_policy = str(config.get("palletizer_policy", "default"))
        self.agv_dispatch_policy = str(config.get("agv_dispatch_policy", "default"))
        self.agv_aging_scale_s = float(config.get("agv_aging_scale_s", 30.0))
        if algorithm not in ORDER_ALGORITHMS:
            raise ValueError("未知组单算法")
        self.algorithm = algorithm
        self.orders = deque(orders)
        self.batches = list(batches or [])
        plan_count = max(1, len(self.batches))
        self.spread_by_batch = (True,) * plan_count if spread_by_batch is None else tuple(spread_by_batch)
        if len(self.spread_by_batch) != plan_count:
            raise ValueError("组单计划数量与备货批次数不符")
        self.batch_results = []
        self.batch_index = 0
        self.batch_start = 0.0
        self.batch_remaining = self.batches[0]["orders"] if self.batches else None
        if self.batches and sum(b["orders"] for b in self.batches) != len(orders):
            raise ValueError("批次订单数与实际订单不符")
        self.requested = sum(order.boxes for order in orders)
        self.expected_cartons = {
            (order.order_id, sku): boxes for order in orders for sku, boxes in order.demand.items()
        }
        self.packed_cartons = Counter()
        self.clock = Clock(config["shift_hours"] * 3600)
        self.layout = layout = plant["line_geometry"]
        self.records = {}
        self.feed = [[], []]
        self.lifts = [[], []]
        self.shelf = []
        self.racks = {}
        self.raw_ids = count(1)
        self.finished_ids = count(1)
        self.started = False
        self.router = DirectedRoadRouter(plant)
        self.router.home_nodes.extend(config.get("extra_starts", []))
        self.agv_time = {
            trip: config[f"agv_{trip}_seconds"] * self.service_factor(rng)
            for trip in ("supply", "source_return")
        }
        agv_factor = self.service_factor(rng)
        self.agv = AGVFleet(
            self.clock,
            config["agv_count"],
            self.router,
            config["agv_speed_mps"],
            config["agv_dock_seconds"],
            mode=config["agv_mode"],
            service_factor=agv_factor,
            fixed_times={
                "supply": self.agv_time["supply"],
                "dispatch_transfer": self.agv_time["supply"] * 0.5,
                "prefetch": self.agv_time["supply"] * 0.7,
                "return_to_dispatch": self.agv_time["source_return"] * 0.6,
                "source_return": self.agv_time["source_return"],
                "empty_return": self.agv_time["source_return"],
                "finished_pickup": self.agv_time["supply"],
                "finished_to_wip": self.agv_time["source_return"] * 0.6,
                "wip_to_loading": self.agv_time["source_return"] * 0.7,
                "empty_supply": self.agv_time["source_return"],
                "wip_store": self.agv_time["source_return"],
                "wip_return": self.agv_time["source_return"],
            },
            on_idle=self.on_agv_idle,
            dispatch_policy=self.agv_dispatch_policy,
            aging_scale_s=self.agv_aging_scale_s,
            hook_recorder=self.hook_recorder,
            custom_agv_fn=self.custom_hooks.get("agv_dispatch"),
        )
        # Layer removal is intermittent. The staging belt accepts the instantaneous
        # carton burst at its physical pitch/speed, not the average depalletizing rate.
        staging_rate = 60 * config["conveyor_speed_mps"] / config["carton_pitch_m"]
        self.box_staging = [self.conveyor(staging_rate, None) for _ in range(2)]
        self.depal_time = self.service_times("depalletizer_boxes_per_minute", rng)
        self.robot_time = self.service_times("robot_boxes_per_minute", rng)
        # Each main line releases cartons at its depalletizer's rate (no separate limit).
        self.belts = [self.conveyor(60 / t, None) for t in self.depal_time]
        speed = config["conveyor_speed_mps"]
        pitch = config["carton_pitch_m"]
        self.capacities = conveyor_capacities(config, layout)
        self.staging_capacity = self.capacities["staging_boxes"]
        self.delivery_routes = {
            (source, robot): self.delivery_route(source, robot)
            for source in range(2)
            for robot in range(len(layout["robot_x"]))
        }
        # A non-accumulating main line holds at most its CAD length divided by the pitch.
        self.main_capacity = list(self.capacities["main_line_boxes"])
        self.transport_wake = None
        # Pick position 0 is the five-slot pallet conveyor; position 1 (when enabled) is the
        # single pallet position on the other side of the depalletizer.
        self.pick_positions = config["depalletizer_pick_positions"]
        self.lanes = [
            Lane(
                stations=[Station(config["source_buffer_pallets_per_side"])]
                + [Station(1) for _ in range(self.pick_positions - 1)]
            )
            for _ in range(2)
        ]
        self.robots = [
            Robot(
                [
                    CartonBuffer(capacity, speed, pitch, length)
                    for capacity, length in zip(
                        self.capacities["branch_boxes"],
                        (branch_length_m(0, layout), branch_length_m(1, layout)),
                    )
                ]
            )
            for _ in range(len(layout["robot_x"]))
        ]
        self.slots = {}  # (robot, rack) -> active assignment; released only on final handover
        self.locked_slots = {}  # (robot, rack) -> lock state ('awaiting_agv_pickup'|'awaiting_empty_pallet'|'wip_store'|'wip_return')
        self.dispatch_slots = {}  # slot_index (0..56) -> DispatchEntry
        self.peak_dispatch_buffer = 0
        self.dispatch_buffer_hits = 0
        self.wip_slots = {}  # slot_index (0..20) -> WipEntry
        self.wip_finished_slots = {}  # slot_index (0..20) -> finished pallet staged for loading
        self.pending_wip_finished = deque()
        self.peak_wip_buffer = 0
        self.wip_moves = 0
        self.finished_to_wip_moves = 0
        self.wip_to_loading_moves = 0
        self.asrs_supply_pallets = 0
        self.return_to_dispatch_pallets = 0
        self.dispatch_overflow = 0
        self.return_to_asrs_pallets = 0
        self.pending_dispatch_returns = 0
        self.carton_seq = 0
        dock_count = len((layout.get("loading_docks") or {}).get("slots") or [])
        self.loading_dock_pallets = [0] * dock_count
        self.loading_dock_boxes = [0] * dock_count
        self.next_loading_dock = 0
        self.wip_check_wake = None
        self.shelf_empty_pallets = min(layout["shelf"]["capacity"], 36)
        self.shelf.append([0, self.shelf_empty_pallets])
        self.empty_stacks = [deque(), deque()]
        self.empty_moves = [[], []]
        self.empty_reused = [0, 0]
        self.empty_issuing = [[], []]
        self.pending_finished_deliveries = 0
        self.vision_scans = [[0, 0] for _ in range(len(layout["robot_x"]))]
        self.vision_last_scan = [[-math.inf, -math.inf] for _ in range(len(layout["robot_x"]))]
        self.dispatch_scheduled = False
        self.release_wake = None
        self.admission_rounds = 0
        self.dynamic_refills = 0
        self.peak_active_orders = 0
        self.agv_trips = Counter()
        self.source_boxes = 0
        self.returned_source_boxes = 0
        self.finished_boxes = 0
        self.finished_in_shift = 0
        self.finished_pallets = 0
        self.finished_pallets_in_shift = 0
        self.finished_time = 0.0
        self.order_started = {}
        self.order_finished = {}
        self.orders_packed_done = 0
        self.fleets = {"pick": self.agv}
        self.shipping = None
        if config.get("loading_fleet"):
            from cad2sim.kernel.shipping import Shipping
            ports = {}
            self.agv.ports = ports
            offset = self.agv.capacity
            for name in ("loading", "direct"):
                fleet = AGVFleet(
                    self.clock,
                    config[name + "_fleet"],
                    self.router,
                    config["agv_speed_mps"],
                    config["agv_dock_seconds"],
                    service_factor=agv_factor,
                    dispatch_policy=self.agv_dispatch_policy,
                    aging_scale_s=self.agv_aging_scale_s,
                    hook_recorder=self.hook_recorder,
                    custom_agv_fn=self.custom_hooks.get("agv_dispatch"),
                )
                fleet.ports = ports
                for u in fleet.units:
                    u.agv_id = f"AGV-{offset + 1}"
                    u.home_node = u.node = self.router.home_nodes[offset % len(self.router.home_nodes)]
                    offset += 1
                self.fleets[name] = fleet
            self.shipping = Shipping(self, orders)

    def service_factor(self, rng):
        spread = self.config["service_time_variation"]
        return rng.triangular(1 - spread, 1 + spread, 1) if rng else 1

    def service_times(self, key, rng):
        return [60 / rate * self.service_factor(rng) for rate in self.config[key]]

    def conveyor(self, rate, rng):
        factor = self.service_factor(rng)
        return Conveyor(
            self.clock,
            self.config["conveyor_speed_mps"],
            self.config["carton_pitch_m"],
            rate / factor,
            self.layout["unit_m"],
        )

    @staticmethod
    def rack_node(robot_index, rack):
        return f"rack:{robot_index}:{min(rack, 1)}"

    @staticmethod
    def station_in_node(side, station):
        return f"buffer{side}_in" if station == 0 else f"pick{side}"

    @staticmethod
    def station_out_node(side, station):
        return f"buffer{side}_out" if station == 0 else f"pick{side}"

    def lock_slot(self, robot_index, rack, reason):
        key = (robot_index, rack)
        self.locked_slots[key] = reason
        robot = self.robots[robot_index]
        if rack not in robot.rack_lock_since:
            robot.rack_lock_since[rack] = self.clock.now

    def unlock_slot(self, robot_index, rack):
        key = (robot_index, rack)
        self.locked_slots.pop(key, None)
        robot = self.robots[robot_index]
        since = robot.rack_lock_since.pop(rack, None)
        if since is not None:
            robot.rack_agv_wait_seconds += self.clock.now - since

    def serve_agv(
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
        self.agv_trips[trip] += 1
        role = {"direct":"direct", "wip_to_loading":"loading"}.get(trip, "pick")
        fleet = self.fleets[role] if len(self.fleets)>1 else self.agv
        fleet.request(
            trip,
            pickup_node,
            dropoff_node,
            complete,
            *args,
            priority=priority,
            on_picked=on_picked,
            carrying=carrying,
        )

    def on_agv_idle(self):
        self.try_prefetch_dispatch_buffer()

    def _current_batch_unplanned_demand(self):
        """统计当前活跃组装位、暂存半成品及本批待入位订单中尚未规划到拆垛线的 SKU 需求。"""
        total = Counter()
        for assignment in self.slots.values():
            total.update(assignment.unassigned)
        for entry in self.wip_slots.values():
            total.update(entry.assignment.unassigned)
        limit = self.batch_remaining if self.batches else len(self.orders)
        for i, order in enumerate(self.orders):
            if i >= limit or order.release_second > self.clock.now:
                break
            total.update(order.demand)
        # 扣除拆垛线上已规划、排空以及调度缓存区已预拉/在途的量
        for _, _, st in self.all_stations():
            if st.sku is not None:
                total[st.sku] = max(0, total[st.sku] - st.planned_unassigned)
            if st.next_sku is not None:
                total[st.next_sku] = max(0, total[st.next_sku] - st.next_planned)
        for lane in self.lanes:
            for sku, qty in lane.draining.items():
                total[sku] = max(0, total[sku] - qty)
        for entry in self.dispatch_slots.values():
            if not entry.reserved:
                total[entry.sku] = max(0, total[entry.sku] - entry.initial_boxes)
        return Counter({sku: qty for sku, qty in total.items() if qty > 0})

    def try_prefetch_dispatch_buffer(self):
        """当 AGV 有空闲且开启预拉时，从立库提前出库高需求 SKU 至南侧 57 位拆垛调度缓存区。"""
        if not self.config["enable_dispatch_buffer_prefetch"]:
            return
        target = self.config["dispatch_buffer_target"]
        if target <= 0 or self.agv.busy >= self.agv.capacity or self.agv.queue:
            return
        if len(self.dispatch_slots) >= target:
            return
        # 若所有订单已进入收尾且无剩余未规划需求则不再预拉
        unplanned = self._current_batch_unplanned_demand()
        if not unplanned:
            return
        free_slots = [
            idx
            for idx in range(len(self.layout["dispatch_buffer"]["slots"]))
            if idx not in self.dispatch_slots
        ]
        if not free_slots:
            return
        # 优先预拉本批未规划需求最高的 SKU（且需至少接近半托或正被活跃订单需要）
        active_skus_needed = set()
        for a in self.slots.values():
            active_skus_needed.update(sku for sku, q in a.unassigned.items() if q > 0)
        sku = max(unplanned, key=lambda s: (s in active_skus_needed, unplanned[s], s))
        pallet_boxes, layer_boxes = self.sku_profile(sku)
        slot_index = free_slots[0]  # 上排 0..21 靠近拆垛线优先
        pallet_id = f"P{next(self.raw_ids):05}"
        entry = DispatchEntry(slot_index, pallet_id, sku, pallet_boxes, layer_boxes)
        self.dispatch_slots[slot_index] = entry
        self.peak_dispatch_buffer = max(self.peak_dispatch_buffer, len(self.dispatch_slots))
        self.asrs_supply_pallets += 1
        self.serve_agv(
            "prefetch",
            "asrs_out",
            f"dispatch:{slot_index}",
            self.dispatch_pallet_arrived,
            entry,
            priority=6,
            carrying={"id": pallet_id, "kind": "raw", "boxes": pallet_boxes, "sku": sku},
        )

    def _all_remaining_unplanned_demand(self, sku):
        """统计全天所有剩余订单（跨全部批次）对该 SKU 尚未规划的需求箱数。"""
        rem = 0
        for assignment in self.slots.values():
            rem += assignment.unassigned.get(sku, 0)
        for entry in self.wip_slots.values():
            rem += entry.assignment.unassigned.get(sku, 0)
        for order in self.orders:
            rem += order.demand.get(sku, 0)
        for _, _, st in self.all_stations():
            if st.sku == sku:
                rem -= st.planned_unassigned
            if st.next_sku == sku:
                rem -= st.next_planned
        for lane in self.lanes:
            rem -= lane.draining.get(sku, 0)
        for entry in self.dispatch_slots.values():
            if entry.sku == sku and not entry.reserved:
                rem -= entry.initial_boxes
        return max(0, rem)

    def dispatch_pallet_arrived(self, entry):
        entry.arrived = True
        self.schedule_dispatch()

    def schedule_wip_check(self):
        if not self.config["enable_wip_buffer"]:
            return
        if not self.orders or (self.batches and self.batch_remaining <= 0):
            return
        if len(self.wip_slots) + len(self.wip_finished_slots) >= len(self.layout["wip_buffer"]["slots"]):
            return
        idle_limit = self.config["wip_idle_seconds"]
        now = self.clock.now
        earliest = math.inf
        for a in self.slots.values():
            if a.rack_locked or a.pallet_boxes <= 0 or a.dispatched_for_pallet != a.pallet_boxes:
                continue
            due = a.last_packed_at + idle_limit
            if due > now + 1e-6:
                earliest = min(earliest, due)
        if math.isfinite(earliest) and (self.wip_check_wake is None or earliest < self.wip_check_wake - 1e-6):
            self.wip_check_wake = earliest
            self.clock.after(earliest - now, self.wake_wip_check, earliest)

    def wake_wip_check(self, scheduled):
        if self.wip_check_wake == scheduled:
            self.wip_check_wake = None
            self.schedule_dispatch()

    def check_wip_offload(self):
        """检查是否有半成品托长期缺料阻塞且存在待入位新单；满足时由 AGV 移至 21 位中转缓存区。"""
        if not self.config["enable_wip_buffer"]:
            return
        if not self.orders or (self.batches and self.batch_remaining <= 0):
            return
        if len(self.wip_slots) + len(self.wip_finished_slots) >= len(self.layout["wip_buffer"]["slots"]):
            return
        # 若本批待入位订单还未到放单时刻，不腾位
        if self.orders[0].release_second > self.clock.now:
            return
        now = self.clock.now
        idle_limit = self.config["wip_idle_seconds"]
        # 收集当前拆垛机活跃、预供、排空中的所有 SKU
        fed_skus = self.active_skus() | {sku for lane in self.lanes for sku in lane.draining}
        candidates = []
        for slot, a in list(self.slots.items()):
            if a.rack_locked or slot in self.locked_slots:
                continue
            # 必须已有半成品托且当前无在途/分支箱指向该订单，防止箱子落空
            if a.pallet_boxes <= 0 or a.dispatched_for_pallet != a.pallet_boxes:
                continue
            if now - a.last_packed_at < idle_limit - 1e-6:
                continue
            needed_skus = {sku for sku, q in a.unassigned.items() if q > 0}
            if not needed_skus or (needed_skus & fed_skus):
                continue
            candidates.append((a.last_packed_at, slot, a))
        if not candidates:
            return
        candidates.sort(key=lambda item: item[0])
        _, slot, assignment = candidates[0]
        free_wip = next(
            (
                idx
                for idx in range(len(self.layout["wip_buffer"]["slots"]))
                if idx not in self.wip_slots and idx not in self.wip_finished_slots
            ),
            None,
        )
        if free_wip is None:
            return
        r, rack = slot
        del self.slots[slot]
        assignment.rack_locked = True
        assignment.wip_slot = free_wip
        entry = WipEntry(free_wip, assignment, arrived=False, recalling=False)
        self.wip_slots[free_wip] = entry
        self.peak_wip_buffer = max(self.peak_wip_buffer, len(self.wip_slots) + len(self.wip_finished_slots))
        self.wip_moves += 1
        self.lock_slot(r, rack, "wip_store")
        self.serve_agv(
            "wip_store",
            self.rack_node(r, rack),
            f"wip:{free_wip}",
            self.wip_stored,
            entry,
            priority=5,
            on_picked=partial(self.wip_store_picked, r, rack, entry),
            carrying={"id": assignment.pallet_id, "kind": "finished", "boxes": assignment.pallet_boxes},
        )

    def wip_store_picked(self, robot_index, rack, entry, unit, seconds, path):
        # 组装位已空出，按空托补位口径准备释放
        self._begin_empty_pallet_replenish(robot_index, rack, None, True)

    def wip_stored(self, entry):
        entry.arrived = True
        self.schedule_dispatch()

    def try_recall_wip_order(self, free_slots):
        """若有中转半成品对应的 SKU 正在供料，或已无其他待入位新单，则召回半成品托回码垛位。"""
        if not free_slots or not self.wip_slots:
            return False
        ready_entries = [e for e in self.wip_slots.values() if e.arrived and not e.recalling]
        if not ready_entries:
            return False
        fed_skus = self.active_skus() | {sku for lane in self.lanes for sku in lane.draining}
        no_new_orders = (
            (self.shipping and not self.shipping.delayed and not self.shipping.free)
            or (not self.orders)
            or (self.batches and self.batch_remaining <= 0)
            or (self.orders[0].release_second > self.clock.now)
        )
        # 优先召回命中的半成品；无新单时强制召回全部暂存半成品
        chosen = None
        for entry in ready_entries:
            needed = {sku for sku, q in entry.assignment.unassigned.items() if q > 0}
            if needed & fed_skus:
                chosen = entry
                break
        if chosen is None and no_new_orders:
            chosen = ready_entries[0]
        if chosen is None:
            return False
        # 选择负载最轻的空闲组装位
        loads = [0] * len(self.robots)
        for a in self.slots.values():
            loads[a.robot_index] += a.order.boxes - a.packed
        r, rack = min(free_slots, key=lambda s: (loads[s[0]], s[0], s[1]))
        chosen.recalling = True
        self.lock_slot(r, rack, "wip_return")
        self.serve_agv(
            "wip_return",
            f"wip:{chosen.slot_index}",
            self.rack_node(r, rack),
            self.wip_returned,
            r,
            rack,
            chosen,
            priority=3,
            on_picked=partial(self.wip_return_picked, r, rack, chosen),
            carrying={
                "id": chosen.assignment.pallet_id,
                "kind": "finished",
                "boxes": chosen.assignment.pallet_boxes,
            },
        )
        return True

    def wip_return_picked(self, robot_index, rack, entry, unit, seconds, path):
        self.wip_slots.pop(entry.slot_index, None)
        self._drain_pending_wip_finished()

    def wip_returned(self, robot_index, rack, entry):
        assignment = entry.assignment
        assignment.robot_index = robot_index
        assignment.rack = rack
        assignment.rack_locked = False
        assignment.wip_slot = None
        assignment.last_packed_at = self.clock.now
        self.unlock_slot(robot_index, rack)
        self.slots[robot_index, rack] = assignment
        self.peak_active_orders = max(self.peak_active_orders, len(self.slots))
        self.schedule_dispatch()
        self.pump_transport()

    def lane_state(self, side, state):
        lane = self.lanes[side]
        if lane.state != state:
            lane.state_seconds[lane.state] += self.clock.now - lane.state_since
            lane.state, lane.state_since = state, self.clock.now

    def lane_states(self, side):
        lane = self.lanes[side]
        result = lane.state_seconds.copy()
        result[lane.state] += self.clock.now - lane.state_since
        return dict(result)

    def schedule_dispatch(self):
        if not self.dispatch_scheduled:
            self.dispatch_scheduled = True
            self.clock.after(0, self.dispatch)

    def wake_release(self, at):
        if self.release_wake == at:
            self.release_wake = None
            self.schedule_dispatch()

    def remaining_by_robot(self):
        demand = [Counter() for _ in self.robots]
        for assignment in self.slots.values():
            demand[assignment.robot_index].update(assignment.unassigned)
        return demand

    def choose_admission(self, candidates, free):
        loads = [0] * len(self.robots)
        robot_skus = [set() for _ in self.robots]
        for assignment in self.slots.values():
            loads[assignment.robot_index] += assignment.order.boxes - assignment.packed
            robot_skus[assignment.robot_index].update(
                sku for sku, q in assignment.unassigned.items() if q > 0
            )
        # Fill an empty robot before assigning a second order to any robot.
        occupied = {i for i, _ in self.slots}
        free_eff = [slot for slot in free if slot[0] not in occupied] or free
        if self.algorithm == "default":
            def_idx = 0
            def_slot = min(free_eff, key=lambda slot: (loads[slot[0]] * self.robot_time[slot[0]], slot))
        elif self.algorithm == "palletizing":
            def_idx, def_slot = self.choose_palletizing_admission(
                candidates, free_eff, self.remaining_by_robot(), loads
            )
        else:
            def_idx, def_slot = self.choose_continuous_admission(
                candidates, free_eff, self.remaining_by_robot(), loads
            )

        custom_adm = self.custom_hooks.get("admission")
        custom_pal = self.custom_hooks.get("palletizer")
        chosen_idx, adm_reason = def_idx, "default"
        if self.admission_policy != "default" or custom_adm is not None:
            from cad2sim.plugins.strategies.policies import select_admission

            cand_snaps = [
                {
                    "index": i,
                    "order_id": o.order_id,
                    "release_second": o.release_second,
                    "boxes": o.boxes,
                    "demand": dict(o.demand),
                }
                for i, o in enumerate(candidates)
            ]
            disp_skus = Counter()
            for entry in self.dispatch_slots.values():
                if entry.arrived and not entry.reserved:
                    disp_skus[entry.sku] += entry.initial_boxes
            chosen_idx, adm_reason = select_admission(
                self.admission_policy,
                cand_snaps,
                def_idx,
                active_skus=self.active_skus(),
                dispatch_skus=disp_skus,
                custom_fn=custom_adm,
                state_snapshot={
                    "now_s": self.clock.now,
                    "active_skus": sorted(self.active_skus()),
                    "admission_weights": self.admission_weights,
                },
            )
        if self.hook_recorder is not None and len(candidates) > 1:
            self.hook_recorder.record(
                "admission",
                time_s=self.clock.now,
                default_choice=candidates[def_idx].order_id,
                chosen=candidates[chosen_idx].order_id,
                reason=adm_reason,
                feasible_count=len(candidates),
            )

        chosen_slot, pal_reason = def_slot, "default"
        if self.palletizer_policy != "default" or custom_pal is not None:
            from cad2sim.plugins.strategies.policies import select_palletizer_slot

            chosen_slot, pal_reason = select_palletizer_slot(
                self.palletizer_policy,
                free_eff,
                dict(candidates[chosen_idx].demand),
                loads,
                self.robot_time,
                robot_skus,
                def_slot,
                custom_fn=custom_pal,
            )
        if self.hook_recorder is not None and len(free_eff) > 1:
            self.hook_recorder.record(
                "palletizer",
                time_s=self.clock.now,
                default_choice=f"R{def_slot[0] + 1}:{def_slot[1]}",
                chosen=f"R{chosen_slot[0] + 1}:{chosen_slot[1]}",
                reason=pal_reason,
                feasible_count=len(free_eff),
            )
        return chosen_idx, chosen_slot

    def choose_continuous_admission(self, candidates, free, demand, loads):
        """Fill the lightest available robot and avoid concentrating SKU demand."""
        slot = min(free, key=lambda s: (loads[s[0]] * self.robot_time[s[0]], s))
        r = slot[0]
        active = self.active_skus()

        def matching(order):
            return sum(
                min(q, 60 / self.robot_time[r])
                for sku, q in order.demand.items()
                if sku in active and not demand[r][sku]
            )

        if not self.slots or not self.spread_by_batch[self.batch_index]:
            return max(
                range(len(candidates)), key=lambda i: (matching(candidates[i]), candidates[i].boxes, -i)
            ), slot

        depal_time = min(self.depal_time)
        totals = sum(demand, Counter())
        peak = {sku: max(row[sku] * time for row, time in zip(demand, self.robot_time)) for sku in totals}

        def score(i):
            order = candidates[i]
            # Extra seconds when one receiver needs longer than the whole SKU
            # takes to depalletize. Normalize by order size before comparing.
            concentration = 0.0
            for sku, quantity in order.demand.items():
                before = max(0, peak.get(sku, 0) - totals[sku] * depal_time)
                after = max(
                    0,
                    max(peak.get(sku, 0), (demand[r][sku] + quantity) * self.robot_time[r])
                    - (totals[sku] + quantity) * depal_time,
                )
                concentration += after - before
            priority = matching(order) - 10 * concentration / order.boxes + order.boxes / 180
            return round(priority, 6), order.boxes, -i

        return max(range(len(candidates)), key=score), slot

    def initial_continuous_plan(self, candidates, free):
        """Compare three initial assignments, then spread their SKU demand."""
        rates = [60 / t for t in self.robot_time]
        limit = max(60 / t for t in self.depal_time)
        seeds = sorted(range(len(candidates)), key=lambda i: (-candidates[i].boxes, i))[:3]

        def build(seed):
            demand = [Counter() for _ in self.robots]
            loads = [0] * len(self.robots)
            pool = list(candidates)
            available = list(free)
            plan = []
            while pool and available:
                eligible = [slot for slot in available if not loads[slot[0]]] or available
                if not plan:
                    i, slot = seed, min(eligible, key=lambda s: (self.robot_time[s[0]], s))
                else:
                    i, slot = self.choose_continuous_admission(pool, eligible, demand, loads)
                order = pool.pop(i)
                available.remove(slot)
                demand[slot[0]].update(order.demand)
                loads[slot[0]] += order.boxes
                plan.append((order, slot))
            totals = Counter()
            for row in demand:
                totals.update(row)
            # Weighted sustained single-SKU throughput over the whole initial set.
            # Two-minute demand cap discourages short-lived nominal coverage.
            useful = sum(
                q * min(limit, sum(min(row[sku] / 2, rate) for row, rate in zip(demand, rates)))
                for sku, q in totals.items()
            )
            score = (useful / max(1, totals.total()), -max(q * t for q, t in zip(loads, self.robot_time)))
            return score, plan

        plan = max((build(seed) for seed in seeds), key=lambda item: item[0])[1]
        if self.spread_by_batch[self.batch_index]:
            return self.spread_initial_assignments(plan)
        return plan

    def spread_initial_assignments(self, plan):
        """Swap starting orders between robots while all racks are still free."""
        orders, slots = map(list, zip(*plan))
        depal_time = min(self.depal_time)

        def penalty():
            demand = [Counter() for _ in self.robots]
            for order, (robot, _) in zip(orders, slots):
                demand[robot].update(order.demand)
            totals = sum(demand, Counter())
            concentration = sum(
                max(
                    0,
                    max(row[sku] * time for row, time in zip(demand, self.robot_time))
                    - quantity * depal_time,
                )
                for sku, quantity in totals.items()
            )
            longest = max(row.total() * time for row, time in zip(demand, self.robot_time))
            return concentration + 0.12 * longest

        best_penalty = penalty()
        for _ in range(6):
            best_swap = None
            for a, b in combinations(range(len(orders)), 2):
                if slots[a][0] == slots[b][0]:
                    continue
                orders[a], orders[b] = orders[b], orders[a]
                candidate_penalty = penalty()
                orders[a], orders[b] = orders[b], orders[a]
                if candidate_penalty < best_penalty:
                    best_penalty = candidate_penalty
                    best_swap = a, b
            if best_swap is None:
                break
            a, b = best_swap
            orders[a], orders[b] = orders[b], orders[a]
        return list(zip(orders, slots))

    # 码垛连续作业优先: the two depalletizers now outpace the seven palletizers, so robot
    # time is the scarce resource. Orders are matched so that each running SKU feeds several
    # robots at once and every rack that opens gets work that is (or soon will be) on a line.
    def lane_rates(self):
        spacing = 60 * self.config["conveyor_speed_mps"] / self.config["carton_pitch_m"]
        return [min(60 / t, spacing) for t in self.depal_time]

    def robots_per_lane(self):
        """How many robots one main line can keep fully busy at its release limit."""
        return max(1.0, max(self.lane_rates()) * min(self.robot_time) / 60)

    @staticmethod
    def sku_sharing(demand, exclude=None):
        """Number of robots, other than `exclude`, that still need each SKU."""
        sharing = Counter()
        for robot, row in enumerate(demand):
            if robot != exclude:
                sharing.update(sku for sku, quantity in row.items() if quantity > 0)
        return sharing

    def palletizing_order_score(self, order, robot, demand, sharing, active, largest):
        parallel = self.robots_per_lane()
        rate = 60 / self.robot_time[robot]
        boxes = order.boxes
        # Share of the order whose SKU other robots also need: one SKU run then
        # supplies several palletizers in parallel instead of a single one.
        shared = sum(q * min(sharing[sku], parallel) for sku, q in order.demand.items()) / (boxes * parallel)
        # Cartons the robot can start on right away from the SKUs on (or next on) the lines.
        immediate = sum(min(q, 2 * rate) for sku, q in order.demand.items() if sku in active) / (2 * rate)
        # The same SKU twice on one robot lengthens that robot's queue for it.
        own = sum(min(q, demand[robot][sku]) for sku, q in order.demand.items()) / boxes
        # Longer orders first keeps the end of the batch balanced across robots.
        size = boxes / largest
        return shared + 0.25 * min(immediate, 2) - 0.5 * own + 0.35 * size

    def choose_palletizing_admission(self, candidates, free, demand, loads):
        """Open the rack of the robot that runs out of work first and match an order to it."""
        slot = min(free, key=lambda s: (loads[s[0]] * self.robot_time[s[0]], s))
        robot = slot[0]
        active = self.active_skus()
        sharing = self.sku_sharing(demand, robot)
        largest = max(order.boxes for order in candidates)
        if not self.spread_by_batch[self.batch_index]:
            # Compact variant: order matching only, without the size preference.
            largest = math.inf

        def score(i):
            value = self.palletizing_order_score(candidates[i], robot, demand, sharing, active, largest)
            return round(value, 6), candidates[i].boxes, -i

        return max(range(len(candidates)), key=score), slot

    def initial_palletizing_plan(self, candidates, free):
        """Pick a starting group of orders with many common SKUs, then balance the robots."""
        slots = len(free)
        parallel = self.robots_per_lane()
        largest = max(order.boxes for order in candidates)
        popularity = Counter(sku for order in candidates for sku in order.demand)
        size_weight = 0.35 if self.spread_by_batch[self.batch_index] else 0.0

        def overlap(order, union):
            return sum(q for sku, q in order.demand.items() if union[sku]) / order.boxes

        def group(seed):
            chosen = [seed]
            union = Counter(candidates[seed].demand)
            pool = [i for i in range(len(candidates)) if i != seed]
            while pool and len(chosen) < slots:
                best = max(
                    pool,
                    key=lambda i: (
                        round(overlap(candidates[i], union) + size_weight * candidates[i].boxes / largest, 6),
                        -i,
                    ),
                )
                pool.remove(best)
                chosen.append(best)
                union.update(candidates[best].demand)
            return chosen

        def assign(chosen):
            # Longest order first onto the robot with the least work; one order per
            # robot before any robot receives its second order.
            loads = [0.0] * len(self.robots)
            used = Counter()
            available = list(free)
            plan = []
            for i in sorted(chosen, key=lambda i: (-candidates[i].boxes, i)):
                fewest = min(used[s[0]] for s in available)
                slot = min(
                    (s for s in available if used[s[0]] == fewest),
                    key=lambda s: (loads[s[0]] * self.robot_time[s[0]], s),
                )
                available.remove(slot)
                used[slot[0]] += 1
                loads[slot[0]] += candidates[i].boxes
                plan.append((candidates[i], slot))
            return self.spread_initial_assignments(plan)

        def evaluate(plan):
            demand = [Counter() for _ in self.robots]
            for order, (robot, _) in plan:
                demand[robot].update(order.demand)
            totals = sum(demand, Counter())
            robots = Counter()
            for row in demand:
                robots.update(sku for sku in row)
            # Boxes-weighted number of robots that each SKU run can supply at once.
            parallelism = sum(q * min(robots[sku], parallel) for sku, q in totals.items()) / max(
                1, totals.total()
            )
            longest = max(row.total() * t for row, t in zip(demand, self.robot_time))
            return round(parallelism, 6), -round(longest, 6)

        ranked = sorted(
            range(len(candidates)),
            key=lambda i: (
                -sum(q * popularity[sku] for sku, q in candidates[i].demand.items()) / candidates[i].boxes
                - size_weight * candidates[i].boxes / largest,
                i,
            ),
        )
        seeds = list(
            dict.fromkeys(
                ranked[:3] + sorted(range(len(candidates)), key=lambda i: (-candidates[i].boxes, i))[:1]
            )
        )
        plans = [assign(group(seed)) for seed in seeds]
        return max(plans, key=evaluate)

    def forecast_after_reserved(self, demand, sku, reserved):
        """Estimate demand after existing useful-carton reservations are consumed.

        This is a scoring forecast only: the live reservation count is unchanged.
        """
        forecast = [row.copy() for row in demand]
        if sku is None or not reserved:
            return forecast
        # Water-fill in bulk rather than iterating over every carton.
        while reserved:
            targets = [r for r, row in enumerate(forecast) if row[sku] > 0]
            if not targets:
                break
            share = max(1, min(reserved // len(targets), min(forecast[r][sku] for r in targets)))
            for r in targets:
                take = min(share, reserved, forecast[r][sku])
                forecast[r][sku] -= take
                reserved -= take
                if not reserved:
                    break
        return forecast

    def prefetch_continuous(self, side, station, demand):
        """Re-evaluate at a pallet boundary; never interrupt an active pallet."""
        st = self.lanes[side].stations[station]
        if st.sku is None or st.next_sku is not None or st.pending or len(st.table) != 1:
            return
        if station == 0 and len(st.table) >= st.limit:
            return
        forecast = self.forecast_after_reserved(demand, st.sku, st.planned_unassigned)

        def score(sku):
            return self.sku_sets_score(self.lane_sets({(side, station): sku}), forecast)

        alternatives = self.available_skus(forecast)
        # The current SKU may continue if its residual workload still supports
        # good throughput. A tie avoids an unnecessary SKU switch.
        if sum(row[st.sku] for row in forecast):
            alternatives.append(st.sku)
        if not alternatives:
            return
        sku = max(alternatives, key=lambda candidate: (score(candidate), candidate == st.sku))
        limit = self.run_limit(sku, forecast)
        if sku == st.sku:
            if limit is not None and st.planned_unassigned > limit:
                return  # Decide again closer to the end of the current slice.
            st.planned_unassigned += self.plan_sku(
                side, station, sku, demand, st.planned_unassigned, one_pallet=True, limit=limit
            )
        else:
            st.next_sku = sku
            st.next_planned = self.plan_sku(side, station, sku, demand, 0, one_pallet=True, limit=limit)

    def dispatch(self):
        self.dispatch_scheduled = False
        # Four independent preparation windows remain; rolling refill is inside each one.
        if (
            not self.orders
            and not self.slots
            and not self.locked_slots
            and not self.wip_slots
            and not self.wip_finished_slots
            and not self.pending_wip_finished
            and self.pending_finished_deliveries == 0
        ):
            # 全天收尾时，将拆垛调度缓存区中未消耗完的留存余料托盘送回立库以保证物料守恒
            for idx, entry in list(self.dispatch_slots.items()):
                if (entry.reused or self.shipping) and entry.arrived and not entry.reserved:
                    if not entry.reused:
                        self.source_boxes += entry.initial_boxes
                    self.dispatch_slots.pop(idx, None)
                    self.pending_dispatch_returns += 1
                    self.return_to_asrs_pallets += 1
                    self.serve_agv(
                        "source_return",
                        f"dispatch:{idx}",
                        "asrs_return",
                        self.dispatch_reused_returned,
                        entry.initial_boxes,
                        priority=0,
                        carrying={"id": entry.pallet_id, "kind": "raw", "boxes": entry.initial_boxes, "sku": entry.sku},
                    )
        if (
            self.batches
            and self.batch_remaining == 0
            and (not self.shipping or (not self.shipping.active and not self.shipping.pending_batch))
            and not self.slots
            and not self.locked_slots
            and not self.wip_slots
            and not self.wip_finished_slots
            and not self.pending_wip_finished
            and self.pending_finished_deliveries == 0
            and self.pending_dispatch_returns == 0
        ):
            if any(st.sku is not None for _, _, st in self.all_stations()) or any(
                lane.draining or lane.in_transit for lane in self.lanes
            ):
                # Idle SKU locks are cleared below before checking the boundary again.
                pass
            elif all(not f.busy and not f.queue for f in self.fleets.values()) and self.batch_index < len(self.batches):
                batch = self.batches[self.batch_index]
                elapsed = self.clock.now - self.batch_start
                self.batch_results.append(
                    batch
                    | {
                        "start_seconds": round(self.batch_start, 6),
                        "finish_seconds": round(self.clock.now, 6),
                        "elapsed_seconds": round(elapsed, 6),
                        "within_window": elapsed <= batch["window_hours"] * 3600,
                    }
                )
                self.batch_index += 1
                self.batch_start = self.clock.now
                if self.batch_index < len(self.batches):
                    self.batch_remaining = self.batches[self.batch_index]["orders"]
                    if self.shipping:
                        self.shipping.next_batch()
                else:
                    self.finished_time = self.clock.now
        # 先检查是否需要将长期缺料阻塞的半成品移入 21 位中转缓存区，腾出组装位
        if not self.shipping or self.shipping.delayed or self.shipping.free:
            self.check_wip_offload()
        # 若有空闲组装位，优先检查是否应召回中转缓存区中的半成品托
        while True:
            free = [
                (r, rack)
                for r in range(len(self.robots))
                for rack in range(self.config["order_slots_per_robot"])
                if (r, rack) not in self.slots and (r, rack) not in self.locked_slots
            ]
            if not free or not self.try_recall_wip_order(free):
                break
        admitted = 0
        initial_plan = deque()
        use_custom_adm = (
            self.admission_policy != "default"
            or self.palletizer_policy != "default"
            or "admission" in self.custom_hooks
            or "palletizer" in self.custom_hooks
        )
        while self.orders and (not self.batches or self.batch_remaining > 0):
            if self.shipping and not self.shipping.delayed and not self.shipping.free:
                break
            free = [
                (r, rack)
                for r in range(len(self.robots))
                for rack in range(self.config["order_slots_per_robot"])
                if (r, rack) not in self.slots and (r, rack) not in self.locked_slots
            ]
            if not free:
                break
            candidates = []
            limit = self.batch_remaining if self.batches else len(self.orders)
            for i, order in enumerate(self.orders):
                if i >= limit or order.release_second > self.clock.now:
                    break
                candidates.append(order)
            if not candidates:
                at = self.orders[0].release_second
                if self.release_wake != at:
                    self.release_wake = at
                    self.clock.after(at - self.clock.now, self.wake_release, at)
                break
            if (
                not use_custom_adm
                and self.algorithm != "default"
                and not self.slots
                and not self.locked_slots
                and not self.wip_slots
                and not admitted
            ):
                planner = (
                    self.initial_palletizing_plan
                    if self.algorithm == "palletizing"
                    else self.initial_continuous_plan
                )
                initial_plan.extend(planner(candidates, free))
            if initial_plan:
                planned_order, slot = initial_plan.popleft()
                index = next(i for i, order in enumerate(candidates) if order is planned_order)
            else:
                index, slot = self.choose_admission(candidates, free)
            order = self.orders[index]
            del self.orders[index]
            if self.shipping and not self.shipping.delayed:
                self.shipping.admit(order.order_id)
            if self.batches:
                self.batch_remaining -= 1
            if self.slots and (self.order_finished or self.orders_packed_done) and admitted == 0:
                self.dynamic_refills += 1
            self.order_started[order.order_id] = self.clock.now
            assignment = Assignment(order, *slot)
            assignment.last_packed_at = self.clock.now
            self.slots[slot] = assignment
            self.peak_active_orders = max(self.peak_active_orders, len(self.slots))
            admitted += 1
        self.admission_rounds += bool(admitted)
        # Lock both current and prefetched SKU across the two lanes. Once a
        # next pallet is reserved, freeze the current run; later demand is served
        # on a subsequent run rather than inserting pallets ahead of that pallet.
        demand = self.remaining_by_robot()
        cleared = False
        for side, station, st in self.all_stations():
            lane = self.lanes[side]
            if st.sku is None:
                continue
            if st.next_sku is None and self.algorithm == "default":
                st.planned_unassigned += self.plan_sku(side, station, st.sku, demand, st.planned_unassigned)
            if not any(p.sku == st.sku for p in [*st.pending, *st.table]):
                # The last carton has physically left the depalletizer. Do
                # not hold the next raw pallet merely because old cartons
                # still occupy the independently bounded FIFO staging belt.
                if st.planned_unassigned:
                    lane.draining[st.sku] = st.planned_unassigned
                    lane.draining_robots[st.sku] = st.run_robots
                else:
                    lane.run_robot_counts.append(len(st.run_robots))
                st.run_robots = set()
                st.sku, st.next_sku = st.next_sku, None
                st.planned_unassigned, st.next_planned = st.next_planned, 0
                if st.sku is not None:
                    st.sku_runs += 1
                    if self.algorithm == "default":
                        st.planned_unassigned += self.plan_sku(
                            side, station, st.sku, demand, st.planned_unassigned
                        )
                else:
                    cleared = True
        # These quantities stay fixed during candidate scoring in this event.
        # A rack can finish iff every outstanding SKU is in the proposed set.
        self._finishable = []
        for assignment in self.slots.values():
            needed = {sku for sku, n in assignment.unassigned.items() if n}
            if needed and len(needed) <= 2 * self.pick_positions:
                quick = (
                    self.algorithm != "default"
                    and assignment.unassigned.total() <= 120 / self.robot_time[assignment.robot_index]
                )
                self._finishable.append((needed, quick))
        committed = [robot.committed() for robot in self.robots]
        self._robot_rates = [60 / t for t in self.robot_time]
        self._line_rates = self.lane_rates()
        self._free_capacity = {
            m: [max(0.0, rate * m - c) for rate, c in zip(self._robot_rates, committed)] for m in (1, 3, 6)
        }
        # Evaluate a pair jointly if both machines are free; otherwise match
        # the SKUs already locked elsewhere without interrupting any run.
        if all(st.sku is None for _, _, st in self.all_stations()):
            skus = self.available_skus(demand)
            if len(skus) >= 2:
                pair = max(
                    ((a, b) for a in skus for b in skus if a != b),
                    key=lambda pair: self.sku_pair_score(*pair, demand),
                )
                for side, sku in enumerate(pair):
                    self.activate_sku(side, 0, sku, demand)
        for side, station, st in self.all_stations():
            if st.sku is None:
                sku = self.choose_sku(side, station, demand)
                if sku is not None:
                    self.activate_sku(side, station, sku, demand)
        for side, lane in enumerate(self.lanes):
            # Reserve current pallet positions first, then immediately prefetch
            # without waiting for the first AGV to arrive.
            self.fill_source_buffer(side)
            for station, st in enumerate(lane.stations):
                # Reserve at most one next-SKU pallet per position to overlap AGV travel
                # with current dismantling, without two SKUs sharing one position.
                if self.algorithm != "default":
                    self.prefetch_continuous(side, station, demand)
                elif (
                    st.sku is not None
                    and st.next_sku is None
                    and not st.pending
                    and 0 < len(st.table) <= 2
                    and len(st.table) < st.limit
                ):
                    sku = self.choose_sku(side, station, demand)
                    if sku is not None:
                        st.next_sku = sku
                        st.next_planned = self.plan_sku(side, station, sku, demand, 0, one_pallet=True)
            self.fill_source_buffer(side)
            self.pump_lane(side)
        # 调度缓存区预拉与半成品超时唤醒
        self.try_prefetch_dispatch_buffer()
        if not self.shipping or self.shipping.delayed or self.shipping.free:
            self.schedule_wip_check()
        if cleared and not self.slots:
            self.schedule_dispatch()

    def all_stations(self):
        return [
            (side, station, st)
            for side, lane in enumerate(self.lanes)
            for station, st in enumerate(lane.stations)
        ]

    def active_skus(self):
        return {sku for _, _, st in self.all_stations() for sku in (st.sku, st.next_sku) if sku is not None}

    def lane_sets(self, override=None):
        """SKUs each depalletizer is (or will next be) feeding, one per pick position."""
        sets = [[], []]
        for side, station, st in self.all_stations():
            sku = st.next_sku or st.sku
            if override and (side, station) in override:
                sku = override[side, station]
            if sku is not None:
                sets[side].append(sku)
        return sets

    def record_feed(self, side):
        lane = self.lanes[side]
        self.feed[side].append(
            [
                self.clock.now,
                [[p.remaining_boxes for p in st.table if p.at_table] for st in lane.stations],
                len(self.empty_stacks[side]),
            ]
        )

    def activate_sku(self, side, station, sku, demand):
        st = self.lanes[side].stations[station]
        st.sku = sku
        st.sku_runs += 1
        st.planned_unassigned += self.plan_sku(
            side,
            station,
            sku,
            demand,
            0,
            one_pallet=self.algorithm != "default",
            limit=self.run_limit(sku, demand),
        )

    def available_skus(self, demand):
        locked = self.active_skus() | {sku for lane in self.lanes for sku in lane.draining}
        return sorted({sku for row in demand for sku, q in row.items() if q > 0 and sku not in locked})

    def sku_pair_score(self, a, b, demand):
        return self.sku_sets_score([[a] if a is not None else [], [b] if b is not None else []], demand)

    def sku_sets_score(self, sets, demand):
        # Exact two-source max-flow bound: each depalletizer can feed every robot
        # with any of its SKUs, and each robot has one shared capacity even with
        # two active order racks.
        rates, line = self._robot_rates, self._line_rates
        qa, qb = [
            [row[skus[0]] for row in demand]
            if len(skus) == 1
            else [sum(row[sku] for sku in skus) for row in demand]
            for skus in sets
        ]
        skus = {sku for group in sets for sku in group}

        def throughput(minutes):
            x = [min(q / minutes, r) for q, r in zip(qa, rates)]
            y = [min(q / minutes, r) for q, r in zip(qb, rates)]
            return min(
                sum(line),
                line[0] + sum(y),
                line[1] + sum(x),
                sum(min(r, p + q) for r, p, q in zip(rates, x, y)),
            )

        # Prefer combinations freeing a rack, if their useful throughput is similar.
        near_done = quick = 0
        for needed, urgent in self._finishable:
            if needed <= skus:
                near_done += 1
                quick += urgent
        if self.algorithm == "palletizing":
            # Robot-side flow: cartons already committed to a robot cover the first part
            # of the horizon, so robots that are about to run dry gain the most.
            def fed(minutes):
                caps = self._free_capacity[minutes]
                x = [min(q, c) for q, c in zip(qa, caps)]
                y = [min(q, c) for q, c in zip(qb, caps)]
                return (
                    min(
                        sum(line) * minutes,
                        line[0] * minutes + sum(y),
                        line[1] * minutes + sum(x),
                        sum(min(c, p + q) for c, p, q in zip(caps, x, y)),
                    )
                    / minutes
                )

            robots = sum(1 for p, q in zip(qa, qb) if p + q > 0)
            return (
                round(fed(1) + 0.6 * fed(3) + 0.3 * fed(6) + 3 * quick, 6),
                robots,
                near_done,
                sum(qa) + sum(qb),
            )
        if self.algorithm == "continuous":
            return (
                round(throughput(1) + 0.3 * throughput(2) + 3 * quick, 6),
                round(throughput(1), 6),
                near_done,
                sum(qa) + sum(qb),
            )
        return (round(throughput(1), 6), round(throughput(2), 6), near_done, sum(qa) + sum(qb))

    def choose_sku(self, side, station, demand):
        skus = self.available_skus(demand)
        if not skus:
            return None
        scores = {sku: self.sku_sets_score(self.lane_sets({(side, station): sku}), demand) for sku in skus}
        default_sku = max(skus, key=lambda sku: scores[sku])
        custom_sku_fn = self.custom_hooks.get("sku")
        chosen, reason = default_sku, "default"
        if self.sku_policy != "default" or custom_sku_fn is not None:
            from cad2sim.plugins.strategies.policies import select_sku

            disp_reused = Counter()
            disp_any = Counter()
            for entry in self.dispatch_slots.values():
                if entry.arrived and not entry.reserved:
                    disp_any[entry.sku] += entry.initial_boxes
                    if entry.reused:
                        disp_reused[entry.sku] += entry.initial_boxes
            robot_sku_demand = {s: sum(row[s] for row in demand) for s in skus}
            robot_sku_count = {s: sum(1 for row in demand if row[s] > 0) for s in skus}
            next_rank: dict[str, int] = {}
            for pos, order in enumerate(self.orders):
                for s in order.demand:
                    if s not in next_rank:
                        next_rank[s] = pos
            chosen, reason = select_sku(
                self.sku_policy,
                skus,
                default_sku,
                dispatch_reused_skus=disp_reused,
                dispatch_any_skus=disp_any,
                robot_sku_demand=robot_sku_demand,
                robot_sku_count=robot_sku_count,
                next_batch_need_rank=next_rank,
                default_scores=scores,
                custom_fn=custom_sku_fn,
            )
        if self.hook_recorder is not None and len(skus) > 1:
            self.hook_recorder.record(
                "sku",
                time_s=self.clock.now,
                default_choice=default_sku,
                chosen=chosen,
                reason=reason,
                feasible_count=len(skus),
            )
        return chosen

    def sku_profile(self, sku):
        profile = self.config["sku_profiles"].get(sku)
        if profile:
            return profile["pallet_boxes"], profile["layer_boxes"]
        return self.config["source_pallet_boxes"], self.config["boxes_per_layer"]

    def run_limit(self, sku, demand):
        """Palletizer-first SKU runs cover only what the robots absorb in a short slice.

        Whole layers are planned, so the two lines can rotate SKUs often enough to keep
        every robot supplied instead of one SKU blocking a line for a few robots.
        """
        if self.algorithm != "palletizing":
            return None
        _, layer_boxes = self.sku_profile(sku)
        absorb = sum(
            min(row[sku], self.config["slice_minutes"] * 60 / t) for row, t in zip(demand, self.robot_time)
        )
        return max(layer_boxes, math.ceil(absorb / layer_boxes) * layer_boxes)

    def extend_pallet(self, lane, pallet, quantity):
        """Plan more cartons from a pallet that is still on its way or on the table."""
        cases = pallet.cases
        start = pallet.taken - pallet.lifting
        layers_before = math.ceil((start + len(cases)) / pallet.layer_boxes)
        while cases and cases[-1] is None:
            cases.pop()
        # Removed padding is already included in unplanned_boxes. Counting it twice
        # allocates more cartons than a reused partial pallet physically carries.
        available = pallet.unplanned_boxes
        added = max(0, min(quantity, available))
        cases.extend([True] * added)
        pad = max(0, min(-(start + len(cases)) % pallet.layer_boxes, pallet.unplanned_boxes))
        cases.extend([None] * pad)
        lane.layer_cycles += math.ceil((start + len(cases)) / pallet.layer_boxes) - layers_before
        return added

    def plan_sku(self, side, station, sku, demand, reserved, *, one_pallet=False, limit=None):
        lane = self.lanes[side]
        st = lane.stations[station]
        needed = sum(row[sku] for row in demand) - reserved
        planned = 0
        if needed < 0:
            raise RuntimeError("SKU 预留数量超过剩余需求")
        pallet_boxes, layer_boxes = self.sku_profile(sku)
        if limit is not None and needed > limit + layer_boxes:
            needed = limit
        if limit is not None and needed:
            # Keep picking from the same physical pallet while it is still here.
            pallets = [*st.table, *st.pending]
            last = pallets[-1] if pallets else None
            if last is not None and last.sku == sku and not last.returning:
                added = self.extend_pallet(lane, last, needed)
                planned += added
                needed -= added
                if added and one_pallet:
                    return planned
        while needed:
            dest_node = self.station_in_node(side, station)
            ready_dispatch = [
                entry
                for entry in self.dispatch_slots.values()
                if entry.sku == sku and entry.arrived and not entry.reserved
            ]
            if ready_dispatch:
                entry = min(
                    ready_dispatch,
                    key=lambda e: (
                        not e.reused,
                        self.router.distance_m(f"dispatch:{e.slot_index}", dest_node),
                        e.slot_index,
                    ),
                )
                avail_boxes = entry.initial_boxes
                quantity = min(needed, avail_boxes)
                layers = math.ceil(quantity / layer_boxes)
                pulled = min(layers * layer_boxes, avail_boxes)
                cases = deque([True] * quantity + [None] * (pulled - quantity))
                entry.reserved = True
                pallet_id = entry.pallet_id
                st.pending.append(
                    Pallet(
                        pallet_id,
                        sku,
                        avail_boxes,
                        cases,
                        layer_boxes,
                        dispatch_slot=entry.slot_index,
                        reused_from_dispatch=entry.reused,
                    )
                )
            else:
                quantity = min(needed, pallet_boxes)
                layers = math.ceil(quantity / layer_boxes)
                pulled = min(layers * layer_boxes, pallet_boxes)
                # True = useful carton; target is chosen when it can enter the main belt.
                cases = deque([True] * quantity + [None] * (pulled - quantity))
                pallet_id = f"P{next(self.raw_ids):05}"
                st.pending.append(Pallet(pallet_id, sku, pallet_boxes, cases, layer_boxes))
            planned += quantity
            lane.layer_cycles += layers
            needed -= quantity
            if one_pallet:
                break
        return planned

    def fill_source_buffer(self, side):
        lane = self.lanes[side]
        for station, st in enumerate(lane.stations):
            # Reserve every available physical slot; arrivals may finish out of
            # order but table[0] remains the only pallet eligible for dismantling.
            while st.pending and len(st.table) < st.limit:
                pallet = st.pending.popleft()
                st.table.append(pallet)
                st.peak_reserved = max(st.peak_reserved, len(st.table))
                dropoff = self.station_in_node(side, station)
                prio = 2 if station or len(st.table) <= 2 else 4
                if pallet.dispatch_slot is not None:
                    slot_idx = pallet.dispatch_slot
                    self.serve_agv(
                        "dispatch_transfer",
                        f"dispatch:{slot_idx}",
                        dropoff,
                        self.source_arrived,
                        side,
                        station,
                        pallet,
                        priority=prio,
                        on_picked=partial(self.supply_started, side, station, pallet, slot_idx),
                        carrying={
                            "id": pallet.pallet_id,
                            "kind": "raw",
                            "boxes": pallet.initial_boxes,
                            "sku": pallet.sku,
                        },
                    )
                else:
                    self.serve_agv(
                        "supply",
                        "asrs_out",
                        dropoff,
                        self.source_arrived,
                        side,
                        station,
                        pallet,
                        priority=prio,
                        on_picked=partial(self.supply_started, side, station, pallet, None),
                        carrying={
                            "id": pallet.pallet_id,
                            "kind": "raw",
                            "boxes": pallet.initial_boxes,
                            "sku": pallet.sku,
                        },
                    )

    def supply_started(self, side, station, pallet, dispatch_slot, unit, seconds, path):
        if dispatch_slot is not None:
            self.dispatch_slots.pop(dispatch_slot, None)
            self.dispatch_buffer_hits += 1
            pallet.dispatch_slot = None
        else:
            self.asrs_supply_pallets += 1

    def source_arrived(self, side, station, pallet):
        if not pallet.reused_from_dispatch:
            self.source_boxes += pallet.initial_boxes
        pallet.at_table = True
        self.record_feed(side)
        self.pump_lane(side)
        self.fill_source_buffer(side)
        self.schedule_dispatch()

    def choose_station(self, side, ready):
        """Pick the position for the next layer: the SKU whose robots can take it soonest.

        When both can be released now, alternate so the outfeed carries both SKUs.
        """
        lane = self.lanes[side]
        if len(ready) == 1:
            station = ready[0]
        else:

            def key(station):
                choice = self.delivery_choice(side, lane.stations[station].sku)
                release = choice[1] - self.clock.now if choice else math.inf
                return round(max(0.0, release), 6), (station - lane.next_station) % len(lane.stations)

            station = min(ready, key=key)
        lane.next_station = (station + 1) % len(lane.stations)
        return station

    def pump_lane(self, side):
        lane = self.lanes[side]
        if lane.emitting:
            return
        for station, st in enumerate(lane.stations):
            if st.active is None and st.table and st.table[0].at_table and st.table[0].sku == st.sku:
                st.active = st.table[0]
        if not lane.layer:
            ready = [
                station
                for station, st in enumerate(lane.stations)
                if st.active is not None and st.active.cases
            ]
            if ready:
                self.start_layer(side, self.choose_station(side, ready))
                return
            stations = lane.stations
            state = (
                "waiting_return"
                if any(st.active is not None for st in stations)
                else "waiting_supply"
                if any(
                    st.sku is not None and any(p.sku == st.sku for p in [*st.pending, *st.table])
                    for st in stations
                )
                else "waiting_sku_drain"
                if lane.draining or any(st.planned_unassigned for st in stations)
                else "waiting_task"
                if self.slots
                else "batch_tail"
            )
            self.lane_state(side, state)
            return
        carton, assignment = lane.layer[0]
        if assignment is not None:
            if lane.staging_reserved >= self.staging_capacity[side]:
                self.lane_state(side, lane.transport_wait if lane.staging_ready else "staging_full")
                return
            lane.in_transit += 1
            lane.staging_reserved += 1
            lane.peak_in_transit = max(lane.peak_in_transit, lane.in_transit)
            lane.peak_staging = max(lane.peak_staging, lane.staging_reserved)
        lane.emitting = True
        self.lane_state(side, "working")
        duration = self.depal_time[side] * (1 - self.config["layer_take_fraction"])
        lane.busy_in_shift += self.clock.within_shift(duration)
        lane.busy_total += duration
        self.clock.after(duration, self.emit_box, side)

    def start_layer(self, side, station):
        lane = self.lanes[side]
        pallet = lane.stations[station].active
        lane.layer_pallet = pallet
        lane.layer_station = station
        boxes = min(pallet.layer_boxes, len(pallet.cases))
        pallet.layer_number += 1
        identifier = f"{pallet.pallet_id}-L{pallet.layer_number:02}"
        duration = boxes * self.depal_time[side] * self.config["layer_take_fraction"]
        lane.busy_in_shift += self.clock.within_shift(duration)
        lane.busy_total += duration
        lane.emitting = True
        self.lane_state(side, "working")
        if duration:
            half_duration = duration / 2
            self.clock.after(half_duration, self.lift_layer, side, boxes, identifier, half_duration)
        else:
            self.lift_layer(side, boxes, identifier, 0)

    def lift_layer(self, side, boxes, identifier, duration):
        lane = self.lanes[side]
        pallet = lane.layer_pallet
        self.lifts[side].append(
            [self.clock.now - duration, self.clock.now + duration, boxes, lane.layer_station]
        )
        pallet.taken += boxes
        self.record_feed(side)
        pallet.lifting = boxes
        if duration:
            self.clock.after(duration, self.layer_taken, side, boxes, identifier)
        else:
            self.layer_taken(side, boxes, identifier)

    def layer_taken(self, side, boxes, identifier):
        lane = self.lanes[side]
        pallet = lane.layer_pallet
        lane.emitting = False
        pallet.lifting = 0
        for ordinal in range(pallet.taken - boxes + 1, pallet.taken + 1):
            self.carton_seq += 1
            carton_id = (
                f"{pallet.pallet_id}-R{self.carton_seq:06}"
                if pallet.reused_from_dispatch
                else f"{pallet.pallet_id}-C{ordinal:03}"
            )
            carton = Carton(carton_id, pallet.sku, pallet.pallet_id, pallet.layer_number)
            assignment = pallet.cases.popleft()
            lane.layer.append((carton, assignment))
        self.pump_lane(side)

    def emit_box(self, side):
        lane = self.lanes[side]
        pallet = lane.layer_pallet
        station = lane.layer_station
        st = lane.stations[station]
        carton, assignment = lane.layer[0]
        if assignment is None:
            pallet.returned_cartons.append(carton)
            self.record_feed(side)
            lane.returned_excess_boxes += 1
        else:
            staging = self.box_staging[side]
            delay = staging.available_at() - self.clock.now
            if delay > 1e-9:
                self.lane_state(side, "staging_headway")
                self.clock.after(delay, self.emit_box, side)
                return
            self.records[carton.carton_id] = dict(entry=self.clock.now, side=side, slot=station)
            self.start_staging(side, carton)
        lane.layer.popleft()
        lane.depalletized_boxes += 1
        lane.emitting = False
        if (
            not lane.layer
            and not pallet.cases
            and self.algorithm == "palletizing"
            and pallet.unplanned_boxes
            and st.next_sku is None
            and st.sku == pallet.sku
        ):
            # Last planned layer is done: decide now whether this pallet keeps feeding
            # the robots before it is sent back.
            self.prefetch_continuous(side, station, self.remaining_by_robot())
            self.fill_source_buffer(side)
        if not lane.layer and not pallet.cases:
            pallet.returning = True
            remaining = pallet.remaining_boxes
            if remaining == 0:
                self.collect_empty(side, station, pallet)
            else:
                reuse_slot = None
                if (
                    self.config.get("return_to_dispatch_if_needed")
                    and self._all_remaining_unplanned_demand(pallet.sku) > 0
                ):
                    reuse_slot = next(
                        (
                            idx
                            for idx in range(len(self.layout["dispatch_buffer"]["slots"]))
                            if idx not in self.dispatch_slots
                        ),
                        None,
                    )
                    if reuse_slot is None:
                        self.dispatch_overflow += 1
                if reuse_slot is not None:
                    entry = DispatchEntry(
                        reuse_slot,
                        pallet.pallet_id,
                        pallet.sku,
                        remaining,
                        pallet.layer_boxes,
                        arrived=False,
                        reserved=False,
                        reused=True,
                    )
                    self.dispatch_slots[reuse_slot] = entry
                    self.peak_dispatch_buffer = max(self.peak_dispatch_buffer, len(self.dispatch_slots))
                    self.return_to_dispatch_pallets += 1
                    self.serve_agv(
                        "return_to_dispatch",
                        self.station_out_node(side, station),
                        f"dispatch:{reuse_slot}",
                        self.dispatch_pallet_arrived,
                        entry,
                        priority=0,
                        on_picked=partial(self.source_return_started, side, station, pallet),
                        carrying={"id": pallet.pallet_id, "kind": "raw", "boxes": remaining, "sku": pallet.sku},
                    )
                else:
                    self.return_to_asrs_pallets += 1
                    self.serve_agv(
                        "source_return",
                        self.station_out_node(side, station),
                        "asrs_return",
                        self.source_returned,
                        side,
                        pallet,
                        remaining,
                        priority=0,
                        on_picked=partial(self.source_return_started, side, station, pallet),
                        carrying={"id": pallet.pallet_id, "kind": "raw", "boxes": remaining, "sku": pallet.sku},
                    )
        # The other pick position may keep the depalletizer busy meanwhile.
        self.clock.after(0, self.pump_lane, side)

    def collect_empty(self, side, station, pallet):
        layout = self.layout
        x = layout["empty_x"][side]
        start = (
            [layout["pick_b_x"][side], layout["pick_b_y"][side]]
            if station
            else [layout["layer_x"][side], layout["agv_y"]]
        )
        path = [start, [x, start[1]], [x, layout["empty_stack_y"]]]
        distance = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
        seconds = distance * layout["unit_m"] / self.config["conveyor_speed_mps"]
        move = (pallet.pallet_id, path, self.clock.now, self.clock.now + seconds)
        self.empty_moves[side].append(move)
        self.clock.after(seconds, self.empty_collected, side, move)
        self.release_source(side, station, pallet)

    def empty_collected(self, side, move):
        self.empty_moves[side].remove(move)
        self.empty_stacks[side].append(move[0])
        self.record_feed(side)

    def release_source(self, side, station, pallet):
        st = self.lanes[side].stations[station]
        st.table.popleft()
        st.active = None
        pallet.at_table = False
        self.record_feed(side)
        self.fill_source_buffer(side)
        self.clock.after(0, self.pump_lane, side)
        self.schedule_dispatch()

    def source_return_started(self, side, station, pallet, unit, seconds, path):
        self.release_source(side, station, pallet)

    def source_returned(self, side, pallet, boxes):
        self.returned_source_boxes += boxes
        self.schedule_dispatch()

    def dispatch_reused_returned(self, boxes):
        self.pending_dispatch_returns -= 1
        self.returned_source_boxes += boxes
        self.schedule_dispatch()

    def start_staging(self, side, carton):
        path = staging_path(side, self.layout)
        belt = self.box_staging[side]
        seconds = belt.travel_time(path)
        belt.reserve(self.clock.now)
        belt.begin_travel(seconds)
        self.clock.after(seconds, self.staging_arrival, side, carton, path[-1])

    def staging_arrival(self, side, carton, point):
        self.lanes[side].staging_ready.append(carton)
        self.pump_transport()

    def delivery_route(self, source, robot):
        # The released carton runs on its own main line to the diverter of the robot,
        # then turns into that robot's branch buffer for this line.
        path = main_path(source, robot, self.layout)
        belt = self.belts[source]
        return (
            BeltLeg(
                belt,
                f"belt{source}",
                path,
                f"{source + 3:02} 主线输送至 R{robot + 1} 分流口",
                belt.travel_time(path),
            ),
        )

    def schedule_transport(self, at):
        if self.transport_wake is None or at < self.transport_wake:
            self.transport_wake = at
            self.clock.after(at - self.clock.now, self.wake_transport, at)

    def project_robot_pickups(self, index, extra=None):
        """Projected pick times for both branch buffers of a robot.

        The robot takes the head carton that is ready first; if both heads are ready it
        takes the one that entered its branch first. `extra=(side, arrival)` adds one
        hypothetical arrival. Returns one list of pick times per branch, or None when a
        branch would hold more cartons than its CAD length allows.
        """
        robot = self.robots[index]
        now = self.clock.now
        rows = []
        for side, branch in enumerate(robot.branches):
            travel = branch.buffer_length / branch.speed
            entries = [
                (entry.arrived, now + (branch.buffer_length - distance) / branch.speed)
                for entry, distance in zip(branch.queue, branch.positions_at(now))
            ]
            arrivals = sorted(branch.arrivals.values())
            if extra is not None and extra[0] == side:
                insort(arrivals, extra[1])
            entries.extend((at, at + travel) for at in arrivals)
            rows.append(entries)
        duration = self.robot_time[index]
        available = max(now, robot.working_until)
        heads = [0] * len(rows)
        last = [-math.inf] * len(rows)
        picks = [[] for _ in rows]
        while True:
            best = None
            for side, entries in enumerate(rows):
                if heads[side] < len(entries):
                    arrived, reach = entries[heads[side]]
                    branch = robot.branches[side]
                    ready = max(reach, last[side] + branch.pitch / branch.speed)
                    key = (max(ready, available), arrived, side)
                    if best is None or key < best:
                        best = key
            if best is None:
                break
            pick, _, side = best
            picks[side].append(pick)
            last[side] = pick
            heads[side] += 1
            available = pick + duration
        for side, entries in enumerate(rows):
            occupied = deque()
            for (arrived, _), pick in zip(entries, picks[side]):
                while occupied and occupied[0] < arrived - 1e-9:
                    occupied.popleft()
                if len(occupied) >= robot.branches[side].capacity:
                    return None
                occupied.append(pick)
        return picks

    def receiver_spacing_at(self, index, side, at, arrivals):
        branch = self.robots[index].branches[side]
        gap = branch.pitch / branch.speed
        # Each main line has its own branch inlet at the robot.
        at = max(at, branch.last_arrival + gap)
        for booked in arrivals:
            if at + gap <= booked + 1e-9:
                break
            at = max(at, booked + gap)
        return at

    def robot_delivery_at(self, index, side, earliest):
        robot = self.robots[index]
        branch = robot.branches[side]
        arrivals = sorted(branch.arrivals.values())
        earliest = self.receiver_spacing_at(index, side, earliest, arrivals)
        # No branch can overflow while no branch has more cartons booked than it holds.
        if all(b.booked() + (s == side) <= b.capacity for s, b in enumerate(robot.branches)):
            return earliest
        if self.project_robot_pickups(index, (side, earliest)) is not None:
            return earliest
        pickups = self.project_robot_pickups(index)
        if pickups is None:
            return None
        for time in sorted(set(t for row in pickups for t in row) | set(arrivals)):
            if not math.isfinite(time) or time < earliest - 1e-9:
                continue
            at = self.receiver_spacing_at(index, side, time + 1e-7, arrivals)
            if self.project_robot_pickups(index, (side, at)) is not None:
                return at
        return None

    def receiver_slack(self, index, eta):
        """Time until the receiver runs out around ETA, excluding later gaps."""
        robot = self.robots[index]
        pickups = self.project_robot_pickups(index)
        if pickups is None:
            return math.inf
        end = max(self.clock.now, robot.working_until)
        duration = self.robot_time[index]
        for pick in sorted(t for row in pickups for t in row):
            if pick <= eta + 1e-9 or (end >= eta - 1e-9 and pick <= end + 1e-9):
                end = max(end, pick + duration)
            else:
                break
        return end - eta

    def delivery_choice(self, side, sku):
        """Choose a robot at the actual belt release, skipping blocked destinations."""
        now = self.clock.now
        lane = self.lanes[side]
        targets = {}
        pallet_cap = self.config["finished_pallet_boxes"]
        enforce_pallet_gate = self.config["enable_finished_agv_pickup"]
        for assignment in self.slots.values():
            if assignment.unassigned[sku] <= 0 or assignment.rack_locked:
                continue
            if enforce_pallet_gate and assignment.dispatched_for_pallet >= pallet_cap:
                continue
            targets.setdefault(assignment.robot_index, []).append(assignment)
        best = None
        exits = sorted(t for t in lane.main_exits if t > now + 1e-9)
        for index, assignments in targets.items():
            legs = self.delivery_routes[side, index]
            offset = 0.0
            release_at = now
            for leg in legs:
                release_at = leg.conveyor.available_at(release_at + offset) - offset
                offset += leg.seconds
            reason = "feed_headway"
            if len(exits) >= self.main_capacity[side]:
                limited_at = exits[-self.main_capacity[side]] + 1e-7
                if limited_at > release_at + 1e-9:
                    reason = "main_full"
                release_at = max(release_at, limited_at)
            arrival = self.robot_delivery_at(index, side, release_at + offset)
            if arrival is None:
                continue
            if arrival - offset > release_at + 1e-9:
                spaced = self.receiver_spacing_at(
                    index,
                    side,
                    release_at + offset,
                    sorted(self.robots[index].branches[side].arrivals.values()),
                )
                reason = "receiver_headway" if arrival <= spaced + 1e-9 else "receiver_capacity"
            release_at = max(release_at, arrival - offset)
            # Round robin among robots that can accept now. If none can, wake at
            # the earliest feasible release.
            delay = max(0, release_at - now)
            urgency = 0.0
            if self.algorithm != "default" and delay <= 1e-9:
                branch = self.robots[index].branches[side]
                urgency = self.receiver_slack(index, now + offset + branch.buffer_length / branch.speed)
            priority = (
                delay > 1e-9,
                round(delay, 8) if delay > 1e-9 else 0,
                round(urgency, 6),
                (index - lane.next_robot) % len(self.robots),
            )
            assignment = min(
                assignments,
                key=lambda a: (a.unassigned.total(), a.order.boxes - a.packed, a.rack, a.order.order_id),
            )
            if best is None or priority < best[0]:
                best = priority, release_at, legs, assignment, reason
        return best

    def transport_wait_reason(self, side, sku, choice):
        reason = choice[4] if choice else "waiting_receiver"
        if reason not in ("waiting_receiver", "receiver_capacity", "receiver_headway"):
            return reason
        if choice is not None and choice[1] <= self.clock.now + 1e-9:
            return reason
        # If a later different SKU has a legal release now, distinguish FIFO
        # head blocking from a general shortage of receiver capacity. Do not
        # move that carton ahead of the physical head of the staging section.
        seen = {sku}
        for carton in self.lanes[side].staging_ready:
            if carton.sku in seen:
                continue
            seen.add(carton.sku)
            alternative = self.delivery_choice(side, carton.sku)
            if alternative is not None and alternative[1] <= self.clock.now + 1e-9:
                return "receiver_fifo"
        return reason

    def pump_transport(self):
        now = self.clock.now
        for side, lane in enumerate(self.lanes):
            while lane.staging_ready:
                carton = lane.staging_ready[0]
                # Cartons enter the main line in release order at the end of the outfeed section.
                lane.main_exits = [t for t in lane.main_exits if t > now + 1e-9]
                choice = self.delivery_choice(side, carton.sku)
                lane.transport_wait = self.transport_wait_reason(side, carton.sku, choice)
                if (
                    lane.state
                    in (
                        "staging_full",
                        "main_full",
                        "waiting_receiver",
                        "receiver_headway",
                        "receiver_capacity",
                        "receiver_fifo",
                        "feed_headway",
                    )
                    and lane.staging_reserved >= self.staging_capacity[side]
                ):
                    self.lane_state(side, lane.transport_wait)
                if choice is None:
                    break
                _, release_at, legs, assignment, _ = choice
                if release_at - now > 1e-9:
                    self.schedule_transport(release_at)
                    break
                st = next((st for st in lane.stations if st.sku == carton.sku), None)
                current = st is not None
                if (st.planned_unassigned if current else lane.draining[carton.sku]) <= 0:
                    raise RuntimeError("SKU 分箱缺少对应拆垛任务或预留")
                index = assignment.robot_index
                start = now
                for leg in legs:
                    leg.conveyor.reserve(start)
                    start += leg.seconds
                lane.main_exits.append(start)
                lane.peak_main = max(lane.peak_main, len(lane.main_exits))
                self.robots[index].branches[side].arrivals[carton.carton_id] = start
                assignment.unassigned[carton.sku] -= 1
                assignment.dispatched_for_pallet += 1
                if current:
                    st.planned_unassigned -= 1
                    st.run_robots.add(index)
                else:
                    lane.draining[carton.sku] -= 1
                    lane.draining_robots[carton.sku].add(index)
                    if not lane.draining[carton.sku]:
                        del lane.draining[carton.sku]
                        lane.run_robot_counts.append(len(lane.draining_robots.pop(carton.sku)))
                        self.schedule_dispatch()
                lane.next_robot = (index + 1) % len(self.robots)
                lane.staging_ready.popleft()
                lane.staging_reserved -= 1
                lane.staging_last_release = now
                self.records[carton.carton_id]["depart"] = now
                self.start_transport_leg(legs, carton, side, assignment)
                self.clock.after(0, self.pump_lane, side)
                if current and not st.planned_unassigned:
                    self.schedule_dispatch()

    def wake_transport(self, scheduled):
        if self.transport_wake == scheduled:
            self.transport_wake = None
            self.pump_transport()

    def start_transport_leg(self, legs, carton, source, assignment):
        leg = legs[0]
        leg.conveyor.begin_travel(leg.seconds)
        self.clock.after(leg.seconds, self.finish_transport_leg, legs, carton, source, assignment)

    def finish_transport_leg(self, legs, carton, source, assignment):
        if len(legs) > 1:
            self.start_transport_leg(legs[1:], carton, source, assignment)
        else:
            self.robot_arrival(carton, source, assignment)

    def robot_arrival(self, carton, source, assignment):
        index = assignment.robot_index
        branch = self.robots[index].branches[source]
        branch.arrivals.pop(carton.carton_id)
        if self.clock.now < branch.last_arrival + branch.pitch / branch.speed - 1e-7:
            raise RuntimeError(f"R{index + 1} 的 {source + 3:02} 分支入口箱距不足")
        branch.last_arrival = self.clock.now
        if not branch.has_buffer_space():
            raise RuntimeError(f"R{index + 1} 的 {source + 3:02} 分支缓存超过容量")
        branch.reserve_buffer()
        # 14 套视觉识别系统：采集流水码与一维码、绑定订单并指挥分拣入分支
        self.vision_scans[index][source] += 1
        self.vision_last_scan[index][source] = self.clock.now
        branch.receive(self.clock.now, BufferedCarton(source, carton, assignment, self.clock.now))
        self.pump_robot(index)
        self.pump_transport()

    def pump_robot(self, index):
        robot = self.robots[index]
        if robot.working is not None:
            return
        now = self.clock.now
        ready = []
        wake = math.inf
        for side, branch in enumerate(robot.branches):
            if not branch.queue:
                continue
            branch.advance_buffer(now)
            remaining = branch.buffer_length - branch.queue[0].distance
            if remaining > 1e-9:
                wake = min(wake, now + remaining / branch.speed)
            else:
                ready.append((branch.queue[0].arrived, side))
        if not ready:
            if math.isfinite(wake) and (
                robot.buffer_wake is None or wake < robot.buffer_wake or robot.buffer_wake < now - 1e-9
            ):
                robot.buffer_wake = wake
                self.clock.after(wake - now, self.buffer_ready, index, wake)
            return
        # Both heads waiting: take the carton that entered its branch first.
        _, side = min(ready)
        branch = robot.branches[side]
        entry = branch.queue.popleft()
        robot.working = entry.assignment
        branch.buffer_reserved -= 1
        self.lanes[entry.source].in_transit -= 1
        duration = self.robot_time[index]
        robot.working_until = now + duration
        robot.busy_in_shift += self.clock.within_shift(duration)
        robot.busy_total += duration
        self.clock.after(duration, self.pack_box, entry.carton, entry.assignment)
        self.pump_transport()
        self.pump_lane(entry.source)

    def buffer_ready(self, index, scheduled):
        robot = self.robots[index]
        if robot.buffer_wake == scheduled:
            robot.buffer_wake = None
            self.pump_robot(index)

    def pack_box(self, carton, assignment):
        robot = self.robots[assignment.robot_index]
        robot.working = None
        robot.packed_boxes += 1
        key = (assignment.order.order_id, carton.sku)
        self.records[carton.carton_id].update(
            key=key, robot=assignment.robot_index, rack=assignment.rack, packed=self.clock.now
        )
        self.packed_cartons[key] += 1
        if self.packed_cartons[key] > self.expected_cartons.get(key, 0):
            raise RuntimeError(f"订单 {key[0]} / {key[1]} 配零数量超出需求")
        assignment.packed += 1
        assignment.pallet_boxes += 1
        assignment.last_packed_at = self.clock.now
        if assignment.pallet_id is None:
            assignment.pallet_id = f"F{next(self.finished_ids):05}"
        assignment.loaded.append(carton)
        last = assignment.packed == assignment.order.boxes
        if last or assignment.pallet_boxes == self.config["finished_pallet_boxes"]:
            self.handover_finished_pallet(assignment, last)
        self.pump_robot(assignment.robot_index)
        self.pump_transport()

    def handover_finished_pallet(self, assignment, last):
        r = assignment.robot_index
        rack = assignment.rack
        boxes = assignment.pallet_boxes
        finished_id = assignment.pallet_id
        loaded = list(assignment.loaded)
        order_id = assignment.order.order_id
        self.racks[finished_id] = dict(
            pal=f"R{r + 1}", rack=rack, boxes=boxes, end=self.clock.now, order=order_id
        )
        assignment.loaded.clear()
        assignment.pallet_id = None
        assignment.pallet_boxes = 0
        if not self.config["enable_finished_agv_pickup"]:
            # 兼容对照模式：码完即刻交接释放，不占用 AGV
            assignment.dispatched_for_pallet = 0
            for carton in loaded:
                self.records[carton.carton_id]["delivered"] = self.clock.now
            self.finished_time = self.clock.now
            self.finished_boxes += boxes
            self.finished_pallets += 1
            if self.clock.now <= self.clock.cutoff:
                self.finished_in_shift += boxes
                self.finished_pallets_in_shift += 1
            if last:
                self.order_finished[order_id] = self.clock.now
                self.orders_packed_done += 1
                if any(assignment.unassigned.values()):
                    raise RuntimeError("订单完成时仍有未分配需求")
                del self.slots[r, rack]
                self.schedule_dispatch()
            return

        # 全流程 AGV 成品接料模式：锁定组装位，按规则直回立库或经配零盘中转缓存区送往顶部装车线
        self.pending_finished_deliveries += 1
        if last:
            if any(assignment.unassigned.values()):
                raise RuntimeError("订单完成时仍有未分配需求")
            self.orders_packed_done += 1
            del self.slots[r, rack]
        else:
            assignment.rack_locked = True
        self.lock_slot(r, rack, "awaiting_agv_pickup")
        continuing = None if last else assignment
        if self.config.get("finished_to_wip_then_loading"):
            self.pending_wip_finished.append(
                (r, rack, continuing, order_id, finished_id, boxes, loaded, last)
            )
            self._drain_pending_wip_finished()
            return
        self.serve_agv(
            "finished_pickup",
            self.rack_node(r, rack),
            "asrs_finished",
            self.finished_delivered,
            order_id,
            finished_id,
            boxes,
            loaded,
            last,
            priority=1,
            on_picked=partial(
                self.finished_pickup_started,
                r,
                rack,
                continuing,
                last,
                finished_id,
                boxes,
                loaded,
            ),
            carrying={"id": finished_id, "kind": "finished", "boxes": boxes, "order_id": order_id},
        )

    def _drain_pending_wip_finished(self):
        wip_total = len(self.layout["wip_buffer"]["slots"])
        while self.pending_wip_finished:
            free_wip = next(
                (
                    idx
                    for idx in range(wip_total)
                    if idx not in self.wip_slots and idx not in self.wip_finished_slots
                ),
                None,
            )
            if free_wip is None:
                return
            payload = self.pending_wip_finished.popleft()
            r, rack, continuing, order_id, finished_id, boxes, loaded, last = payload
            self.wip_finished_slots[free_wip] = payload
            self.peak_wip_buffer = max(self.peak_wip_buffer, len(self.wip_slots) + len(self.wip_finished_slots))
            self.finished_to_wip_moves += 1
            self.serve_agv(
                "finished_to_wip",
                self.rack_node(r, rack),
                f"wip:{free_wip}",
                self.finished_wip_arrived,
                free_wip,
                payload,
                priority=1,
                on_picked=partial(
                    self.finished_pickup_started,
                    r,
                    rack,
                    continuing,
                    last,
                    finished_id,
                    boxes,
                    loaded,
                ),
                carrying={"id": finished_id, "kind": "finished", "boxes": boxes, "order_id": order_id},
            )

    def finished_wip_arrived(self, wip_idx, payload):
        _, _, _, order_id, finished_id, boxes, loaded, last = payload
        if self.shipping and self.shipping.delayed:
            self.shipping.on_wip_staged(order_id, wip_idx, payload)
            return
        dock_count = len(self.loading_dock_pallets)
        dock_idx = self.shipping.active[order_id]["lane"] if self.shipping else self.next_loading_dock % dock_count
        self.next_loading_dock += 1
        self._dispatch_wip_to_loading(wip_idx, payload, dock_idx)

    def _dispatch_wip_to_loading(self, wip_idx, payload, dock_idx):
        _, _, _, order_id, finished_id, boxes, loaded, last = payload
        self.wip_to_loading_moves += 1
        self.serve_agv(
            "wip_to_loading",
            f"wip:{wip_idx}",
            f"loading:{dock_idx}",
            self.finished_loading_delivered,
            dock_idx,
            order_id,
            finished_id,
            boxes,
            loaded,
            last,
            priority=1,
            on_picked=partial(self.finished_wip_picked, wip_idx),
            carrying={"id": finished_id, "kind": "finished", "boxes": boxes, "order_id": order_id},
        )

    def finished_wip_picked(self, wip_idx, unit, seconds, path):
        self.wip_finished_slots.pop(wip_idx, None)
        self._drain_pending_wip_finished()

    def finished_loading_delivered(self, dock_idx, order_id, finished_id, boxes, loaded, last):
        if self.shipping:
            self.shipping.receive(order_id, "pick", boxes)
        self.loading_dock_pallets[dock_idx] += 1
        self.loading_dock_boxes[dock_idx] += boxes
        self.finished_delivered(order_id, finished_id, boxes, loaded, last)

    def finished_pickup_started(
        self, robot_index, rack, continuing_assignment, last, finished_id, boxes, loaded, unit, seconds, path
    ):
        self.racks[finished_id]["end"] = self.clock.now
        self._begin_empty_pallet_replenish(robot_index, rack, continuing_assignment, last)

    def _begin_empty_pallet_replenish(self, robot_index, rack, continuing_assignment, is_release):
        self.locked_slots[robot_index, rack] = "awaiting_empty_pallet"
        side = 0 if robot_index < (len(self.robots) + 1) // 2 else 1
        if not self.empty_stacks[side]:
            side = 1 - side
        recycled = self.empty_stacks[side].popleft() if self.empty_stacks[side] else None
        if recycled:
            self.empty_reused[side] += 1
            self.record_feed(side)
            # (空托编号, 取板时刻, 预计到位时刻, 目标码垛位坐标)。定时换托模式下画面按这个时间把空板
            # 从收板装置飞到目标码垛位；AGV 补托模式到位时刻未知(None)，画面上高亮等待 AGV 取走。
            swap_seconds = self.config["empty_pallet_swap_seconds"]
            arrive = (
                self.clock.now + swap_seconds if self.config["empty_pallet_mode"] != "agv_supply" else None
            )
            target = [self.layout["rack_x"][robot_index][min(rack, 1)], self.layout["rack_y"]]
            self.empty_issuing[side].append((recycled, self.clock.now, arrive, target, f"R{robot_index + 1}"))
        if self.config["empty_pallet_mode"] == "agv_supply":
            if recycled:
                pickup = f"empty{side}"
            elif self.shelf_empty_pallets > 0:
                self.shelf_empty_pallets -= 1
                self.shelf.append([self.clock.now, self.shelf_empty_pallets])
                pickup = "shelf_out"
            else:
                pickup = "asrs_out"
            self.serve_agv(
                "empty_supply",
                pickup,
                self.rack_node(robot_index, rack),
                self.slot_ready_after_replenish,
                robot_index,
                rack,
                continuing_assignment,
                priority=2,
                on_picked=partial(self.finish_empty_issue, side, recycled) if recycled else None,
                carrying={"id": recycled or f"EMPTY-R{robot_index + 1}", "kind": "empty", "boxes": 0},
            )
            return
        swap = self.config["empty_pallet_swap_seconds"]
        if recycled:
            self.clock.after(swap, self.finish_empty_issue, side, recycled)
        if swap <= 1e-9:
            self.slot_ready_after_replenish(robot_index, rack, continuing_assignment)
        else:
            self.clock.after(swap, self.slot_ready_after_replenish, robot_index, rack, continuing_assignment)

    def finish_empty_issue(self, side, identifier, *agv_details):
        pending = self.empty_issuing[side]
        pending.remove(next(entry for entry in pending if entry[0] == identifier))

    def slot_ready_after_replenish(self, robot_index, rack, continuing_assignment):
        self.unlock_slot(robot_index, rack)
        if continuing_assignment is not None:
            continuing_assignment.rack_locked = False
            continuing_assignment.dispatched_for_pallet = 0
            continuing_assignment.last_packed_at = self.clock.now
        self.schedule_dispatch()
        self.pump_transport()
        self.pump_robot(robot_index)

    def finished_delivered(self, order_id, finished_id, boxes, loaded, last):
        self.pending_finished_deliveries -= 1
        for carton in loaded:
            self.records[carton.carton_id]["delivered"] = self.clock.now
        self.finished_time = max(self.finished_time, self.clock.now)
        self.finished_boxes += boxes
        self.finished_pallets += 1
        if self.clock.now <= self.clock.cutoff:
            self.finished_in_shift += boxes
            self.finished_pallets_in_shift += 1
        if last:
            self.order_finished[order_id] = self.clock.now
        self.schedule_dispatch()

    def start(self):
        if not self.started:
            self.started = True
            self.dispatch()

    def run(self):
        self.start()
        self.clock.run()
        if (
            self.shipping
            and self.shipping.delayed
            and (
                self.shipping.pending_batch
                or self.shipping.active
                or self.wip_finished_slots
                or self.pending_wip_finished
            )
        ):
            from cad2sim.plugins.strategies.policies import DeadlockError

            wip_cap = len(self.layout["wip_buffer"]["slots"])
            waiting_trucks = list(self.shipping.pending_batch)[:6]
            chain = [
                f"wip_occupied={len(self.wip_finished_slots) + len(self.wip_slots)}/{wip_cap}",
                f"pending_wip_finished={len(self.pending_wip_finished)}",
                f"locked_racks={len(self.locked_slots)}",
                f"pending_trucks={waiting_trucks}",
                f"lane_policy={self.shipping.policy}(kit_ratio={self.shipping.kit_ratio})",
            ]
            raise DeadlockError(
                "延迟占线死锁：所有车均等待齐套放行且物理中转位已满，无法继续释放托位（禁止静默放宽规则） · "
                + " -> ".join(chain),
                wait_chain=chain,
            )
        excess = [lane.returned_excess_boxes for lane in self.lanes]
        pulled = sum(lane.depalletized_boxes for lane in self.lanes)
        if self.finished_boxes != self.requested or pulled != self.finished_boxes + sum(excess):
            raise RuntimeError("配零箱数不守恒或订单队列未完成")
        if self.packed_cartons != self.expected_cartons:
            raise RuntimeError("逐订单 SKU 箱数不守恒")
        if self.finished_boxes + self.returned_source_boxes != self.source_boxes:
            raise RuntimeError("原料托箱数不守恒")
        if len(self.batch_results) != len(self.batches):
            raise RuntimeError("批次未全部完成")
        if (
            self.orders
            or self.slots
            or self.locked_slots
            or self.wip_slots
            or self.pending_finished_deliveries
            or any(
                st.sku is not None
                or st.next_sku is not None
                or st.planned_unassigned
                or st.next_planned
                or st.pending
                or st.table
                for _, _, st in self.all_stations()
            )
            or any(lane.draining or lane.in_transit or lane.staging_reserved for lane in self.lanes)
        ):
            raise RuntimeError("订单、SKU 预留或在途物料未清空")
        horizon = self.clock.cutoff
        states = [self.lane_states(side) for side in range(2)]
        for lane, times in zip(self.lanes, states):
            if (
                abs(sum(times.values()) - self.clock.now) > 1e-5
                or abs(times.get("working", 0) - lane.busy_total) > 1e-5
            ):
                raise RuntimeError("拆垛状态时间与实际作业时间不守恒")
        total_deadhead = sum(u.deadhead_seconds for u in self.agv.units)
        total_agv_busy = self.agv.busy_total
        return {
            "demand_boxes": self.requested,
            "finished_boxes_in_window": self.finished_in_shift,
            "unfinished_boxes_in_window": self.requested - self.finished_in_shift,
            "finished_pallets_in_window": self.finished_pallets_in_shift,
            "finished_pallets_total": self.finished_pallets,
            "window_boxes_per_hour": round(self.finished_in_shift / self.config["shift_hours"], 2),
            "all_orders_finish_hours": round(self.finished_time / 3600, 4),
            "all_orders_finish_seconds": round(self.finished_time, 6),
            "elapsed_average_boxes_per_hour": round(self.requested / (self.finished_time / 3600), 2),
            "all_orders_done_in_window": self.finished_in_shift == self.requested,
            "all_batches_done_in_window": all(b["within_window"] for b in self.batch_results)
            if self.batches
            else None,
            "design_target_met": (
                self.finished_in_shift >= self.config["target_pick_boxes"]
                if self.requested >= self.config["target_pick_boxes"]
                else None
            ),
            "waves": self.admission_rounds,  # legacy API key, now refill rounds
            "dynamic_refills": self.dynamic_refills,
            "peak_active_orders": self.peak_active_orders,
            "depalletizer_pick_positions": self.pick_positions,
            "sku_runs": [sum(st.sku_runs for st in lane.stations) for lane in self.lanes],
            "sku_runs_by_position": [[st.sku_runs for st in lane.stations] for lane in self.lanes],
            "average_sku_target_robots": [
                round(mean(lane.run_robot_counts), 2) if lane.run_robot_counts else 0 for lane in self.lanes
            ],
            "average_busy_robots": round(sum(robot.busy_total for robot in self.robots) / self.clock.now, 3),
            "boxes_pulled": [lane.depalletized_boxes for lane in self.lanes],
            "layers_pulled": [lane.layer_cycles for lane in self.lanes],
            "excess_boxes_returned_on_pallets": excess,
            "unused_boxes_returned_on_pallets": self.returned_source_boxes,
            "peak_source_buffer_pallets": [lane.stations[0].peak_reserved for lane in self.lanes],
            "peak_dispatch_buffer_pallets": self.peak_dispatch_buffer,
            "dispatch_buffer_hits": self.dispatch_buffer_hits,
            "peak_wip_buffer_pallets": self.peak_wip_buffer,
            "wip_buffer_moves": self.wip_moves,
            "asrs_supply_pallets": self.asrs_supply_pallets,
            "return_to_dispatch_pallets": self.return_to_dispatch_pallets,
            "dispatch_overflow": self.dispatch_overflow,
            "return_to_asrs_pallets": self.return_to_asrs_pallets,
            "finished_to_wip_moves": self.finished_to_wip_moves,
            "wip_to_loading_moves": self.wip_to_loading_moves,
            "loading_dock_pallets": list(self.loading_dock_pallets),
            "loading_dock_boxes": list(self.loading_dock_boxes),
            "shelf_empty_pallets": self.shelf_empty_pallets,
            "empty_reused": self.empty_reused,
            "empty_stored": list(map(len, self.empty_stacks)),
            "vision_scans": [list(row) for row in self.vision_scans],
            "robot_rack_agv_wait_seconds": [round(robot.rack_agv_wait_seconds, 2) for robot in self.robots],
            "agv_fleet_summary": self.agv.summary(self.clock.now, horizon),
            "agv_deadhead_ratio": round(total_deadhead / total_agv_busy, 4) if total_agv_busy > 0 else 0.0,
            "peak_cartons_in_transit": [lane.peak_in_transit for lane in self.lanes],
            "peak_outfeed_staging_reserved": [lane.peak_staging for lane in self.lanes],
            "robot_branch_capacity": [
                [branch.capacity for branch in robot.branches] for robot in self.robots
            ],
            "peak_robot_buffer_boxes": [
                [branch.peak_buffer_boxes for branch in robot.branches] for robot in self.robots
            ],
            "peak_robot_buffer_reserved": [
                [branch.peak_buffer_reserved for branch in robot.branches] for robot in self.robots
            ],
            "conveyor_capacities": self.capacities,
            "batches": self.batch_results,
            "outfeed_blocked_seconds": [
                round(
                    sum(
                        times.get(key, 0)
                        for key in (
                            "staging_full",
                            "main_full",
                            "waiting_receiver",
                            "receiver_headway",
                            "receiver_capacity",
                            "receiver_fifo",
                            "staging_headway",
                            "feed_headway",
                        )
                    ),
                    6,
                )
                for times in states
            ],
            "depalletizer_state_seconds": states,
            "main_conveyor_capacity": self.main_capacity,
            "peak_main_conveyor_boxes": [lane.peak_main for lane in self.lanes],
            "utilization_total": {
                "agv_fleet": round(self.agv.busy_total / (self.clock.now * self.agv.capacity), 4),
                "depalletizers": [round(lane.busy_total / self.clock.now, 4) for lane in self.lanes],
                "side_conveyors": [round(belt.busy_total / self.clock.now, 4) for belt in self.belts],
                "robots": [round(robot.busy_total / self.clock.now, 4) for robot in self.robots],
            },
            "agv_trips": dict(self.agv_trips),
            "average_resource_queue_seconds": {
                "agv_fleet": round(self.agv.wait_seconds / self.agv.completed, 2)
                if self.agv.completed
                else 0,
                "left_conveyor": 0.0,
                "right_conveyor": 0.0,
            },
            "utilization_in_window": {
                "agv_fleet": round(self.agv.busy_in_shift / (horizon * self.agv.capacity), 4),
                "depalletizers": [round(lane.busy_in_shift / horizon, 4) for lane in self.lanes],
                "side_conveyors": [round(belt.busy_in_shift / horizon, 4) for belt in self.belts],
                "robots": [round(robot.busy_in_shift / horizon, 4) for robot in self.robots],
            },
        }
