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
from cad2sim.kernel.dual_line.topology import (
    branch_length_m,
    conveyor_capacities,
    main_path,
    path_length,
    staging_path,
)
from cad2sim.kernel.dual_line.models import (
    Assignment,
    BeltLeg,
    BufferedCarton,
    Carton,
    CartonBuffer,
    Clock,
    Conveyor,
    DispatchEntry,
    Lane,
    Order,
    Pallet,
    Robot,
    Station,
    WipEntry,
)
from cad2sim.kernel.dual_line.fleet import AGVFleet, AGVUnit

ORDER_ALGORITHMS = ("default", "continuous", "palletizing")


from cad2sim.kernel.dual_line.admission import AdmissionMixin
from cad2sim.kernel.dual_line.supply_feed import SupplyFeedMixin
from cad2sim.kernel.dual_line.transport import TransportMixin
from cad2sim.kernel.dual_line.wip_handover import WipHandoverMixin


@dataclass
class SimContext:
    """Explicit shared simulation state container referenced across collaborators."""

    clock: Clock
    fleet: AGVFleet
    lanes: list
    robots: list
    config: dict
    layout: dict
    demand: Counter
    metrics: dict
    event_log: list


class LineSimulation(AdmissionMixin, SupplyFeedMixin, TransportMixin, WipHandoverMixin):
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
























    # 码垛连续作业优先: the two depalletizers now outpace the seven palletizers, so robot
    # time is the scarce resource. Orders are matched so that each running SKU feeds several
    # robots at once and every rack that opens gets work that is (or soon will be) on a line.


































































    def start(self):
        if not self.started:
            self.started = True
            self.dispatch()

    def run(self):
        self.start()
        self.clock.run()
        if self.batches and self.finished_time is not None and self.batch_index == len(self.batches):
            self.clock.now = self.finished_time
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
