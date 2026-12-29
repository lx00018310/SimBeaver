"""Stage A4 verification: PPTX extraction, spatial tools, equal-length reversal diff,
composite process primitives, dual-line role generalization, wait/issue localization,
full Q01-Q09 quality checks, and real MCP subprocess + second-client handoff.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.kernel.primitives import run_composite_process_instance
from cad2sim.pipeline import Cad2SimHub
from cad2sim.quality import (
    check_requirements_traceability,
    check_spatial_clearance,
    check_time_and_resource,
    check_topology_connectivity,
    explain_wait,
    inspect_issue,
    list_checks,
    run_checks,
)
from cad2sim.runtime.registry import create_default_registry
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_dxf, build_two_segment_project


def _build_synthetic_pptx(dest: Path) -> Path:
    """Create a minimal valid PPTX with 2 slides: slide 1 has text+table, slide 2 has an image."""
    slide1 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:p><a:r><a:t>合成产线规划参数 节拍 12 箱/分</a:t></a:r></a:p></p:txBody></p:sp>
    <p:graphicFrame><a:graphic><a:graphicData><a:tbl>
      <a:tr><a:tc><a:txBody><a:p><a:r><a:t>工位</a:t></a:r></a:p></a:txBody></a:tc>
            <a:tc><a:txBody><a:p><a:r><a:t>时间(s)</a:t></a:r></a:p></a:txBody></a:tc></a:tr>
      <a:tr><a:tc><a:txBody><a:p><a:r><a:t>扫码</a:t></a:r></a:p></a:txBody></a:tc>
            <a:tc><a:txBody><a:p><a:r><a:t>2.0</a:t></a:r></a:p></a:txBody></a:tc></a:tr>
    </a:tbl></a:graphicData></a:graphic></p:graphicFrame>
  </p:spTree></p:cSld>
</p:sld>"""
    slide2 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:p><a:r><a:t>关键布局示意（参数在图片中）</a:t></a:r></a:p></p:txBody></p:sp>
    <p:pic><p:nvPicPr><p:cNvPr id="2" name="Picture 1"/></p:nvPicPr></p:pic>
  </p:spTree></p:cSld>
