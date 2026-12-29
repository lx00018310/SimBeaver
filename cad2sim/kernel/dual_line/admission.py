"""Pure admission, order-scoring, and SKU-selection decision layer for dual-line scheduling."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations
import math


@dataclass
class AdmissionSnapshot:
    """Explicit read-only decision input container for standalone unit testing and custom policies."""

    active_skus: set = field(default_factory=set)
    lane_sets: list[set] = field(default_factory=lambda: [set(), set()])
    remaining_by_robot: dict = field(default_factory=dict)
    pending_orders: list = field(default_factory=list)
    lane_rates: tuple[float, float] = (1.0, 1.0)


def compute_sku_sharing(demand: Counter, active_sets: list[set]) -> tuple[int, int, int, int]:
    """Pure scoring helper: return (shared_boxes, shared_skus, active_lane_hits, total_boxes)."""
    union = set().union(*active_sets) if active_sets else set()
    shared_skus = sum(1 for sku, qty in demand.items() if qty > 0 and sku in union)
    shared_boxes = sum(qty for sku, qty in demand.items() if qty > 0 and sku in union)
    lane_hits = sum(1 for lane in active_sets if any(demand.get(sku, 0) > 0 for sku in lane))
    return (shared_boxes, shared_skus, lane_hits, demand.total())


def score_sku_pair(demand_by_sku: dict[str, int], left: set[str], right: set[str]) -> int:
    """Pure helper: total demand covered by two lane SKU sets."""
    return sum(demand_by_sku.get(sku, 0) for sku in (left | right))


class AdmissionMixin:
    """Read-only decision and scoring methods for order admission and SKU selection."""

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
        if self.sku_policy != "default" or self.custom_hooks.get("sku"):
            sku = self.choose_sku(side, station, forecast, alternatives, sku)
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

    def choose_sku(self, side, station, demand, options=None, preferred=None):
        skus = self.available_skus(demand) if options is None else options
        if not skus:
            return None
        scores = {sku: self.sku_sets_score(self.lane_sets({(side, station): sku}), demand) for sku in skus}
        default_sku = preferred or max(skus, key=lambda sku: scores[sku])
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
