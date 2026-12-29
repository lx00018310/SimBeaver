import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import openpyxl

from cad2sim.core import changes
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.inputs.doc_excel import DocExcelPlugin
from cad2sim.plugins.inputs.doc_markdown import DocMarkdownPlugin
from cad2sim.plugins.inputs.doc_pptx import extract_pptx
from cad2sim.plugins.inputs.preset_json import PresetJsonPlugin
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class SourceAudit(unittest.TestCase):
    def test_mixed_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "mixed.xlsx"
            workbook = openpyxl.Workbook()
            sheet = workbook.create_sheet()
            sheet.append(["sku", "pallet_boxes", "order_id", "boxes"])
            sheet.append(["s", 60, "order", 35])
            workbook.save(f)
            demand = DocExcelPlugin().ingest(f)["params"]["demand"]
            self.assertEqual(demand["target_pick_boxes"], 35)
            self.assertEqual(demand["sku_profiles"]["s"]["pallet_boxes"], 60)
            sheet.append(["s", 60, "order2", 3.5])
            workbook.save(f)
            workbook.close()
            with self.assertRaises(ValueError):
                DocExcelPlugin().ingest(f)
            f = root / "spec.md"
            f.write_text("复核备注\n```yaml cad2sim:params\nshift_hours: 9\n```", encoding="utf-8-sig")
            info = DocMarkdownPlugin().ingest(f)
            self.assertIn("复核备注", info["notes"])
            self.assertEqual(info["params"]["shift_hours"], 9)
            f = root / "params.json"
            f.write_text('{"robot_boxes_per_minute":[10,12]}', encoding="utf-8-sig")
            params = PresetJsonPlugin().ingest(f)["params"]
            self.assertNotIn("target_pick_boxes", params["demand"])
            self.assertEqual(params["equipment"]["palletizer_bpm"], 11)
            f.write_text('{"sku_profiles":{},"orders":[{"boxes":2}],"shift_hours":8}', encoding="utf8")
            params = PresetJsonPlugin().ingest(f)["params"]
            self.assertEqual(params["demand"]["orders"], [{"boxes": 2}])
            self.assertEqual(params["shift_hours"], 8)

    def test_pptx_order_and_notes(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "plan.pptx"
            xml = '<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:t>{}</a:t></a:p>'
            with zipfile.ZipFile(f, "w") as archive:
                archive.writestr("ppt/presentation.xml",
                    '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<p:sldIdLst><p:sldId r:id="b"/><p:sldId r:id="a"/></p:sldIdLst></p:presentation>')
                archive.writestr("ppt/_rels/presentation.xml.rels", '<r><p Id="a" Type="slide" Target="slides/slide1.xml"/>'
                                '<p Id="b" Type="slide" Target="slides/slide2.xml"/></r>')
                archive.writestr("ppt/slides/_rels/slide2.xml.rels",
                                 '<r><p Id="n" Type="notesSlide" Target="../notesSlides/n.xml"/></r>')
                archive.writestr("ppt/notesSlides/n.xml", "<note>" + xml.format("换盘") + "</note>")
                for index in (1, 2):
                    archive.writestr(f"ppt/slides/slide{index}.xml", "<page>" + xml.format(index) + "</page>")
            self.assertEqual(extract_pptx(f)["slides"][0]["texts"], ["2", "备注 换盘"])

    def test_initial_shelf_uses_declared_capacity(self):
        from tests.fixtures.baseline_scenarios import build_synthetic_dual_line_shipping_project

        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(Path(td) / "dual"))
            self.assertEqual(hub.simulate()["dispatch"]["shelf"][0], [0, 6])
            path = hub.ws.sources_dir / "plant_detail.json"
            data = json.loads(path.read_text(encoding="utf8"))
            data["plant_detail"]["shelf"]["capacity"] = 48
            path.write_text(json.dumps(data), encoding="utf8")
            self.assertFalse(hub.verify()["ok"])
            draft = hub.propose({"unit_mm": 1.0, "rules": hub.ws.read_ir("process")["rules"],
                                 "params": {"agv": {"count": 5}}})
            hub.confirm(draft["revision"])
            self.assertEqual(hub.simulate()["dispatch"]["shelf"][0], [0, 48])
            zone = next(z for z in hub.ws.read_ir("layout")["zones"] if z["kind"] == "shelf")
            self.assertEqual(zone["capacity"], 48)
            layout = hub.ws.read_ir("layout")
            layout["line_geometry"]["shelf"]["capacity"] = -1
            from cad2sim.kernel.topology import compile_routes
            with self.assertRaisesRegex(ValueError, "空托货架容量"):
                compile_routes(layout, hub.ws.read_ir("process"), hub.ws.resolve_params("baseline"))

    def test_template_checks_use_saved_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_two_segment_project(Path(td) / "p"))
            ledger = dict(hub.ledger(), audit_bindings={"required_checks": ["Q04.route_execution", "Q06.order_balance"]})
            catalog = ToolCatalog(hub.registry)
            with patch.object(hub, "ledger", return_value=ledger):
                trace = hub.simulate()
                for args in ({}, {"run_id": trace["run_id"]}):
                    report = catalog.call_tool("run_checks", args, {"hub": hub})
                    self.assertEqual(report["status"], "ok", report)
                    self.assertEqual({r["check_id"] for r in report["data"]["checks"]},
                                     {"Q04.route_execution", "Q06.order_balance"})
            changes.add_question(hub.ws, question_id="q", target_id="s", prompt="数量")
            with self.assertRaises(ValueError):
                changes.resolve_question(hub.ws, question_id="q", answer=[])
