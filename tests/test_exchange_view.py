"""Synthetic coordinates only. No customer workspaces are needed."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import ezdxf

from cad2sim.core.project_manager import ProjectManager
from cad2sim.gui.exchange import routes
from cad2sim.kernel.exchange import simulate_exchange
from cad2sim.plugins.inputs.cad_dxf import read_cad
from cad2sim.quality.cad_overlay import check_overlay
from cad2sim.quality.exchange import audit_exchange
from cad2sim.runtime.tools import ToolCatalog
from tests.test_exchange import example


def layout():
    nodes = {
        "home": [0, 0],
        "dock": [0, 100],
        "drop": [0, -200],
        "empty": [400, 0],
        "a": [100, 10],
        "b": [100, 50],
        "c": [250, 10],
        "d": [250, 50],
    }
    return {
        "drawing": "a" * 64,
        "nodes_mm": nodes,
        "slots": {"A": ["a", "b"], "B": ["c", "d"]},
        "links": [
            {"a": "home", "b": b, "estimated": True} for b in nodes if b != "home"
        ],
    }


class ExchangeView(unittest.TestCase):
    def test_overlay_coverage(self):
        graph = layout()
        segments = [((-5, -205), (405, 105)), ((0, 0), (0, 50)), ((0, 100), (0, 50))]
        graph["links"][0]["estimated"] = False
        self.assertEqual(check_overlay(graph, segments)["verified_segments"], 1)
        with self.assertRaisesRegex(ValueError, "未连续覆盖"):
            check_overlay(graph, segments[:-1])
        with self.assertRaisesRegex(ValueError, "未连续覆盖"):
            check_overlay(graph, [segments[0], ((0, 0), (0, 30)), ((0, 31), (0, 100))])
        graph["nodes_mm"]["dock"] = [1, 100]
        with self.assertRaisesRegex(ValueError, "未连续覆盖"):
            check_overlay(graph, segments)
        graph["nodes_mm"] = {
            k: [x + 1000, y] for k, (x, y) in graph["nodes_mm"].items()
        }
        with self.assertRaisesRegex(ValueError, "超出原图"):
            check_overlay(graph, segments)

    def test_routes(self):
        graph = layout()
        result = routes(graph, example())
        self.assertEqual(result["trips"]["c"]["refill"], ["empty", "home", "c"])
        self.assertEqual(result["paths"]["undock"], ["dock", "home"])
        graph["links"].pop()
        with self.assertRaisesRegex(ValueError, "未连通"):
            routes(graph, example())
        graph["slots"]["A"] = ["a", "d"]
        with self.assertRaisesRegex(ValueError, "映射"):
            routes(graph, example())

    def test_slot(self):
        c = example(duration_s=270)
        for line in c["lines"]:
            line["legs"][0]["distance_2_m"] = 11
        t = simulate_exchange(c)
        self.assertEqual(t["jobs"][2]["pickup"], 212)
        self.assertEqual(t["jobs"][0]["pickup"], 105)
        self.assertEqual(audit_exchange(c, t)["status"], "pass")
        c["lines"][1]["legs"][0]["distance_2_m"] = 12
        self.assertEqual(audit_exchange(c, t)["status"], "fail")
        c["lines"][1]["legs"][0]["distance_2_m"] = -1
        with self.assertRaises(ValueError):
            simulate_exchange(c)

    def test_export(self):
        with tempfile.TemporaryDirectory() as td:
            pm = ProjectManager(Path(td))
            pm.create_project("test", project_id="test")
            path = Path(td) / "test.dxf"
            doc = ezdxf.new("R2010")
            doc.header["$INSUNITS"] = 4
            part = doc.blocks.new("part", base_point=(5, 0))
            part.add_line((5, 0), (15, 0))
            outer = doc.blocks.new("outer")
            outer.add_blockref("part", (10, 0), dxfattribs={"xscale": -2})
            block = doc.modelspace().add_blockref(
                "outer", (20, 40), dxfattribs={"rotation": 90}
            )
            doc.modelspace().add_lwpolyline(
                [(-10, -210), (410, -210), (410, 110), (-10, 110)], close=True
            )
            doc.modelspace().add_line((0, 0), (0, 100))
            doc.modelspace().add_text("unit")
            doc.saveas(path)
            line = next(
                e
                for e in read_cad(path, underlay=True)["entities"]
                if e["type"] == "LINE"
            )
            self.assertEqual(
                [[round(x) for x in p] for p in line["points"]], [[20, 50], [20, 30]]
            )
            pm.upload_source("test", path.name, path.read_bytes())
            catalog = ToolCatalog()

            def call(name, **kw):
                return catalog.call_tool(
                    name, dict(project_id="test", **kw), {"pm": pm}
                )

            call("parse_sources")
            graph = layout()
            rid = call("simulate_exchange", scenario=example())["data"]["run_id"]

            def export():
                return call("export_exchange", run_id=rid, layout=graph)

            self.assertNotEqual(export()["status"], "ok")
            graph["drawing"] = call("locate_labels", terms=["unit"])["data"]["drawing"]
            response = export()
            self.assertEqual(response["status"], "ok", response)
            self.assertIn("diagnostic", response["data"])
            self.assertIn("skipped", response["data"])
            self.assertEqual(response["data"]["geometry_check"]["elevation_groups"], 0)
            graph["links"][0]["estimated"] = False
            layer = {"ids": [block.dxf.handle], "height_mm": 25, "source": "test"}
            graph["elevations"] = [layer]
            result = export()
            self.assertEqual(result["status"], "ok", result)
            report = result["data"]["geometry_check"]
            self.assertEqual(
                (report["elevation_groups"], report["verified_segments"]), (1, 1)
            )
            graph["elevations"] = [layer, layer]
            self.assertNotEqual(export()["status"], "ok")
            graph["elevations"] = [dict(layer, ids=["missing"])]
            self.assertNotEqual(export()["status"], "ok")
            graph["elevations"] = [dict(layer, height_mm=-1)]
            self.assertNotEqual(export()["status"], "ok")
            del graph["elevations"]
            page = Path(response["data"]["path"])
            self.assertEqual(page.parent, pm.get_hub("test").ws.root)
            self.assertEqual(page.name, "cad2sim_offline.html")
            html = page.read_text(encoding="utf8")
            self.assertIn("M20.0,-50.0 20.0,-30.0", html)
            self.assertIn("function simulateExchange", html)
            self.assertNotIn("__PAYLOAD__", html)
            graph["bounds_mm"] = [0, 0, 1, 1]
            self.assertNotEqual(export()["status"], "ok")
            del graph["bounds_mm"]
            pm.upload_source("test", "new.md", b"new")
            self.assertNotEqual(export()["status"], "ok")

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_nested_dwg_blocks(self):
        js = """
