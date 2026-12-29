"""Midstream conveyor transport routing, pickup projection, and dispatch collaborator."""

from __future__ import annotations

from bisect import bisect_right, insort
from collections import Counter, deque
import math
from cad2sim.kernel.dual_line.models import BeltLeg, BufferedCarton
from cad2sim.kernel.dual_line.topology import main_path, staging_path


class TransportMixin:
    """Conveyor transport routing, receiver spacing prediction, and leg dispatch."""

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

    def robot_arrival(self, carton, source, assignment, deferred=False):
        index = assignment.robot_index
        robot = self.robots[index]
        branch = robot.branches[source]
        now = self.clock.now
        if now < branch.last_arrival + branch.pitch / branch.speed - 1e-7:
            raise RuntimeError(f"R{index + 1} 的 {source + 3:02} 分支入口箱距不足")
        if not branch.has_buffer_space():
            release = robot.working_until if robot.working is not None else robot.buffer_wake
            if not deferred and release is not None and now <= release <= now + 1e-7:
                branch.arrivals[carton.carton_id] = release
                self.clock.after(release - now, self.robot_arrival, carton, source, assignment, True)
                return
            raise RuntimeError(f"R{index + 1} 的 {source + 3:02} 分支缓存超过容量")
        branch.arrivals.pop(carton.carton_id)
        branch.last_arrival = now
        branch.reserve_buffer()
        # 14 套视觉识别系统：采集流水码与一维码、绑定订单并指挥分拣入分支
        self.vision_scans[index][source] += 1
        self.vision_last_scan[index][source] = self.clock.now
        branch.receive(self.clock.now, BufferedCarton(source, carton, assignment, self.clock.now))
        self.pump_robot(index)
        self.pump_transport()
