"""Downstream palletizing, WIP offload/recall, finished handover, and truck loading collaborator."""

from __future__ import annotations

from collections import Counter, deque
from functools import partial
import math
from cad2sim.kernel.dual_line.models import Assignment, DispatchEntry, Pallet, WipEntry


class WipHandoverMixin:
    """Order dispatch, robot palletizing, WIP half-pallet buffering, and finished handover."""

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

    def schedule_dispatch(self):
        if not self.dispatch_scheduled:
            self.dispatch_scheduled = True
            self.clock.after(0, self.dispatch)

    def wake_release(self, at):
        if self.release_wake == at:
            self.release_wake = None
            self.schedule_dispatch()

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
                if entry.arrived and not entry.reserved:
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
                if self.hook_recorder is not None:
                    for hook, chosen, count in (
                        ("admission", planned_order.order_id, len(candidates)),
                        ("palletizer", f"R{slot[0] + 1}:{slot[1]}", len(free)),
                    ):
                        if count > 1:
                            self.hook_recorder.record(
                                hook, time_s=self.clock.now, default_choice=chosen, chosen=chosen,
                                reason=f"initial_{self.algorithm}_plan", feasible_count=count,
                            )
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
                    if self.sku_policy != "default" or self.custom_hooks.get("sku"):
                        options = self.available_skus(demand)
                        sku = self.choose_sku(side, 0, demand, options, sku if sku in options else None)
                    if sku is not None:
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
            pal=self.config["robot_ids"][r], rack=rack, boxes=boxes, end=self.clock.now, order=order_id
        )
        for carton in loaded:
            self.records[carton.carton_id]["finished_id"] = finished_id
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
            self.empty_issuing[side].append((recycled, self.clock.now, arrive, target, self.config["robot_ids"][robot_index]))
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
