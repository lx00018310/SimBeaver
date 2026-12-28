import base64
import json
import re
import tempfile
import unittest
from pathlib import Path

from cad2sim.core.project_manager import ProjectManager
from cad2sim.plugins.outputs.mcp_server import call
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class ReviewRegression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pm = ProjectManager(tmp.name)
        build_two_segment_project(Path(tmp.name) / "a")
        self.h = self.pm.get_hub("a")

    def test_followup(self):
        for text in ["只把扫码时间从2秒改成4秒", "第1段后扫码4秒，其他不变"]:
            draft = self.h.propose({"text": text})
            self.assertTrue(draft["ready"])
            self.h.confirm(draft["revision"])
            self.assertEqual(self.h.simulate()["duration_s"], 44.5)
            self.assertEqual(self.h.ws.read_ir("process")["rules"]["operations"][0]["parallel"], 2)
        self.assertFalse(self.h.propose({"text": "称重失败最多返工两次"})["ready"])

    def test_history_export(self):
        trace = self.h.simulate()
        d = self.h.propose({"text": "只把扫码时间从2秒改成4秒"})
        self.h.confirm(d["revision"])
        path = self.h.deliver("html-bundle", run_id=trace["run_id"])["html_path"]
        html_text = Path(path).read_text(encoding="utf8")
        match = re.search(r"window\.__CAD2SIM_DATA__ = (\{.*?\});</script>", html_text, re.S)
        self.assertIsNotNone(match)
        embedded = json.loads(match.group(1))
        self.assertEqual(embedded["process"]["rules"]["operations"][0]["seconds"], 2)

    def test_mcp_workspace(self):
        call(self.pm, "create_project", {"name": "b"})
        dx = next(self.h.ws.sources_dir.glob("*.dxf"))
        args = dict(project_id="b", filename="line.dxf", content_b64=base64.b64encode(dx.read_bytes()).decode())
        self.assertEqual(call(self.pm, "import_source", args)["status"], "ok")
        req = {"project_id": "b", "patch": {"text": "连续输送 10 箱，运行 1 小时，输送速度 1 米/秒，箱距 0.5 米，第1段后扫码2秒，2个工位并行，第2段后称重3秒"}}
        data = call(self.pm, "propose_design", req)["data"]
        self.assertTrue(data["ready"], data["questions"])
        call(self.pm, "confirm_design", dict(project_id="b", revision=data["revision"]))
        run = call(self.pm, "run_simulation", dict(project_id="b",engine_id="engine-native"))
        self.assertEqual(run["data"]["duration_s"],42.5)
        self.assertEqual(self.h.ws.list_runs(), [])

    def test_isolation(self):
        cat = ToolCatalog()
        self.assertNotEqual(cat.call_tool("get_context", {"project_id":"b"}, {"hub":self.h})["status"], "ok")
        with self.assertRaises(ValueError):
            self.h.ws.load_run_trace("../other")

    def test_quality_evidence(self):
        from cad2sim.quality.checks import check_spatial_clearance, check_required_sequence, run_checks
        layout = {"unit_m": .001, "conveyors": [{"id": "C", "start": [0, 0], "end": [5000, 0]}]}
        for y, expected in [(0, "fail"), (40, "pass")]:
            res = check_spatial_clearance(layout, no_go_boxes=[{"bbox":[201, y, 210, y + 10]}], vehicle_width_m=1)
            self.assertEqual(res["status"], expected)
        ev = [dict(object_type="box", object_id="one", action="station_start", resource_id="weigh")]
        self.assertEqual(check_required_sequence(ev, ["weigh"])["status"], "fail")
        ev[0]["action"] = "station_end"
        self.assertEqual(check_required_sequence(ev, ["weigh"], expected_loads=2)["status"], "fail")
        self.assertEqual(check_required_sequence(ev, ["weigh"], expected_loads=1)["status"], "pass")
        self.assertEqual(run_checks({})["summary"]["overall_status"], "unverified")

    def test_bad_edits(self):
        from cad2sim.core import changes, model
        rev = model.saved_design(self.h.ws)["revision"]
        for n, item in enumerate([
            dict(op="set", target="operation:扫码", field="seconds", value=500, unit="ms"),
            dict(op="set", target="operation:扫码", field="seconds", value=-1, unit="s"),
            dict(op="move", target="station:absent", position_mm=[0, 1]),
        ]):
            result = changes.propose_change(self.h, dict(project_id="a", changes=[item], request_id=f"invalid-{n}", base_revision=rev))
            self.assertNotEqual(result["status"], "ok")
            self.assertEqual(model.saved_design(self.h.ws)["revision"], rev)
        for _ in range(2):
            self.assertFalse(self.h.propose({"text":"扫码时间从5秒改为4秒"})["ready"])

    def test_ledger_and_gates(self):
        cat, ctx = ToolCatalog(), {"hub":self.h}
        q = cat.call_tool("add_question", {"target_id":"test","prompt":"是否启用"}, ctx)["data"]
        self.assertFalse(self.h.verify()["ok"])
        self.assertEqual(cat.call_tool("resolve_question", dict(question_id=q["question_id"], answer="启用"), ctx)["status"], "ok")
        self.assertTrue(self.h.verify()["ok"])
        self.h.registry.set_enabled("conservation-guard", False)
        with self.assertRaises(ValueError):
            self.h.simulate()

    def test_block_overlay(self):
        from cad2sim.core.spatial import inspect_drawing
        data = {"entities":[dict(id=str(i),type="INSERT", name="A", points=[[i,0],[i+1,2]]) for i in (1,5)]}
        both = inspect_drawing(data, repeat_count=2)
        self.assertIsNone(both["groups"][0]["confirmed_role"])
        self.assertIn("1.2", both["svg"])
        self.assertEqual(inspect_drawing(data, bbox=[0,-1,3,3])["count"],1)
        self.assertEqual(inspect_drawing(data, excluded_ids=["1"])["groups"][0]["repeat_count"],1)

    def test_multiple_pallets(self):
        from cad2sim.quality.events import extract_events_from_native_trace
        tr = dict(mode="palletizing", routes=[dict(pal="R")], orders=[dict(order_id="x")],
                  movements=[[0,1,2,0,0,1,1,5], [3,4,5,0,0,1,1,8]],
                  racks=[dict(pal="R", order="x", rack=1, boxes=1, end=t) for t in [3,6]])
        events = extract_events_from_native_trace(tr)["events"]
        self.assertEqual([e["children_ids"] for e in events if e["action"]=="pallet_closed"], [["box-1"],["box-2"]])
        self.assertEqual([e["parent_id"] for e in events if e["action"]=="station_end"], ["pallet-1","pallet-2"])

    def test_business_gate_and_history(self):
        cat, ctx = ToolCatalog(), {"hub": self.h}
        req = dict(req_id="order", original_text="先扫码再称重", target_field="rules.operations",
                   status="implemented", expected=["扫码","称重"], check_method="Q04.required_sequence")
        self.assertEqual(cat.call_tool("upsert_requirement",req,ctx)["status"], "ok")
        tr = self.h.simulate()
        self.assertEqual(tr["business_checks"][0]["result"]["status"], "pass")
        cat.call_tool("upsert_requirement",dict(req, expected=["称重","扫码"]),ctx)
        self.assertIsNone(self.h.last_run())
        with self.assertRaisesRegex(ValueError, "Q04"):
            self.h.simulate()
        self.assertEqual(len(self.h.ws.list_runs()), 1)
        path = self.h.ws.record_path(self.h.ws.runs_dir, tr["run_id"], ".trace.json")
        path.write_text("{}", encoding="utf8")
        with self.assertRaises(ValueError):
            self.h.deliver("html-bundle", run_id=tr["run_id"])

    def test_restore_is_idempotent(self):
        from cad2sim.core import changes, model
        rev = model.saved_design(self.h.ws)["revision"]
        first = changes.restore_revision(self.h, rev, "restore-request")
        retry = changes.restore_revision(self.h, rev, "restore-request")
        self.assertEqual(first["effective_revision"], retry["effective_revision"])

    def test_mcp_manifest_and_comparison(self):
        from cad2sim.plugins.outputs.mcp_server import all_mcp_tools
        self.h.simulate()
        payload = self.h.deliver("cad2sim-mcp")
        manifest = json.loads(Path(payload["mcp_manifest"]).read_text(encoding="utf8"))
        self.assertEqual(manifest["tools"], all_mcp_tools())
        result = call(self.pm, "compare_profiles", {"project_id":"a"})
        self.assertEqual(result["status"], "ok", result)
        self.assertTrue(result["data"]["profiles"])
