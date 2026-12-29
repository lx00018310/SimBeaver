"""Core data primitives and discrete clock for dual-line logistics simulation."""

from __future__ import annotations
from bisect import bisect_right, insort
from collections import Counter, deque
from dataclasses import dataclass, field
import heapq
from itertools import count
import math
from cad2sim.kernel.dual_line.topology import path_length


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

