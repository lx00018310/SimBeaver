import unittest
from cad2sim.kernel.operations import schedule_paths, simulate_rework_loop, validate_rework_spec
from cad2sim.kernel.dual_line.fleet import AGVFleet
from cad2sim.quality.events import extract_events_from_native_trace, extract_events_from_openflow3d


class AuditSimulation(unittest.TestCase):
    def test_independent_entries_and_merge(self):
        routes = [{"skus": [sku], "segments": [sku, "merge"],
                   "points": [[0, 0], [1, 0], [2, 0]], "operations": []} for sku in "ab"]
        rows = [{"sku": sku, "boxes": 2} for sku in "ab"]
        physical = {"conveyor_speed_mps": 1, "item_pitch_m": 1}
        blocked = [dict(rows[0], release_minute=1), rows[1]]
        moves = schedule_paths(blocked, routes, physical, 1, 10)
        self.assertEqual([m[4] for m in moves], [1, 1])
        self.assertEqual([m[0] for m in schedule_paths(rows, routes, physical, 1, 10)], [1, 2, 3, 4])
        moves = schedule_paths([dict(rows[0], release_minute=1), rows[1]], routes, physical, 1, 80)
        self.assertEqual([m[0] for m in moves], [61, 62, 1, 2])

    def test_rework_and_ports(self):
        self.assertFalse(validate_rework_spec(dict(trigger_station="t", return_to="r", reject_exit="x",
                                                   max_rework=True, fail_sequence={}))["ready"])
        events = simulate_rework_loop(boxes=3, fail_sequence={"box-1": [True]})["events"]
        self.assertEqual(events, sorted(events, key=lambda e: e["time_s"]))
        fleet = AGVFleet.__new__(AGVFleet)
        fleet.ports = {}
        self.assertEqual(fleet._port_wait("out", 30, 3, True), 0)
        self.assertEqual(fleet._port_wait("out", 1, 3, True), 0)
        self.assertEqual(fleet._port_wait("out", 2, 3), 2)

    def test_openflow_history_uses_conveyor_semantics(self):
        rows = [{"load": "A", "at": node, "event": action}
                for node, action in [("src_in","created"), ("belt_1","enter"), ("sink","consumed")]]
        events = extract_events_from_openflow3d({"history_rows": rows}, id_map={"order_id": "ord"})["events"]
        self.assertEqual([e["action"] for e in events], ["enter_system", "enter_segment", "handover"])
        self.assertTrue(all(e["order_id"] == "ord" for e in events))

    def test_recalled_pallet_and_bad_links(self):
        trace = dict(topology=dict(mode="palletizing", routes=[dict(pal="old", depal="in")]),
                     lines=[dict(order_id="a")], movements=[[1, 2, 3, 0, 0, 0, 0, 6]],
                     racks=[dict(order="a", pal="new", rack=1, boxes=1, end=5, movement_indices=[0])])
        events = extract_events_from_native_trace(trace)["events"]
        self.assertEqual(next(e for e in events if e["action"] == "pallet_closed")["children_ids"], ["box-1"])
        trace["racks"][0]["movement_indices"] = [1]
        with self.assertRaises(ValueError):
            extract_events_from_native_trace(trace)