import {expandDrawing} from './cad2sim/plugins/inputs/underlay.mjs'
const insert=(name,x,props={})=>({type:'INSERT',name,handle:name,insertionPoint:{x,y:0},...props})
const db={entities:[insert('outer',20,{rotation:Math.PI/2})]}
const blocks=new Map([
  ['outer',{entities:[insert('part',10,{xScale:-2})]}],
  ['part',{basePoint:{x:5,y:0},entities:[{type:'LINE',handle:'edge'}]}]
])
process.stdout.write(JSON.stringify(expandDrawing(db,blocks,()=>[[5,0],[15,0]])))
"""
        data = json.loads(
            subprocess.check_output(
                ["node", "--input-type=module", "-e", js], cwd=Path(__file__).parents[1]
            )
        )
        self.assertEqual(data["entities"][0]["points"], [[20, 10], [20, -10]])
        self.assertEqual(data["entities"][0]["id"], "outer/part/edge")

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_browser_parity(self):
        cases = [
            example(),
            example(speed_mps=0.12, duration_s=700),
            example(initial_pct=15, trigger_pct=20, duration_s=3000, speed_mps=0.25, drain_pct_min=8),
            example(initial_pct=0),
            example(initial_pct=0.001, dock_s=10),
            example(duration_s=112, initial_pct=10, dock_s=0),
            example(
                duration_s=10000, trigger_pct=100, charge_pct_min=60, drain_pct_min=2.3
            ),
        ]
        cases[-1]["lines"][0]["legs"][0]["distance_2_m"] = 7.25
        js = (
            Path(__file__).parents[1] / "cad2sim/gui/static/exchange_solver.js"
        ).read_text(encoding="utf8")
        js += (
            "\nprocess.stdout.write(JSON.stringify("
            + json.dumps(cases)
            + ".map(simulateExchange)))"
        )
        traces = json.loads(subprocess.check_output(["node"], input=js.encode()))
        for c, actual in zip(cases, traces):
            expected = simulate_exchange(c)
            self.assertEqual(actual["jobs"], expected["jobs"])
            self.assertEqual(actual["events"], expected["events"])
            self.assertEqual(actual["stops"], expected["stops"])
            self.assertEqual(audit_exchange(c, actual)["status"], "pass")
