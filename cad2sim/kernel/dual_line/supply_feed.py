"""Upstream supply feed, depalletizing, carton emission, and empty-pallet return collaborator."""

from __future__ import annotations

from collections import Counter, deque
from functools import partial
import math
from cad2sim.kernel.dual_line.models import Carton, DispatchEntry, Pallet


class SupplyFeedMixin:
    """Supply buffer replenishment, depalletizer cycling, and empty/return pallet handling."""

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
