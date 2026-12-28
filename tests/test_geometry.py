"""Geometry gates use only generated drawings and disposable workspaces."""

import json
import os
import subprocess
import tempfile
import unittest
from cad2sim.core import model
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from cad2sim.pipeline import Cad2SimHub
from cad2sim.quality.geometry import check_layout, check_openflow, check_run
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class Geometry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.h = Cad2SimHub(build_two_segment_project(self.root / "line"))
        self.layout = self.h.ws.read_ir("layout")
        self.cad = self.h.ws.read_ir("cad")
        self.cat = ToolCatalog()

    def call(self, name, **args):
        return self.cat.call_tool(name, args, {"hub": self.h})

    def test_direct_cad_evidence_and_revision(self):
        with self.assertRaisesRegex(Exception, "单位.*冲突"):
            self.h.propose({"unit_mm": 1000})
        report = check_layout(self.layout, self.cad)
        self.assertEqual(report["verified_segments"], 2)
        self.assertEqual(report["estimated_segments"], 0)
        self.assertEqual(check_layout(self.layout)["basis"], "model_only")
        bad = deepcopy(self.layout)
        bad["conveyors"][0]["entity"] = "missing"
        with self.assertRaisesRegex(ValueError, "绑定"):
            check_layout(bad, self.cad)
        bad = deepcopy(self.layout)
        bad["conveyors"][0]["length_m"] += 1
        with self.assertRaisesRegex(ValueError, "长度"):
            check_layout(bad, self.cad)
        with self.assertRaisesRegex(ValueError, "单位"):
            check_layout(dict(self.layout, unit_m=1), self.cad)
        moved = deepcopy(self.layout)
        for c in moved["conveyors"]:
            for key in ("start", "end"):
                c[key][0] += 200
        moved["bounds"]["x_max"] += 200
        with self.assertRaisesRegex(ValueError, "偏离|超出"):
            check_layout(moved, self.cad)
        self.h.simulate()
        self.h.ws.write_ir("layout", moved)
        self.assertFalse(self.h.verify()["ok"])
        with self.assertRaisesRegex(ValueError, "核验"):
            self.h.last_run()
        for engine in ("engine-native", "engine-openflow3d"):
            for tool, opts in [
                ("compile_scenario", {}),
                ("run_simulation", {"trial": True}),
            ]:
                self.assertNotEqual(
                    self.call(tool, engine_id=engine, **opts)["status"], "ok"
                )

    def test_sealed_export_rechecks_topology(self):
        trace = self.h.simulate()
        rid = trace["run_id"]
        stored = self.h.ws.load_run_trace(rid)
        self.assertEqual(check_run(stored), trace["geometry_check"])
        self.assertEqual(
            self.call("audit_run", run_id=rid)["data"]["geometry_check"]["routes"], 1
        )
        stored["topology"]["routes"][0]["points"][0][0] += 200
        with patch.object(self.h.ws, "load_run_trace", return_value=stored):
            for fmt in ("html-bundle", "web-25d", "report-html"):
                with self.subTest(fmt=fmt), self.assertRaisesRegex(ValueError, "偏离"):
                    self.h.deliver(fmt, run_id=rid)

    def test_moved_interpolation_is_rejected_even_with_unchanged_route(self):
        from cad2sim.quality.audit import audit_trace

        rid = self.h.simulate()["run_id"]
        trace = self.h.ws.load_run_trace(rid)
        route = trace["topology"]["routes"][0]
        original = deepcopy(route["points"])
        route["steps"][0][3][0] += 10
        self.assertEqual(original, route["points"])
        with self.assertRaisesRegex(ValueError, "回放分段"):
            check_run(trace)
        audit = audit_trace(trace)
        self.assertIn("Q04.route_execution", audit["summary"]["blocking_failures"])
        with (
            patch.object(self.h.ws, "load_run_trace", return_value=trace),
            self.assertRaisesRegex(ValueError, "审查未通过"),
        ):
            self.h.deliver("html-bundle", run_id=rid)

    def test_single_file_html_and_derived_underlay(self):
        self.h.simulate()
        page = Path(self.h.deliver("html-bundle")["html_path"])
        self.assertIn("俯视核图", page.read_text(encoding="utf8"))
        payload = json.loads(
            Path(self.h.deliver("web-25d")["payload_path"]).read_text("utf8")
        )
        self.assertEqual(payload["underlay"]["entities"], 2)
        self.assertEqual(payload["geometry_check"]["verified_segments"], 2)
        with self.assertRaisesRegex(ValueError, "html-bundle"):
            self.h.deliver("project")
        if python := os.environ.get("CAD2SIM_BROWSER_PYTHON"):
            script = (
                Path(__file__).resolve().parents[1]
                / "cad2sim/quality/check_native_view.py"
            )
            views = json.loads(
                subprocess.check_output(
                    [python, "-B", "-X", "utf8", str(script), str(page)], timeout=90
                )
            )
            self.assertEqual(len(views), 5)
        # Verify derived sealed linework project directly without portable.py
        derived_dir = self.root / "derived_proj"
        hub = Cad2SimHub(derived_dir)
        hub.ws.ensure_dirs()
        hub.ws.write_json(
            hub.ws.sources_dir / "model.json",
            {"layout": payload["layout"], "process": payload["process"], "params": payload["params"]},
        )
        hub.ws.write_json(hub.ws.sources_dir / "linework.json", payload["underlay"])
        manifest = hub.ws.load_manifest()
        manifest["sources"] = [{"path": "sources/model.json", "plugin": "preset-json", "role": "primary"}]
        manifest["derived_plot"] = {
            "binding": payload["geometry_check"],
            "digest": model.digest(payload["underlay"]),
        }
        hub.ws.save_manifest(manifest)
        manifest["reviewed_source"] = model.source_key(hub.ws)
        hub.ws.save_manifest(manifest)
        g = hub.ingest_all()["geometry_check"]
        self.assertEqual(g["basis"], "derived")
        self.assertEqual(hub.underlay(hub.ws.read_ir("layout"), g), payload["underlay"])
        hub.ws.write_json(hub.ws.sources_dir / "linework.json", {})
        with self.assertRaisesRegex(ValueError, "线稿"):
            hub.underlay(hub.ws.read_ir("layout"), g)

    def test_empty_cad_plot_cannot_be_delivered(self):
        self.h.simulate()
        with patch.object(self.h, "underlay", return_value={"ink": ["", ""]}):
            for output in ("html-bundle", "web-25d"):
                with (
                    self.subTest(output=output),
                    self.assertRaisesRegex(ValueError, "无可绘制"),
                ):
                    self.h.deliver(output)

    def test_openflow_projection_and_loss(self):
        compiled = self.call("compile_scenario", engine_id="engine-openflow3d")["data"]
        self.assertEqual(compiled["geometry_check"]["tracks"], 2)
        self.assertEqual(compiled["geometry_check"]["operation_stations"], 2)
        original = compiled["compiled"]["scenario"]
        process = self.h.ws.read_ir("process")
        for kind in ("track", "station", "removed", "unknown", "duplicate"):
            scenario = deepcopy(original)
            nodes = scenario["nodes"]
            if kind == "removed":
                nodes.remove(next(n for n in nodes if n["type"] == "station"))
            elif kind in ("unknown", "duplicate"):
                extra = {"id": "extra", "type": "buffer", "output": nodes[1]["id"]}
                if kind == "duplicate":
                    nodes[0]["id"] = nodes[1]["id"]
                else:
                    nodes[0]["output"] = extra["id"]
                    nodes.insert(1, extra)
            else:
                node = next(n for n in nodes if n["type"] == kind)
                point = node["path"]["start"] if kind == "track" else node["position"]
                point[2] += 0.2
            with (
                self.subTest(kind=kind),
                self.assertRaisesRegex(ValueError, "OpenFlow3D"),
            ):
                check_openflow(self.layout, scenario, process)

    def test_station_and_road_cannot_detach(self):
        self.layout["stations"] = [{"id": "port", "x": 0, "y": 0, "entity": "ref"}]
        self.cad["entities"].append(
            {"id": "ref", "type": "INSERT", "points": [[-10, -10], [10, 10]]}
        )
        self.cad["entities"].append(
            {
                "id": "road",
                "role": "lane",
                "type": "LINE",
                "points": [[0, 0], [0, 6000]],
            }
        )
        self.layout["road_network"] = {
            "nodes": [{"id": "a", "x": 0, "y": 0}, {"id": "b", "x": 0, "y": 6000}],
            "edges": [{"from": "a", "to": "b"}],
        }
        g = check_layout(self.layout, self.cad)
        self.assertEqual(g["bound_ids"], ["port"])
        self.assertEqual(g["covered_edges"], [["a", "b"]])
        self.layout["stations"][0]["x"] = 100
        with self.assertRaisesRegex(ValueError, "工位"):
            check_layout(self.layout, self.cad)
        self.layout["stations"][0]["x"] = 0
        self.layout["road_network"]["nodes"][1]["x"] = 100
        with self.assertRaisesRegex(ValueError, "连续"):
            check_layout(self.layout, self.cad)
        junction = self.layout["road_network"]["nodes"][1]
        junction.update(x=0, y=0)
        with self.assertRaisesRegex(ValueError, "长度为零"):
            check_layout(self.layout, self.cad)
        junction["leaf"] = True
        self.assertEqual(check_layout(self.layout, self.cad)["coincident_transfers"], 1)
