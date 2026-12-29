"""From unlabelled geometry to a reviewed single-file offline HTML deliverable."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

from cad2sim.core.project_manager import ProjectManager
from cad2sim.kernel.engine import run_simulation
from cad2sim.kernel.router import DirectedRoadRouter
from cad2sim.plugins.inputs.doc_excel import _vehicle_orders
from cad2sim.plugins.outputs.mcp_server import handle
from cad2sim.runtime.tools import ToolCatalog

ROOT = Path(__file__).resolve().parents[1]
REQ = "连续输送 1200 箱，运行 8 小时，输送线速度 1.2 m/s，箱距 0.5 米"


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pm = ProjectManager(self.root)
        self.pm.create_project("test")
        self.h = self.pm.get_hub("test")

    def upload(self, doc):
        file = self.root / "layout.dxf"
        doc.saveas(file)
        self.pm.upload_source("test", file.name, file.read_bytes())

    def belt(self):
        doc = ezdxf.new(units=6)
        doc.modelspace().add_lwpolyline([(0, 0), (3, 4), (3, 9)], dxfattribs={"layer": "物流A"})
        self.upload(doc)
        draft = self.h.propose({"text": REQ})
        self.assertFalse(draft["ready"])
        self.assertEqual(draft["summary"]["cad"]["unit_mm"], 1000)
        self.assertFalse(draft["summary"]["stations"])
        approved = self.h.propose({"mapping": {"layer:物流A": "main"}})
        self.assertTrue(approved["ready"], approved)
        self.assertEqual(approved["topology"]["routes"][0]["length_m"], 10)
        with self.assertRaises(ValueError):
            self.h.confirm(draft["revision"])
        return approved

    def test_empty_never_runs(self):
        self.upload(ezdxf.new(units=4))
        result = self.pm.compile_and_run("test")
        self.assertFalse(result["ok"])
        draft = self.h.propose({"text": REQ})
        self.assertFalse(draft["ready"])
        with self.assertRaises(ValueError):
            self.h.confirm(draft["revision"])
        with self.assertRaises(ValueError):
            self.h.simulate()
        self.assertIsNone(self.h.last_run())
        self.assertFalse(self.h.ws.read_ir("layout")["columns"])

    def test_belt_times_orders_and_replay(self):
        self.h.confirm(self.belt()["revision"])
        t = self.h.simulate()
        self.assertEqual(t["kpis"]["delivered_boxes"], 1200)
        self.assertAlmostEqual(t["duration_s"], (1200 * 0.5 + 10) / 1.2)
        for f in t["frames"]:
            self.assertEqual(f["delivered"] + f["remaining"] + f["in_transit"], 1200)
        params = self.h.ws.resolve_params()
        params["demand"] = {"orders": [{"order_id": "Y", "sku": "B", "boxes": 1, "release_minute": 2}]}
        args = [self.h.ws.read_ir("layout"), self.h.ws.read_ir("process"), params]
        short = run_simulation(*args, self.h.registry.get("fifo-default"), max_frames=1)
        long = run_simulation(*args, self.h.registry.get("palletizing-priority"), max_frames=99)
        self.assertEqual(short["kpis"], long["kpis"])
        self.assertGreater(short["movements"][0][0], 120)
        self.assertEqual(short["frames"][-1]["completed_orders"], 1)
        with self.assertRaises(ValueError):
            self.h.simulate(overrides={"physical": {"conveyor_speed_mps": 0}})

    def test_builtin_llm_client_removed(self):
        self.belt()
        with self.assertRaisesRegex(ValueError, "内置模型客户端"):
            self.h.propose(dict(text=REQ), True)

    def test_manual_marks_and_mcp_schema(self):
        from cad2sim.plugins.outputs.mcp_server import call

        doc = ezdxf.new(units=4)
        doc.modelspace().add_line((0, 0), (5000, 0))
        self.upload(doc)
        result = call(
            self.h,
            "propose_design",
            {"patch": {"text": REQ, "marks": [{"role": "main", "points": [[0, 0], [5000, 0]]}]}},
        )
        self.assertEqual(result["status"], "ok")
        result = result["data"]
        self.assertTrue(result["ready"])
        self.assertEqual(result["topology"]["routes"][0]["length_m"], 5)
        self.assertEqual(result["summary"]["cad"]["manual"], 1)
        call(self.h, "confirm_design", {"revision": result["revision"]})
        self.assertEqual(call(self.h, "run_simulation", {})["data"]["kpis"]["delivered_boxes"], 1200)
        page = self.h.deliver("html-bundle")
        self.assertEqual(page["geometry_check"]["estimated_segments"], 1)
        if python := os.environ.get("CAD2SIM_BROWSER_PYTHON"):
            checker = ROOT / "cad2sim/quality/check_native_view.py"
            views = json.loads(subprocess.check_output(
                [python, "-B", "-X", "utf8", str(checker), page["html_path"]], timeout=90
            ))
            self.assertEqual([v["dashed"] for v in views if v["plan"]], [1, 1, 1])
        self.pm.upload_source("test", "spec.md", "班次时长 8 小时".encode())
        self.assertIsNone(self.h.last_run())
        self.assertEqual(len(self.h.propose()["design"]["marks"]), 1)

    def test_bad_design_cannot_change_confirmed_params(self):
        self.h.confirm(self.belt()["revision"])
        path = self.h.ws.root / "design.json"
        data = json.loads(path.read_bytes())
        data["design"]["params"]["shift_hours"] = 99
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(self.h.current())
        with self.assertRaisesRegex(ValueError, "重新建模"):
            self.h.ingest_all()

    def test_mixed_pallet_quantities(self):
        from cad2sim.core.design import extract

        result = extract("来料每托 106 箱，成品每托 60 箱")
        self.assertEqual(result["physical"], {"finished_pallet_boxes": 60, "source_pallet_boxes": 106})

    def test_change_blocks_old_results(self):
        draft = self.belt()
        self.h.confirm(draft["revision"])
        self.h.simulate()
        new = self.h.propose(dict(text="输送速度 2 m/s"))
        self.assertEqual(self.h.last_run()["kpis"]["target_boxes"], 1200)
        self.upload(ezdxf.new(units=4))
        with self.assertRaises(ValueError):
            self.h.confirm(new["revision"])
        self.assertIsNone(self.h.last_run())
        with self.assertRaises(ValueError):
            self.h.deliver("html-bundle")

    def test_agv_round_trip_and_release(self):
        doc = ezdxf.new(units=6)
        ms = doc.modelspace()
        ms.add_text("A", dxfattribs={"layer": "供料口", "insert": (0, 0)})
        ms.add_text("B", dxfattribs={"layer": "成品口", "insert": (10, 0)})
        ms.add_line((0, 0), (10, 0), dxfattribs={"layer": "AGV单向"})
        self.upload(doc)
        params = {
            "shift_hours": 1,
            "physical": {"source_pallet_boxes": 5},
            "demand": {"target_pick_boxes": 7},
            "agv": {"count": 1, "dock_seconds": 2, "speed_mps": 1},
        }
        request = {"mode": "agv", "params": params}
        draft = self.h.propose(request)
        self.assertIn("路网不通", "".join(draft["questions"]))
        draft = self.h.propose({"mapping": {"layer:AGV单向": "two_way"}})
        self.h.confirm(draft["revision"])
        t = self.h.simulate()
        self.assertEqual(t["duration_s"], 38)
        from cad2sim.quality.geometry import check_run
        stored = self.h.ws.load_run_trace(t["run_id"])
        self.assertEqual(check_run(stored)["checked_trips"], 2)
        self.assertEqual(t["geometry_check"]["verified_segments"], 2)
        self.assertEqual(t["geometry_check"]["bound_stations"], 0)  # Text anchors only.
        page = self.h.deliver("html-bundle")
        self.assertEqual(page["geometry_check"]["estimated_segments"], 0)
        stored["vehicles"][0]["trips"][0]["loaded"][0] = "unknown"
        with self.assertRaisesRegex(ValueError, "跳点"):
            check_run(stored)
        self.assertEqual(t["kpis"]["delivered_boxes"], 7)
        self.assertEqual([v["boxes"] for v in t["vehicles"][0]["trips"]], [5, 2])
        t = self.h.simulate(overrides={"shift_hours": 10 / 3600})
        self.assertEqual(t["kpis"]["in_transit_boxes"], 5)
        self.assertEqual(t["kpis"]["delivered_boxes"], 0)

    def test_leaf_cannot_be_shortcut(self):
        layout = {
            "road_network": {
                "nodes": [{"id": str(i), "x": i, "y": 0, "leaf": i == 1} for i in range(3)],
                "edges": [{"from": "0", "to": "1"}, {"from": "1", "to": "2"}],
            }
        }
        with self.assertRaises(ValueError):
            DirectedRoadRouter(layout).route("0", "2")

    def test_exports_follow_effective_parameters(self):
        self.h.confirm(self.belt()["revision"])
        trial = self.h.simulate(overrides={"physical": {"conveyor_speed_mps": 2}})
        self.assertIsNone(self.h.last_run())
        with self.assertRaisesRegex(ValueError, "run_id"):
            self.h.deliver("html-bundle")
        html = Path(self.h.deliver("html-bundle", run_id=trial["run_id"])["html_path"]).read_text(encoding="utf8")
        self.assertIn('"conveyor_speed_mps":2', html)
        self.assertNotIn("<!--__DATA_BOOTSTRAP__-->", html)
        self.assertNotIn("/api/", html)
        with self.assertRaisesRegex(ValueError, "html-bundle"):
            self.h.deliver("project", run_id=trial["run_id"])

    def test_mcp_stdio(self):
        self.belt()

        def request(method, params):
            return json.dumps(dict(id=1, method=method, jsonrpc="2.0", params=params))

        commands = [
            request("initialize", {"protocolVersion": "2025-06-18"}),
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            request("tools/list", {}),
            request("tools/call", {"name": "inspect_entities", "arguments": {"layer": "物流A"}}),
        ]
        output = subprocess.run(
            [sys.executable, "-m", "cad2sim.cli", "mcp", "--dir", str(self.h.ws.root)],
            input="\n".join(commands) + "\n",
            capture_output=True,
            encoding="utf-8",
            check=True,
        )
        init, tools, data = map(json.loads, output.stdout.splitlines())
        self.assertIn("capabilities", init["result"])
        self.assertTrue(all("inputSchema" in t for t in tools["result"]["tools"]))
        self.assertEqual(json.loads(data["result"]["content"][0]["text"])["data"]["total"], 1)
        blocked = handle(self.h, dict(id=2, method="tools/call", params={"name": "run_simulation"}))
        self.assertFalse(blocked["result"]["isError"])
        self.assertEqual(json.loads(blocked["result"]["content"][0]["text"])["status"], "needs_input")
        invalid = handle(self.h, dict(id=3, method="tools/call", params={"name": "run_simulation", "arguments": []}))
        self.assertTrue(invalid["result"]["isError"])

    def test_invalid_input_and_project_isolation(self):
        cat = ToolCatalog()
        ctx = {"pm": self.pm}
        self.assertEqual(cat.call_tool("get_context", {"project_id": "other"}, ctx)["status"], "failed")
        self.assertEqual(
            cat.call_tool("import_source", {"project_id": "test", "filename": "a.xls", "content_b64": "YQ=="}, ctx)["status"],
            "failed",
        )
        self.assertEqual(
            cat.call_tool("propose_design", {"project_id": "test", "patch": {"mapping": {"layer:X": "rogue"}}}, ctx)["status"],
            "failed",
        )
        with self.assertRaises(ValueError):
            self.pm.get_hub("..")
        with self.assertRaises(ValueError):
            self.pm.create_project("test")

    def test_reject_bad_vehicle_total(self):
        rows = iter(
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
                ("v", "sku", "a", 10, 13, 10, 1, 3, 1),
                (1, None, None, None, 15, 10, None, 3, None),
            ]
        )
        with self.assertRaisesRegex(ValueError, "表尾"):
            _vehicle_orders(rows)


