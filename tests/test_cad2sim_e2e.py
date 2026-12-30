"""End-to-end automated test suite for CAD2Sim AI Toolkit."""

from __future__ import annotations

import base64
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core.project_manager import ProjectManager
from cad2sim.core.validator import validate_document
from cad2sim.kernel.bench import compare_profiles, run_monte_carlo
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.registry import create_default_registry
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_dxf, build_two_segment_project

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "tests" / "fixtures" / "palletizing-hub"


class TestCad2SimEndToEnd(unittest.TestCase):
    def _copy_example(self) -> Path:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dst = Path(tmp.name) / "palletizing-hub"
        shutil.copytree(EXAMPLE_DIR, dst, ignore=shutil.ignore_patterns(".cad2sim"))
        return dst

    def test_01_plugin_registry_dogfooding(self) -> None:
        reg = create_default_registry()
        manifests = reg.list_manifests()
        ids = {m["id"] for m in manifests}
        for expected in (
            "cad-dxf",
            "doc-excel",
            "doc-markdown",
            "preset-json",
            "physics-validator",
            "verification-gate",
            "conservation-guard",
            "fifo-default",
            "palletizing-priority",
            "web-25d",
            "html-bundle",
            "report-html",
            "cad2sim-mcp",
        ):
            self.assertIn(expected, ids)
        for m in manifests:
            errs = validate_document("plugin", {k: v for k, v in m.items() if k != "enabled"})
            self.assertEqual(errs, [], f"Manifest schema error for {m['id']}: {errs}")

    def test_02_ingest_verify_and_cad_diff(self) -> None:
        proj_dir = self._copy_example()
        hub = Cad2SimHub(proj_dir)
        ing = hub.ingest_all()
        self.assertEqual(set(ing["ir_ready"]), {"layout", "process", "params"})

        ver = hub.verify("baseline")
        self.assertTrue(ver["ok"], f"Verification failed: {ver}")
        self.assertFalse((proj_dir / ".cad2sim" / "cache" / "verification.html").exists())
        self.assertFalse((proj_dir / ".cad2sim" / "out" / "verification.html").exists())

        # Verify CAD v1 -> v2 Diff automatically recalculates conveyor capacities
        diff = hub.compute_cad_diff(
            proj_dir / "sources" / "layout_v1.dxf",
            proj_dir / "sources" / "layout_v2.dxf",
            item_pitch_m=0.4,
        )
        self.assertGreater(diff["summary"]["conveyors_changed"], 0)
        self.assertGreater(diff["summary"]["stations_added"], 0)

    def test_03_simulate_conservation_and_profiles(self) -> None:
        proj_dir = self._copy_example()
        hub = Cad2SimHub(proj_dir)
        hub.ingest_all()
        t_pal = hub.simulate("baseline", "palletizing-priority")
        t_fifo = hub.simulate("baseline", "fifo-default")

        self.assertEqual(validate_document("trace", t_pal), [])
        self.assertTrue(t_pal["kpis"]["conservation_ok"])
        self.assertTrue(t_fifo["kpis"]["conservation_ok"])
        # On this particular SKU mix the rolling, shared-source plan runs faster.
        self.assertGreater(t_pal["kpis"]["throughput_bph"], t_fifo["kpis"]["throughput_bph"])
        self.assertNotEqual(t_pal["lines"], t_fifo["lines"])
        self.assertEqual(t_pal["frames"][0]["in_transit"], 0)
        self.assertEqual(t_pal["frames"][-1]["delivered"], t_pal["kpis"]["delivered_boxes"])

        # Profile comparison
        comp = compare_profiles(hub.ws, hub.registry)
        by_name = {r["profile"]: r for r in comp}
        self.assertIn("baseline", by_name)
        self.assertIn("fast_depal", by_name)
        self.assertIn("agv_constrained", by_name)
        self.assertGreater(
            by_name["fast_depal"]["throughput_bph"], by_name["agv_constrained"]["throughput_bph"]
        )

        # Monte Carlo
        mc = run_monte_carlo(
            hub.ws.read_ir("layout"),
            hub.ws.read_ir("process"),
            hub.ws.resolve_params("baseline"),
            hub.registry.get("palletizing-priority"),
            trials=5,
        )
        self.assertEqual(mc["trials"], 5)
        self.assertGreater(mc["delivered_mean"], 0)

    def test_04_single_file_offline_html_and_tool_recalc(self) -> None:
        proj_dir = self._copy_example()
        hub = Cad2SimHub(proj_dir)
        hub.ingest_all()
        hub.simulate("baseline")

        out_html = hub.deliver("html-bundle", "baseline")
        self.assertTrue(out_html["ok"])
        html_path = Path(out_html["html_path"])
        self.assertTrue(html_path.exists())
        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn("SimBeaver Verification Gate", html_text)
        for marker in ("#sec-stage", "KPI 总览与设备利用率", "独立质量审查、几何核验与需求台账", "订单执行明细", "生效参数", "window.__CAD2SIM_DATA__"):
            self.assertIn(marker, html_text)
        self.assertNotIn("/api/", html_text)
        self.assertNotIn("<!--__DATA_BOOTSTRAP__-->", html_text)

        out_rep = hub.deliver("report-html", "baseline")
        self.assertTrue(out_rep["ok"])
        self.assertTrue(Path(out_rep["report_path"]).exists())

        out_mcp = hub.deliver("cad2sim-mcp", "baseline")
        self.assertTrue(out_mcp["ok"])

        cat = ToolCatalog(hub.registry)
        rc = cat.call_tool(
            "run_simulation",
            {
                "profile": "baseline",
                "strategy": "palletizing-priority",
                "overrides": {"equipment": {"palletizer_bpm": 18}},
            },
            {"hub": hub},
        )
        self.assertEqual(rc["status"], "ok")
        self.assertTrue(rc["data"]["kpis"]["conservation_ok"])

    def test_05_multi_project_isolation_upload_confirm_run_and_reset(self) -> None:
        """Verify multi-project workspace via ProjectManager + ToolCatalog with customer-free fixtures."""
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws_root = Path(tmp.name)
        shutil.copytree(EXAMPLE_DIR, ws_root / "hub-a", ignore=shutil.ignore_patterns(".cad2sim"))
        build_two_segment_project(ws_root / "line-b")

        pm = ProjectManager(ws_root)
        cat = ToolCatalog()
        ctx = {"pm": pm}

        r_list = cat.call_tool("list_projects", {}, ctx)
        self.assertEqual(r_list["status"], "ok")
        pids = {p["id"] for p in r_list["data"]["projects"]}
        self.assertEqual(pids, {"hub-a", "line-b"})

        # Create new project, upload synthetic DXF, verify unconfirmed run is blocked, then confirm & run
        r_new = cat.call_tool("create_project", {"name": "temp-verify-proj", "project_id": "temp-verify"}, ctx)
        self.assertEqual(r_new["status"], "ok")
        dxf_path = build_two_segment_dxf(ws_root / "_src.dxf")
        r_up = cat.call_tool(
            "import_source",
            {
                "project_id": "temp-verify",
                "filename": "line.dxf",
                "content_b64": base64.b64encode(dxf_path.read_bytes()).decode("ascii"),
            },
            ctx,
        )
        self.assertEqual(r_up["status"], "ok")
        r_blocked = cat.call_tool("run_simulation", {"project_id": "temp-verify"}, ctx)
        self.assertNotEqual(r_blocked["status"], "ok")

        req_text = "连续输送 10 箱，运行 1 小时，输送速度 1 米/秒，箱距 0.5 米，第1段后扫码2秒，2个工位并行，第2段后称重3秒"
        draft = cat.call_tool("propose_design", {"project_id": "temp-verify", "patch": {"text": req_text}}, ctx)["data"]
        self.assertTrue(draft["ready"], draft["questions"])
        conf = cat.call_tool("confirm_design", {"project_id": "temp-verify", "revision": draft["revision"]}, ctx)
        self.assertEqual(conf["status"], "ok")
        r_run = cat.call_tool("run_simulation", {"project_id": "temp-verify"}, ctx)
        self.assertEqual(r_run["status"], "ok")
        self.assertAlmostEqual(r_run["data"]["duration_s"], 42.5, places=2)

        # Reset project and verify isolation (line-b untouched)
        pm.reset_project("temp-verify", clear_sources=True)
        self.assertEqual(pm.get_hub("temp-verify").ws.load_manifest()["sources"], [])
        self.assertEqual(len(pm.get_hub("line-b").ws.load_manifest()["sources"]), 1)


if __name__ == "__main__":
    unittest.main()