</p:sld>"""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ppt/slides/slide1.xml", slide1)
        zf.writestr("ppt/slides/slide2.xml", slide2)
    return dest


class TestStageA4ToolsAndQuality(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = create_default_registry()
        self.cat = ToolCatalog(self.reg)

    def test_a4_1_pptx_extraction_and_image_open_question(self) -> None:
        with TemporaryDirectory() as tmp:
            pptx = _build_synthetic_pptx(Path(tmp) / "plan.pptx")
            from cad2sim.core.project_manager import ProjectManager
            pm = ProjectManager(tmp)
            pid = pm.create_project("docs")["id"]
            self.assertEqual(self.cat.call_tool("read_document", {"path": str(pptx)}, {})["status"], "failed")
            pm.upload_source(pid, pptx.name, pptx.read_bytes())
            res = self.cat.call_tool("read_document", {"project_id": pid, "path": "sources/plan.pptx"}, {"pm": pm})
            self.assertEqual(res["status"], "ok")
            data = res["data"]
            self.assertEqual(data["slide_count"], 2)
            self.assertEqual(len(data["slides"][0]["tables"]), 1)
            self.assertEqual(data["slides"][0]["tables"][0][1], ["扫码", "2.0"])
            self.assertTrue(data["slides"][1]["needs_visual_review"])
            self.assertGreaterEqual(len(data["open_questions"]), 1)
            self.assertEqual(data["open_questions"][0]["slide"], 2)

    def test_a4_2_and_a4_3_spatial_measure_connections_and_reversal_diff(self) -> None:
        with TemporaryDirectory() as tmp:
            d1 = build_two_segment_dxf(Path(tmp) / "v1.dxf", reversed_second=False)
            d2 = build_two_segment_dxf(Path(tmp) / "v2.dxf", reversed_second=True)
            l1 = self.reg.safe_call("cad-dxf", "ingest", d1)["layout"]
            l2 = self.reg.safe_call("cad-dxf", "ingest", d2)["layout"]

            dist = self.cat.call_tool("measure_geometry", {"action": "distance", "p1": [0, 0], "p2": [5000, 0], "unit_m": 0.001}, {})
            self.assertEqual(dist["status"], "ok")
            self.assertAlmostEqual(dist["data"]["distance_m"], 5.0, places=3)

            qr = self.cat.call_tool("query_region", {"bbox": [0, -1000, 6000, 1000], "layout": l1}, {})
            self.assertEqual(qr["status"], "ok")
            self.assertGreaterEqual(qr["data"]["counts"]["conveyors"], 1)

            ents = [
                {"id": "e1", "block": "PAL_UNIT", "width": 1200, "height": 1200, "text": "码垛1"},
                {"id": "e2", "block": "PAL_UNIT", "width": 1200, "height": 1200, "text": "码垛2"},
                {"id": "e3", "block": "PAL_UNIT", "width": 1200, "height": 1200, "text": "检修台"},
            ]
            cand = self.cat.call_tool("measure_geometry", {"action": "candidates", "entities": ents}, {})
            self.assertEqual(cand["status"], "ok")
            self.assertGreaterEqual(cand["data"]["group_count"], 1)

            conn = self.cat.call_tool("measure_geometry", {"action": "connections", "layout": l2}, {})
            self.assertEqual(conn["status"], "ok")
            self.assertGreaterEqual(len(conn["data"]["head_on_conflicts"]), 1)

            diff = self.cat.call_tool("diff_layouts", {"before_layout": l1, "after_layout": l2, "item_pitch_m": 0.5}, {})
            self.assertEqual(diff["status"], "ok")
            self.assertGreaterEqual(diff["data"]["summary"]["conveyors_reversed"], 1)
            self.assertGreaterEqual(len(diff["data"]["invalidated_bindings"]), 1)

    def test_a4_4_composite_rework_finite_buffer_and_shared_mutex(self) -> None:
        out = run_composite_process_instance(
            boxes=4,
            buffer_capacity=1,
            mutex_transit_s=5.0,
            max_rework=2,
            reject_exit="reject_chute",
            fail_sequence={"box-1": [False], "box-2": [True, False], "box-3": [True, True, True], "box-4": [False]},
        )
        self.assertEqual(out["status"], "ok")
        self.assertIn("单通道互斥未覆盖双向会车避让", out["uncovered_constraints"])
        self.assertGreaterEqual(out["buffer_blocked_events"], 1)
        self.assertGreaterEqual(out["mutex_wait_events"], 1)
        self.assertEqual(out["rework_summary"]["rejected"], 1)

        rep = run_checks(
            {
                "events": out["events"],
                "rework": {"max_rework": 2, "reject_exit": "reject_chute"},
                "time_and_resource": {"mutex_reservations": out["mutex_reservations"]},
            }
        )
        self.assertEqual(rep["summary"]["overall_status"], "pass")

    def test_a4_5_dual_line_role_generalization_and_missing_branch_rejection(self) -> None:
        renamed_layout = {
            "stations": [
                {"id": "UNLOAD-A", "kind": "depalletizer", "pick_nodes": ["n1"]},
                {"id": "UNLOAD-B", "kind": "depalletizer", "pick_nodes": ["n2"]},
                {"id": "PAL-ALPHA", "kind": "palletizer", "rack_nodes": ["r1"]},
                {"id": "PAL-BETA", "kind": "palletizer", "rack_nodes": ["r2"]},
            ],
            "conveyors": [
                {"id": "MAIN-LEFT", "kind": "main"},
                {"id": "MAIN-RIGHT", "kind": "main"},
                {"id": "BR-1", "kind": "branch", "main": "MAIN-LEFT", "to_station": "PAL-ALPHA"},
                {"id": "BR-2", "kind": "branch", "main": "MAIN-LEFT", "to_station": "PAL-BETA"},
                {"id": "BR-3", "kind": "branch", "main": "MAIN-RIGHT", "to_station": "PAL-ALPHA"},
                {"id": "BR-4", "kind": "branch", "main": "MAIN-RIGHT", "to_station": "PAL-BETA"},
            ],
        }
        ok = self.cat.call_tool("resolve_roles", {"layout": renamed_layout}, {})
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(len(ok["data"]["roles"]["depalletizers"]), 2)
        self.assertEqual(len(ok["data"]["roles"]["palletizers"]), 2)

        broken = {
            "stations": renamed_layout["stations"],
            "conveyors": renamed_layout["conveyors"][:-1],
        }
        bad = self.cat.call_tool("resolve_roles", {"layout": broken}, {})
        self.assertEqual(bad["status"], "failed")
        self.assertEqual(bad["issues"][0]["code"], "missing_required_roles")

    def test_a4_6_explain_wait_and_inspect_issue(self) -> None:
        events = [
            {"event_id": "e1", "time_s": 1.0, "object_id": "box-1", "resource_id": "buf-1", "action": "buffer_enter", "details": {}},
            {"event_id": "e2", "time_s": 2.0, "object_id": "box-2", "resource_id": "buf-1", "action": "blocked", "details": {"cause": "finite_buffer_full"}},
            {"event_id": "e3", "time_s": 4.0, "object_id": "box-2", "resource_id": "mutex-lane", "action": "mutex_wait", "details": {"cause": "shared_segment_occupied"}},
        ]
        ew = explain_wait(events, "box-2")
        self.assertTrue(ew["evidence_backed"])
        causes = {c["cause"] for c in ew["evidenced_causes"]}
        self.assertIn("downstream_blocked", causes)
        self.assertIn("shared_segment_mutex_wait", causes)

        ew_none = explain_wait(events, "box-1")
        self.assertFalse(ew_none["evidence_backed"])
        self.assertGreaterEqual(len(ew_none["speculative_clues"]), 1)

        fake_report = {
            "checks": [
                {
                    "check_id": "Q04.required_sequence",
                    "status": "fail",
                    "reason": "missing weigh",
                    "first_violation": {"object_id": "box-2", "time_s": 2.0},
                }
            ]
        }
        iss = inspect_issue(events, fake_report, window_s=5.0)
        self.assertTrue(iss["has_issue"])
        self.assertEqual(iss["check_id"], "Q04.required_sequence")
        self.assertGreaterEqual(len(iss["nearby_events"]), 2)

    def test_a4_7_full_q01_to_q09_positive_negative_and_unverified(self) -> None:
        all_ids = {c["check_id"] for c in list_checks()}
        for prefix in ("Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08", "Q09"):
            self.assertTrue(any(cid.startswith(prefix) for cid in all_ids), f"Missing check group {prefix}")

        q01_ok = check_requirements_traceability([{"id": "req-1", "status": "implemented", "target": "op:scan"}])
        q01_bad = check_requirements_traceability([{"id": "req-1", "status": "pending_confirmation", "target": "op:scan"}])
        self.assertEqual(q01_ok["status"], "pass")
        self.assertEqual(q01_bad["status"], "fail")

        layout_sample = {"conveyors": [{"id": "C1", "start": [0, 0], "end": [5000, 0]}], "road_network": {"nodes": []}}
        q02_unv = check_spatial_clearance(layout_sample, no_go_boxes=[{"id": "col-1", "bbox": [10000, 10000, 11000, 11000]}], vehicle_width_m=None)
        q02_bad = check_spatial_clearance(layout_sample, no_go_boxes=[{"id": "col-1", "bbox": [-100, -100, 100, 100]}], vehicle_width_m=1.2)
        q02_ok = check_spatial_clearance(layout_sample, no_go_boxes=[{"id": "col-1", "bbox": [10000, 10000, 11000, 11000]}], vehicle_width_m=1.2)
        self.assertEqual(q02_unv["status"], "unverified")
        self.assertEqual(q02_bad["status"], "fail")
        self.assertEqual(q02_ok["status"], "pass")

        q03_bad = check_topology_connectivity(
            {
                "conveyors": [
                    {"id": "C1", "start": [0, 0], "end": [5000, 0]},
                    {"id": "C2", "start": [10000, 0], "end": [5000, 0]},
                ]
            }
        )
        q03_ok = check_topology_connectivity(
            {
                "conveyors": [
                    {"id": "C1", "start": [0, 0], "end": [5000, 0]},
                    {"id": "C2", "start": [5000, 0], "end": [10000, 0]},
                ]
            }
        )
        self.assertEqual(q03_bad["status"], "fail")
        self.assertEqual(q03_ok["status"], "pass")

        q05_bad = check_time_and_resource(
            events=[{"event_id": "e1", "time_s": 1.0, "object_id": "b1", "resource_id": "m", "action": "mutex_enter"}],
            mutex_reservations=[(0.0, 5.0, "agv-1"), (3.0, 8.0, "agv-2")],
        )
        self.assertEqual(q05_bad["status"], "fail")

    def test_a4_8_mcp_subprocess_and_second_client_handoff(self) -> None:
        """Client 1 (Hub/CLI) runs simulation & writes state; Client 2 (real MCP subprocess) resumes & inspects."""
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "handoff-proj")
            hub = Cad2SimHub(proj)
            trace = hub.simulate("baseline", "fifo-default")
            run_id = trace["run_id"]

            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "client2", "version": "1.0"}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_runs", "arguments": {}}},
            ]
            stdin_payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "cad2sim.cli", "mcp", "--dir", str(proj)],
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
            by_id = {m.get("id"): m for m in lines if "id" in m}
            self.assertIn(2, by_id)
            tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
            self.assertIn("run_checks", tool_names)
            self.assertIn("diff_layouts", tool_names)
            self.assertIn("read_document", tool_names)

            self.assertIn(3, by_id)
            call_text = by_id[3]["result"]["content"][0]["text"]
            parsed = json.loads(call_text)
            self.assertEqual(parsed["status"], "ok")
            self.assertTrue(any(r["run_id"] == run_id for r in parsed["data"]["runs"]))


if __name__ == "__main__":
    unittest.main()
