"""Unfamiliar blocks, label conflicts, SKU divergence and physical timing."""

import tempfile
import unittest
from pathlib import Path

import ezdxf

from cad2sim.core.project_manager import ProjectManager
from cad2sim.core.design import extract_rules
from cad2sim.kernel.router import DirectedRoadRouter
from cad2sim.kernel.dispatch import partition
from types import SimpleNamespace

REQ = "连续输送 10 箱，运行 1 小时，输送速度 1 米/秒，箱距 0.5 米"


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pm = ProjectManager(self.root)
        self.pm.create_project("cell")
        self.h = self.pm.get_hub("cell")
        self.doc = ezdxf.new(units=4)
        self.m = self.doc.modelspace()

    def upload(self):
        f = self.root / "layout.dxf"
        self.doc.saveas(f)
        self.pm.upload_source("cell", f.name, f.read_bytes())

    def new_line(self):
        self.m.add_lwpolyline([(0, 0), (3000, 4000), (3000, 9000)], dxfattribs={"layer": "L07-滚筒线-02"})
        self.upload()

    def test_stations_and_service(self):
        self.new_line()
        draft = self.h.propose({"text": REQ + "，第1段后扫码2秒，2个工位并行，第2段后称重3秒"})
        self.assertTrue(draft["ready"], draft["questions"])
        self.assertEqual([s["name"] for s in draft["design"]["rules"]["operations"]], ["扫码", "称重"])
        self.h.confirm(draft["revision"])
        t = self.h.simulate()
        self.assertEqual(t["duration_s"], 42.5)
        self.assertEqual(t["movements"][0][-1], 15.5)
        self.assertEqual(len(t["topology"]["routes"][0]["steps"]), 4)
        # A conflicting manual edit cannot silently discard two named operations.
        replacement = dict(operations=[dict(name="复核", after=1, seconds=2, pauses=[[5, 10]])])
        conflict = self.h.propose(dict(rules=replacement))
        self.assertFalse(conflict["ready"])
        self.assertIn("称重", str(conflict["questions"]))
        # Explicitly replace the process, then hold the box at the source until the break ends.
        draft = self.h.propose(dict(text=REQ + "，第1段后复核2秒，复核工位计划停机", rules=replacement))
        self.assertTrue(draft["ready"], draft["questions"])
        self.h.confirm(draft["revision"])
        t = self.h.simulate()
        self.assertEqual(t["movements"][0][0], 5)
        self.assertEqual(t["duration_s"], 35)
        for bad in (dict(seconds=-1), dict(after=3), dict(parallel=0), dict(pauses=[[7, 2]]), dict(extra=3)):
            op = dict(name="复核", after=1, seconds=2)
            op.update(bad)
            self.assertFalse(self.h.propose(dict(rules=dict(operations=[op])))["ready"])

    def test_requires_position_and_pauses(self):
        self.new_line()
        draft = self.h.propose(dict(text=REQ + "，扫码2秒，期间停机一小时"))
        self.assertFalse(draft["ready"])
        self.assertIn("明确扫码位置", str(draft["questions"]))
        self.assertIn("pauses", str(draft["questions"]))
        self.assertTrue(self.h.propose(dict(text=REQ + "，第1段后扫码2秒，不分流，无计划停机"))["ready"])

    def test_branch_by_sku_and_guards(self):
        ids = []
        for a, b in [((0, 0), (1000, 0)), ((1000, 0), (1000, 2000)), ((1000, 0), (1000, -3000))]:
            entity = self.m.add_line(a, b, dxfattribs={"layer": "CV-MAIN-01"})
            ids.append("C" + entity.dxf.handle + "-0")
        self.upload()
        rows = [dict(order_id=k, sku=k, boxes=5) for k in ["A", "B"]]
        draft = self.h.propose(
            dict(
                text=REQ,
                params=dict(
                    demand=dict(orders=rows, target_pick_boxes=10),
                    physical=dict(conveyor_speed_mps=1, item_pitch_m=0.5),
                    shift_hours=1,
                ),
            )
        )
        self.assertFalse(draft["ready"])
        valid = [dict(segments=ids[:2], skus=["A"]), dict(segments=[ids[0], ids[2]], skus=["B"])]
        for paths in (
            [valid[0]],
            [valid[0], dict(valid[1], skus=["A"])],
            [valid[0], dict(valid[1], segments=[ids[2], ids[0]])],
        ):
            self.assertFalse(self.h.propose(dict(rules=dict(paths=paths)))["ready"])
        draft = self.h.propose(dict(rules=dict(paths=valid)))
        self.assertTrue(draft["ready"], draft["questions"])
        self.h.confirm(draft["revision"])
        trace = self.h.simulate()
        self.assertEqual([m[3] for m in trace["movements"]], [0] * 5 + [1] * 5)
        self.assertEqual(trace["duration_s"], 9)

    def blocks(self):
        b = self.doc.blocks.new("X991")
        b.add_lwpolyline([(-800, -500), (-800, 500), (800, 500), (800, -500)], close=True)
        self.m.add_blockref("X991", (0, 0))
        self.m.add_blockref("X991", (5000, 0), dxfattribs={"rotation": 90})
        self.m.add_text("01号 码垛机器人", dxfattribs={"insert": (50, -70)})

    def test_infer_and_correct_anonymous_blocks(self):
        self.blocks()
        self.m.add_text("Palletizer 2", dxfattribs={"insert": (5000, 0)})
        self.new_line()
        draft = self.h.propose(dict(text=REQ))
        self.assertTrue(draft["ready"], draft["questions"])
        stations = draft["summary"]["stations"]
        self.assertEqual([s["kind"] for s in stations], ["palletizer"] * 2)
        self.assertEqual([s["x"] for s in stations], [0, 5000])
        self.h.confirm(draft["revision"])
        self.assertEqual(self.h.ws.read_ir("build")["template"]["mapping"]["block:X991"], "palletizer")
        draft = self.h.propose(dict(mapping={"block:X991": "ignore"}))
        self.assertEqual(draft["summary"]["stations"], [])

    def test_suggested_and_conflicting_labels(self):
        self.blocks()
        self.new_line()
        draft = self.h.propose(dict(text=REQ))
        self.assertFalse(draft["ready"])
        self.assertIn("X991", str(draft["questions"]))
        draft = self.h.propose(dict(mapping={"block:X991": "palletizer"}))
        self.assertTrue(draft["ready"])
        self.m.add_text("拆垛机 02", dxfattribs={"insert": (5000, 0)})
        self.upload()
        draft = self.h.propose(dict(text=REQ, mapping={}))
        row = next(c for c in draft["summary"]["cad"]["candidates"] if c["key"] == "block:X991")
        self.assertEqual(row["status"], "conflict")
        self.assertFalse(draft["ready"])
        draft = self.h.propose(dict(mapping={"id:" + e["id"]: e["labels"][0] for e in row["samples"]}))
        self.assertTrue(draft["ready"])
        self.assertEqual({s["kind"] for s in draft["summary"]["stations"]}, {"depalletizer", "palletizer"})

    def test_template_and_reverse(self):
        self.blocks()
        self.new_line()
        draft = self.h.propose(dict(text=REQ, mapping={"block:X991": "palletizer"}))
        self.h.confirm(draft["revision"])
        template = self.h.ws.read_ir("build")["template"]
        fresh = self.h.propose(dict(mapping={}, template=template, reverse=["layer:L07-滚筒线-02"]))
        self.assertTrue(fresh["ready"], fresh["questions"])
        self.assertEqual(fresh["topology"]["routes"][0]["points"][0], [3000, 9000])
        self.assertEqual(len(fresh["summary"]["stations"]), 2)
        template["sizes_mm"]["block:X991"] = [[600, 900]]
        stale = self.h.propose(dict(template=template))
        self.assertFalse(stale["ready"])
        self.assertEqual(stale["summary"]["cad"]["template_skipped"], ["block:X991"])

    def test_penalty_does_not_inflate_distance(self):
        road = dict(
            nodes=[dict(id=str(i), x=x, y=y) for i, (x, y) in enumerate([(0, 0), (3, 0), (3, 4)])],
            edges=[
                {"from": "0", "to": "2", "cost_units": 10},
                {"from": "0", "to": "1"},
                {"from": "1", "to": "2"},
            ],
        )
        router = DirectedRoadRouter(dict(road_network=road, unit_m=1))
        self.assertEqual(router.route("0", "2"), (["0", "1", "2"], 7))

    def test_vehicle_batch_and_rules(self):
        rows = [dict(order_id=str(i), sku="a", boxes=1) for i in [1, 3, 4]]
        orders, batches = partition(
            rows,
            {"1": 1, "2": 49, "3": 25, "4": 25},
            SimpleNamespace(batch_count=2, batch=None, window_hours=6),
        )
        self.assertEqual([b["vehicles"] for b in batches], [2, 2])
        self.assertEqual([b["orders"] for b in batches], [1, 2])
        self.assertEqual(
            extract_rules("分4批，备货窗口6小时，预拉12托，R3改为10箱/分，关闭半托中转"),
            dict(
                batch_count=4,
                window_hours=6,
                dispatch_buffer_target=12,
                station_bpm={"R3": 10},
                enable_wip_buffer=False,
            ),
        )
