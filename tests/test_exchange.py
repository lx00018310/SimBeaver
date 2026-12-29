import base64
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import openpyxl

from cad2sim.core.project_manager import ProjectManager
from cad2sim.kernel.exchange import simulate_exchange
from cad2sim.quality.exchange import audit_exchange
from cad2sim.runtime.tools import ToolCatalog


def example(**changes):
    c = {
        "duration_s": 250,
        "lines": [
            {
                "name": name,
                "phase_s": 0,
                "period_s": 100,
                "legs": [{"distance_m": 4, "turn_s": 0} for _ in range(5)],
            }
            for name in ("B", "A")
        ],
        "speed_mps": 1,
        "transfer_s": 1,
        "margin": 0,
        "dock_s": 3,
        "battery_wh": 500,
        "initial_pct": 80,
        "trigger_pct": 30,
        "drain_pct_min": 1,
        "idle_pct_min": 0,
        "charge_pct_min": 10,
        "taper_pct": 90,
        "taper_pct_min": 5,
    }
    return dict(c, **changes)


class Exchange(unittest.TestCase):
    def study(self, c):
        result = simulate_exchange(c)
        audit = audit_exchange(c, result)
        self.assertEqual(audit["status"], "pass", audit)
        return result

    def test_clock(self):
        t = self.study(example())
        self.assertEqual([j["slot"] for j in t["jobs"]], [1, 1, 2, 2])
        self.assertEqual([j["start"] for j in t["jobs"]], [100, 124, 200, 224])
        self.assertEqual(t["jobs"][0]["line"], "A")
        self.assertEqual(t["jobs"][0]["drop"], 110)
        self.assertAlmostEqual(t["kpi"]["end_pct"], 78.4)
        for end, count in [(99, 0), (100, 2), (110, 2), (200, 4)]:
            k = self.study(example(duration_s=end))["kpi"]
            self.assertEqual(k["produced"], count)
        self.assertEqual(self.study(example(duration_s=110))["kpi"]["delivered"], 1)

    def test_charge(self):
        t = self.study(example(initial_pct=30, dock_s=0))
        self.assertEqual(t["jobs"][0]["start"], 100)
        t = self.study(example(initial_pct=30, dock_s=3))
        self.assertEqual(t["jobs"][0]["start"], 103)
        t = self.study(
            example(initial_pct=89, trigger_pct=89, dock_s=0, charge_pct_min=60, taper_pct_min=30)
        )
        self.assertEqual([e["action"] for e in t["events"][:3]], ["charge", "taper", "full"])
        self.assertEqual(t["events"][1]["end"], 21)
        t = self.study(example(initial_pct=30, dock_s=110))
        self.assertEqual(t["jobs"][0]["start"], 220)
        self.assertEqual(t["kpi"]["seconds"]["charge"], 0)

    def test_queue_preserves_return_charge(self):
        c = example(initial_pct=15, trigger_pct=20, duration_s=3000, drain_pct_min=8)
        for line in c["lines"]:
            line["period_s"] = 20
        result = self.study(c)
        self.assertIsNone(result["kpi"]["depleted_at"])
        self.assertGreater(result["kpi"]["delivered"], 10)
        self.assertGreater(result["kpi"]["seconds"]["charge"], 120)
        with self.assertRaisesRegex(ValueError, "满电不足"):
            simulate_exchange(example(speed_mps=0.1, drain_pct_min=60))

    def test_stop(self):
        c = example(speed_mps=0.12, duration_s=700)
        t = self.study(c)
        self.assertGreater(t["kpi"]["blocked_line_s"], 0)
        self.assertEqual(t["stops"][0]["start"], 200)
        self.assertEqual(t["stops"][0]["end"], t["jobs"][0]["refill"])
        t = self.study(example(initial_pct=0.001, dock_s=10))
        self.assertAlmostEqual(t["kpi"]["depleted_at"], 0.06)
        self.assertEqual(t["kpi"]["end_pct"], 0)
        self.assertEqual(t["kpi"]["blocked_line_s"], 100)
        self.assertEqual(t["kpi"]["delivered"], 0)

    def test_validation(self):
        for c in [
            example(speed_mps=0),
            example(initial_pct=float("nan")),
            example(trigger_pct=110),
            example(lines=[]),
            example(lines=example()["lines"] * 2),
            example(duration_s=5e9),
            example(unknown=True),
        ]:
            with self.assertRaises(ValueError):
                simulate_exchange(c)
        c = example()
        t = self.study(c)
        t["events"][1]["action"] = "refill"
        t["jobs"][0]["slot"] = 2
        t["kpi"]["delivered"] += 1
        t["kpi"]["busy_pct"] = 0
        t["kpi"]["depleted_at"] = 1
        t["kpi"]["charged_wh"] += 70
        self.assertGreaterEqual(audit_exchange(c, t)["violations"], 4)

    def test_annotation(self):
        import ezdxf

        from cad2sim.runtime.tools import ToolCatalog

        with tempfile.TemporaryDirectory() as td:
            pm = ProjectManager(Path(td))
            pm.create_project("study", project_id="study")
            path = Path(td) / "labels.dxf"
            drawing = ezdxf.new("R2010")
            drawing.header["$INSUNITS"] = 4
            drawing.modelspace().add_mtext(r"站点\P取空", dxfattribs={"insert": (12, 34)})
            drawing.saveas(path)
            pm.upload_source("study", path.name, path.read_bytes())
            cat = ToolCatalog()
            ctx = {"pm": pm}
            cat.call_tool("parse_sources", {"project_id": "study"}, ctx)
            labels = cat.call_tool("locate_labels", {"project_id": "study", "terms": ["站点取空"]}, ctx)
            self.assertEqual(labels["data"]["matches"][0]["anchor_mm"], [12, 34])

    def test_workspace(self):
        cat = ToolCatalog()
        with tempfile.TemporaryDirectory() as td:
            pm = ProjectManager(Path(td))
            for pid in ["one", "two"]:
                pm.create_project(pid, project_id=pid)

            def call(name, pid="one", **args):
                return cat.call_tool(name, dict(project_id=pid, **args), {"pm": pm})

            book = openpyxl.Workbook()
            book.active.append(["route", "seconds"])
            book.active.append(["Z", 17])
            buffer = BytesIO()
            book.save(buffer)
            book.close()
            src = {"filename": "cycle.xlsx", "content_b64": base64.b64encode(buffer.getvalue()).decode()}
            self.assertEqual(call("import_source", **src)["status"], "ok")
            self.assertNotEqual(call("parse_sources")["status"], "ok")
            self.assertEqual(call("import_source", role="reference", **src)["status"], "ok")
            self.assertEqual(call("parse_sources")["status"], "ok")
            sheet = call("read_document", path="sources/cycle.xlsx")["data"]["sheets"][0]
            self.assertEqual(sheet["rows"][1], ["Z", 17])
            self.assertNotEqual(
                call("import_source", filename="x.dxf", content_b64="", role="reference")["status"], "ok"
            )
            self.assertNotEqual(call("locate_labels", terms=["Z"])["status"], "ok")
            r = call("simulate_exchange", scenario=example())
            rid = r["data"]["run_id"]
            self.assertIn(rid, call("get_context")["data"]["exchange_runs"])
            self.assertNotEqual(call("audit_exchange", "two", run_id=rid)["status"], "ok")
            ws = pm.get_hub("one").ws
            ws.invalidate()
            self.assertEqual(call("audit_exchange", run_id=rid)["data"]["audit"]["status"], "pass")
            call("import_source", filename="input.md", content_b64="YQ==")
            self.assertFalse(call("audit_exchange", run_id=rid)["data"]["source_current"])
            path = ws.record_path(ws.runs_dir, rid, ".exchange.json")
            path.write_text("{}", encoding="utf8")
            self.assertNotEqual(call("audit_exchange", run_id=rid)["status"], "ok")
