import unittest
from collections import Counter, deque
from copy import deepcopy
from types import SimpleNamespace

from cad2sim.core.model import bind_equipment
from cad2sim.kernel.dual_line import AGVFleet, Clock, LineSimulation, Order, Pallet
from cad2sim.kernel.shipping import Shipping, validate_manifest
from cad2sim.plugins.inputs.doc_excel import _vehicle_orders
from cad2sim.quality.shipping import shipping_errors


class ShippingTests(unittest.TestCase):
    def test_arrival_at_pack_completion_waits_for_reserved_slot_only_once(self):
        from cad2sim.kernel.dual_line.models import CartonBuffer

        for delay in [0.0, 1e-9, 1.0]:
            sim = LineSimulation.__new__(LineSimulation)
            sim.clock = Clock(10)
            branch = CartonBuffer(1, 1, 1, 1, buffer_reserved=1, arrivals={"box": 0})
            robot = SimpleNamespace(working=True, working_until=delay, branches=[branch])
            sim.robots = [robot]
            sim.pump_robot = lambda i: None
            sim.pump_transport = lambda: None
            sim.vision_scans = [[0]]
            sim.vision_last_scan = [[0]]
            sim.clock.after(0, sim.robot_arrival, SimpleNamespace(carton_id="box"), 0,
                            SimpleNamespace(robot_index=0))
            sim.clock.after(delay, setattr, branch, "buffer_reserved", 0)
            if delay == 1.0:
                with self.assertRaisesRegex(RuntimeError, "缓存超过容量"):
                    sim.clock.run()
            else:
                sim.clock.run()
                self.assertEqual(branch.peak_buffer_reserved, 1)
                self.assertEqual(len(branch.queue), 1)
                self.assertFalse(branch.arrivals)

    def test_sync_estimate_uses_next_lane_and_directed_return(self):
        lengths = {("asrs_out", "loading:1"): 1, ("loading:1", "asrs_out"): 10}
        sim = SimpleNamespace(
            config=dict(shipping_manifest={"direct": {"A": [{"pallets": 1}]}},
                        lane_release_policy="sync_estimated", agv_speed_mps=1, agv_dock_seconds=0),
            batches=[dict(truck_ids=["A"])], batch_index=0, loading_dock_boxes=[0, 0],
            router=SimpleNamespace(distance_m=lambda a, b: lengths[a, b]), robot_time=[1])
        shipping = Shipping(sim, [Order("A", 0, Counter(S=10))])
        shipping.free.popleft()
        shipping.wip_staged_boxes["A"] = 1
        self.assertTrue(shipping._is_truck_eligible("A")[0])
        lengths["loading:1", "asrs_out"] = 1
        self.assertFalse(shipping._is_truck_eligible("A")[0])

    def test_split_and_exclusion(self):
        data = _vehicle_orders(
            iter(
                [
                    (
                        "排车号码",
                        "物料",
                        "物料号码",
                        "整板规格",
                        "交货数量",
                        "整板数量",
                        "整板板数",
                        "零头数量",
                        "零头板数",
                    ),
                    ("A", "S", "sample", 20, 43, 40, 2, 3, 1),
                    (None, "X", "other", 30, 33, 30, 1, 3, 1, "栈板车"),
                    ("A", "S", "sample", 20, 20, 20, 1, 0, 0),
                    (2, None, None, None, 96, 90, None, 6, None),
                ]
            )
        )
        manifest = data["shipping_manifest"]
        self.assertEqual(manifest["excluded"], 33)
        self.assertEqual(list(manifest["totals"].values()), [43, 20])
        self.assertEqual(data["target_pick_boxes"], 3)
        validate_manifest(manifest, data["orders"], 96)
        manifest["direct"]["A"][0]["pallets"] = 3
        with self.assertRaises(ValueError):
            validate_manifest(manifest, data["orders"], 96)

    def test_binding_preserves_stand_and_rejects_duplicates(self):
        a = {"id": "a", "kind": "depalletizer", "stand": [1, 3]}
        b = {"id": "b", "kind": "palletizer", "racks": [[9, 9]]}
        layout = {"stations": [a, b]}
        cad = {
            "entities": [
                {"id": str(i), "type": "INSERT", "points": [[2, 2], [4, 6]]}
                for i in range(3)
            ]
        }
        bind_equipment(layout, cad, {"a": ["0"], "b": ["1", "2"]})
        self.assertEqual([a["x"], a["y"]], [3, 4])
        self.assertEqual(a["stand"], [1, 3])
        self.assertNotIn("rack_entities", a)
        self.assertEqual(b["rack_entities"], ["2"])
        for refs in ({"b": ["1"]}, {"b": ["1", "1"]}, {"a": ["unknown"]}):
            with self.assertRaises(ValueError):
                bind_equipment(layout, cad, refs)

    def test_partial_pallet_padding_not_available_twice(self):
        p = Pallet("p", "s", 10, deque([True] * 7 + [None] * 3), 12)
        lane = SimpleNamespace(layer_cycles=0)
        self.assertEqual(LineSimulation.extend_pallet(None, lane, p, 20), 3)
        self.assertEqual(p.unplanned_boxes, 0)
        self.assertEqual(len(p.cases), 10)

    def test_direct_only_and_mixed_orders_share_one_lane_in_sequence(self):
        clock = Clock(3600)
        sim = LineSimulation.__new__(LineSimulation)
        sim.clock = clock
        sim.batch_index = 0
        router = SimpleNamespace(
            home_nodes=["h"], distance_m=lambda a, b: 1, route=lambda a, b: ([a, b], 1)
        )
        sim.fleets = {
            name: AGVFleet(clock, 1, router, 1, 2)
            for name in ("pick", "loading", "direct")
        }
        ports = {}
        for fleet in sim.fleets.values():
            fleet.ports = ports
        sim.agv_trips = Counter()
        sim.loading_dock_boxes = [0]
        sim.loading_dock_pallets = [0]
        lot = {"sku": "S", "pallets": 1, "size": 20}
        manifest = {
            "totals": {"A": 20, "B": 24},
            "direct": {"A": [lot], "B": [lot]},
            "excluded": 0,
        }
        sim.config = {"shipping_manifest": manifest}
        sim.schedule_dispatch = lambda: None
        sim.batches = [{"truck_ids": ["A", "B"], "batch": 1}]
        shipping = Shipping(sim, [Order("B", 0, Counter(S=4))])
        self.assertFalse(shipping.free)
        clock.run()
        self.assertEqual(shipping.free[0], 0)
        shipping.admit("B")
        cargo = {"id": "p", "boxes": 4, "order_id": "B"}

        def transfer():
            sim.serve_agv(
                "wip_to_loading",
                "wip:0",
                "loading:0",
                shipping.receive,
                "B",
                "pick",
                4,
                carrying=cargo,
            )

        sim.serve_agv("finished_to_wip", "rack:0:0", "wip:0", transfer, carrying=cargo)
        clock.run()
        self.assertFalse(shipping.active)
        self.assertEqual(shipping.history[0]["end"], shipping.history[1]["start"])
        report = {
            "trucks": shipping.history,
            "trucks_in_shift": 2,
            "direct_pallets": 2,
            "direct_boxes": 40,
            "excluded": 0,
            "outbound_pallets": 2,
            "loaded_pallets": 3,
            "in_shift": 44,
            "boxes": 44,
        }
        trace = {
            "dispatch": {
                "shipping": report,
                "loading_dock_boxes": [44],
                "loading_dock_pallets": [3],
            },
            "shift_s": 3600,
            "snapshot": {
                "process": {"rules": {"loading_fleet": 1, "direct_fleet": 1}},
                "params": {
                    "demand": {"shipping_manifest": manifest},
                    "agv": {"count": 3},
                },
            },
            "vehicles": [
                {"id": name, "fleet": name, "trips": f.log[0]}
                for name, f in sim.fleets.items()
            ],
        }
        self.assertEqual(shipping_errors(trace), [])
        for field, value in [("lane", 1), ("start", 0), ("direct", 19)]:
            bad = deepcopy(trace)
            bad["dispatch"]["shipping"]["trucks"][1][field] = value
            self.assertTrue(shipping_errors(bad))
        bad = deepcopy(trace)
        bad["vehicles"][0]["fleet"] = "direct"
        self.assertTrue(shipping_errors(bad))
