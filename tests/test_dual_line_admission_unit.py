"""Fast millisecond-level unit tests for cad2sim.kernel.dual_line.admission."""

from __future__ import annotations

from collections import Counter
import unittest

from cad2sim.kernel.dual_line.admission import (
    AdmissionMixin,
    AdmissionSnapshot,
    compute_sku_sharing,
    score_sku_pair,
)
from cad2sim.kernel.dual_line.models import Order


class _MockPallet:
    def __init__(self, sku):
        self.sku = sku


class _MockStation:
    def __init__(self, sku=None, next_sku=None):
        self.sku = sku
        self.next_sku = next_sku


class _MockLane:
    def __init__(self, side, stations, reserved_skus=()):
        self.side = side
        self.stations = stations
        self.reserved = [_MockPallet(s) for s in reserved_skus]
        self.state = "idle"
        self.state_since = 0.0
        self.state_seconds = Counter()


class _MockAssignment:
    def __init__(self, robot_index: int, order: Order, unassigned: Counter, packed: int = 0):
        self.robot_index = robot_index
        self.order = order
        self.unassigned = unassigned
        self.packed = packed


class _StubAdmission(AdmissionMixin):
    def __init__(self, lanes, robots, slots, *, algorithm="palletizing"):
        self.lanes = lanes
        self.robots = robots
        self.slots = slots
        self.algorithm = algorithm
        self.admission_policy = "default"
        self.palletizer_policy = "default"
        self.sku_policy = "default"
        self.custom_hooks = {}
        self.hook_stats = {}
        self.hook_recorder = None
        self.dispatch_slots = {}
        self.batch_index = 0
        self.spread_by_batch = [True]
        self.depal_time = [2.0, 2.0]
        self.robot_time = [4.0 for _ in robots]
        self.config = {
            "conveyor_speed_mps": 0.5,
            "carton_pitch_m": 0.5,
            "palletize_seconds": 4.0,
        }


class TestDualLineAdmissionUnit(unittest.TestCase):
    def test_compute_sku_sharing_positive_and_zero_overlap(self):
        demand = Counter({"SKU-A": 6, "SKU-B": 4, "SKU-C": 2})
        self.assertEqual(
            compute_sku_sharing(demand, [{"SKU-A"}, {"SKU-B"}]),
            (10, 2, 2, 12),
        )
        self.assertEqual(
            compute_sku_sharing(demand, [{"SKU-X"}, {"SKU-Y"}]),
            (0, 0, 0, 12),
        )

    def test_score_sku_pair_handles_overlap_without_double_counting(self):
        demand = {"SKU-A": 10, "SKU-B": 5, "SKU-C": 3}
        self.assertEqual(score_sku_pair(demand, {"SKU-A", "SKU-B"}, {"SKU-B", "SKU-C"}), 18)
        self.assertEqual(score_sku_pair(demand, set(), set()), 0)

    def test_admission_snapshot_defaults(self):
        snap = AdmissionSnapshot()
        self.assertEqual(snap.active_skus, set())
        self.assertEqual(len(snap.lane_sets), 2)

    def test_remaining_by_robot_and_sku_sharing(self):
        l0 = _MockLane(0, [_MockStation(sku="A")])
        l1 = _MockLane(1, [_MockStation(sku="B")])
        o0 = Order("O0", 0.0, Counter({"A": 5, "C": 3}))
        o1 = Order("O1", 0.0, Counter({"A": 2, "B": 4}))
        slots = {
            (0, 0): _MockAssignment(0, o0, Counter({"A": 5, "C": 3})),
            (1, 0): _MockAssignment(1, o1, Counter({"A": 2, "B": 4})),
        }
        stub = _StubAdmission([l0, l1], [object(), object()], slots)
        rem = stub.remaining_by_robot()
        self.assertEqual(rem[0], Counter({"A": 5, "C": 3}))
        self.assertEqual(rem[1], Counter({"A": 2, "B": 4}))
        # Excluding robot 0, only robot 1's SKUs count in sharing
        sharing = stub.sku_sharing(rem, exclude=0)
        self.assertEqual(sharing["A"], 1)
        self.assertEqual(sharing["B"], 1)
        self.assertEqual(sharing["C"], 0)
        # Active SKUs on lanes are A and B
        self.assertEqual(stub.active_skus(), {"A", "B"})

    def test_palletizing_order_score_and_choose_palletizing_admission(self):
        l0 = _MockLane(0, [_MockStation(sku="A")])
        l1 = _MockLane(1, [_MockStation(sku="B")])
        o_active = Order("O-CUR", 0.0, Counter({"A": 4, "B": 4}))
        slots = {(0, 0): _MockAssignment(0, o_active, Counter({"A": 4, "B": 4}))}
        stub = _StubAdmission([l0, l1], [object(), object()], slots, algorithm="palletizing")

        o_match = Order("O-MATCH", 0.0, Counter({"A": 6, "B": 4}))
        o_disjoint = Order("O-DISJOINT", 0.0, Counter({"Z": 10}))
        demand = stub.remaining_by_robot()
        sharing = stub.sku_sharing(demand, exclude=1)
        active = stub.active_skus()
        self.assertGreater(
            stub.palletizing_order_score(o_match, 1, demand, sharing, active, 10),
            stub.palletizing_order_score(o_disjoint, 1, demand, sharing, active, 10),
        )

        # choose_palletizing_admission should pick robot 1 (load 0) and O-MATCH (index 1)
        idx, slot = stub.choose_palletizing_admission(
            [o_disjoint, o_match], [(0, 1), (1, 0)], demand, [8, 0]
        )
        self.assertEqual(idx, 1)
        self.assertEqual(slot, (1, 0))

    def test_choose_admission_default_picks_least_loaded_empty_robot(self):
        l0 = _MockLane(0, [_MockStation()])
        l1 = _MockLane(1, [_MockStation()])
        o0 = Order("O0", 0.0, Counter({"A": 10}))
        slots = {(0, 0): _MockAssignment(0, o0, Counter({"A": 10}))}
        stub = _StubAdmission([l0, l1], [object(), object()], slots, algorithm="default")
        cands = [Order("O1", 0.0, Counter({"B": 5})), Order("O2", 0.0, Counter({"C": 8}))]
        idx, slot = stub.choose_admission(cands, [(0, 1), (1, 0)])
        self.assertEqual(idx, 0)
        self.assertEqual(slot, (1, 0))


if __name__ == "__main__":
    unittest.main()
