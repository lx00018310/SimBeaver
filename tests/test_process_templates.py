"""Tests for PLAN-6 Track C: Process rule templates, mixin composition, structured patches,
ledger generation, layout role diagnostics, legacy parse_clause compatibility, and sanitization gates.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import changes
from cad2sim.core.process_compiler import compile_process, parse_clause
from cad2sim.core.process_templates import (
    TEMPLATES_DIR,
    compose_templates,
    diagnose_layout_requirements,
    list_process_templates,
    load_process_template,
    normalize_patch_value,
)
from cad2sim.core.validator import validate_document
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project

EXPECTED_BASE_TEMPLATES = {
    "continuous_conveyor",
    "palletizing_agv",
    "dual_line_zero_pick",
    "multi_line_exchange",
}
EXPECTED_MIXIN_TEMPLATES = {
    "amr_charging",
    "tail_pallet_policy",
    "shift_cutoff",
    "rework_loop",
}

FORBIDDEN_TERMS = (
    "CUSTOMER_PRIVATE_PLANT",
    "FACTORY_HARDCODED_ID",
    "client_private_project",
    "华为",
    "富士康",
    "宁德时代",
    "比亚迪",
    "伊利",
    "蒙牛",
    "海尔",
    "美的",
    "格力",
    "顺丰",
    "京东",
)


class TestProcessTemplates(unittest.TestCase):
    def test_01_all_8_bundled_templates_pass_schema_and_four_piece_contract(self) -> None:
        all_items = list_process_templates()
        base_ids = {t["template_id"] for t in all_items if t["kind"] == "base"}
        mixin_ids = {t["template_id"] for t in all_items if t["kind"] == "mixin"}
        self.assertEqual(base_ids, EXPECTED_BASE_TEMPLATES)
        self.assertEqual(mixin_ids, EXPECTED_MIXIN_TEMPLATES)

        for tid in sorted(EXPECTED_BASE_TEMPLATES | EXPECTED_MIXIN_TEMPLATES):
            tpl = load_process_template(tid)
            issues = validate_document("process_template", tpl)
            self.assertEqual(issues, [], f"{tid} schema issues: {issues}")
            self.assertEqual(tpl["defaults"]["source"], "template_default")
            self.assertTrue(len(tpl["required_questions"]) >= 2, tid)
            self.assertIn("required_roles", tpl["layout_requirements"])
            self.assertIn("check_groups", tpl["audit_bindings"])
            from cad2sim.quality.checks import list_checks
            self.assertLessEqual(set(tpl["audit_bindings"].get("required_checks", [])),
                                 {row["check_id"] for row in list_checks()})

    def test_02_sanitization_gate_zero_customer_names_or_factory_coordinates(self) -> None:
        for path in sorted(TEMPLATES_DIR.glob("*.json")):
            raw = path.read_text(encoding="utf-8")
            for term in FORBIDDEN_TERMS:
                self.assertNotIn(term, raw, f"Template {path.name} contains forbidden term: {term}")
            # Must not contain hardcoded millimeter factory coordinates like [12345.0, 67890.0]
            self.assertIsNone(
                re.search(r"\[\s*-?\d{4,}(?:\.\d+)?\s*,\s*-?\d{4,}(?:\.\d+)?\s*\]", raw),
                f"Template {path.name} appears to contain hardcoded factory coordinates",
            )

    def test_03_compose_base_plus_mixins_and_conflict_interception(self) -> None:
        composed = compose_templates(
            "dual_line_zero_pick",
            ["amr_charging", "tail_pallet_policy", "shift_cutoff"],
        )
        self.assertEqual(composed["template_id"], "dual_line_zero_pick")
        self.assertEqual(composed["mixins"], ["amr_charging", "tail_pallet_policy", "shift_cutoff"])
        self.assertIn("charging_station", composed["layout_requirements"]["required_roles"])
        self.assertIn("audit_exchange", composed["audit_bindings"]["extra_auditors"])
        self.assertEqual(composed["defaults"]["params"]["battery"]["low_soc_pct"], 25.0)
        self.assertEqual(composed["defaults"]["rules"]["tail_pallet_policy"], "seal_and_handover")

        # Incompatible mode rejected (amr_charging cannot stack onto continuous_conveyor)
        with self.assertRaisesRegex(ValueError, "不兼容"):
            compose_templates("continuous_conveyor", ["amr_charging"])

        # Duplicate mixin rejected
        with self.assertRaisesRegex(ValueError, "重复叠加"):
            compose_templates("dual_line_zero_pick", ["shift_cutoff", "shift_cutoff"])

        # Cross-mixin leaf conflict rejected deterministically
        base_tpl = load_process_template("palletizing_agv")
        m1 = load_process_template("tail_pallet_policy")
        m2 = json.loads(json.dumps(m1))
        m2["template_id"] = "tail_pallet_alt"
        m2["defaults"]["rules"]["tail_pallet_policy"] = "hold_in_wip"
        with self.assertRaisesRegex(ValueError, "积木规则冲突"):
            compose_templates(
                "palletizing_agv",
                ["tail_pallet_policy", "tail_pallet_alt"],
                extra_templates={"palletizing_agv": base_tpl, "tail_pallet_policy": m1, "tail_pallet_alt": m2},
            )

        # Explicit conflicts_with rejected
        m3 = load_process_template("shift_cutoff")
        m3["conflicts_with"] = ["tail_pallet_policy"]
        with self.assertRaisesRegex(ValueError, "工艺模板冲突"):
            compose_templates(
                "palletizing_agv",
                ["tail_pallet_policy", "shift_cutoff"],
                extra_templates={"palletizing_agv": base_tpl, "tail_pallet_policy": m1, "shift_cutoff": m3},
            )

    def test_04_unit_normalization_and_legacy_parse_clause_compatibility(self) -> None:
        self.assertAlmostEqual(normalize_patch_value("params.physical.conveyor_speed_mps", 60, "m/min"), 1.0)
        self.assertAlmostEqual(normalize_patch_value("params.physical.item_pitch_m", 500, "mm"), 0.5)
        self.assertAlmostEqual(normalize_patch_value("params.shift_hours", 120, "分钟"), 2.0)
        self.assertAlmostEqual(normalize_patch_value("params.rework.defect_rate", 3.5, "%"), 0.035)
        self.assertAlmostEqual(normalize_patch_value("params.battery.low_soc_pct", 20, "%"), 20.0)

        # Legacy Chinese clauses remain 100% backward compatible
        self.assertEqual(parse_clause("连续输送"), ("mode", "conveyor"))
        self.assertEqual(parse_clause("输送速度60米/分钟"), ("physical.conveyor_speed_mps", 1.0))
        self.assertEqual(parse_clause("箱距500毫米"), ("physical.item_pitch_m", 0.5))
        self.assertEqual(parse_clause("运行60分钟"), ("shift_hours", 1.0))
        self.assertEqual(parse_clause("第1段后扫码2秒"), ("operation", {"name": "扫码", "after": 1, "seconds": 2.0}))
        with self.assertRaises(ValueError):
            parse_clause("随便说说没有数值的句子")

    def test_05_compile_process_template_ledger_and_patch_conflict_interception(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "proj-tpl")
            hub = Cad2SimHub(proj)

            # 1. Conflicting clauses_patch on same target_path must be intercepted
            with self.assertRaisesRegex(ValueError, "参数补丁冲突"):
                compile_process(
                    hub,
                    {
                        "template_id": "continuous_conveyor",
                        "clauses_patch": [
                            {"target_path": "params.physical.conveyor_speed_mps", "value": 60, "unit": "m/min"},
                            {"target_path": "params.physical.conveyor_speed_mps", "value": 1.5, "unit": "m/s"},
                        ],
                    },
                )

            # 2. Apply dual_line_zero_pick + amr_charging + shift_cutoff (non-conveyor mode!)
            res = compile_process(
                hub,
                {
                    "template_id": "dual_line_zero_pick",
                    "mixins": ["amr_charging", "shift_cutoff"],
                    "clauses_patch": [
                        {
                            "target_path": "params.agv.count",
                            "value": 12,
                            "source_quote": "现场共配置12台AMR",
                            "confidence": 0.95,
                        },
                        {
                            "target_path": "params.battery.low_soc_pct",
                            "value": 20,
                            "unit": "%",
                            "source_quote": "电量低于20%强制回桩",
                            "confidence": 0.9,
                        },
                    ],
                },
            )
            self.assertEqual(res["template_id"], "dual_line_zero_pick")
            self.assertEqual(res["design_mode"], "palletizing")
            self.assertFalse(res["ready"])  # Still has unanswered blocking questions
            self.assertGreater(len(res["blocking_questions"]), 0)
            self.assertGreater(len(res["defaultable_questions"]), 0)

            # Answered questions should be in resolved_questions
            resolved_ids = {q["question_id"] for q in res["resolved_questions"]}
            self.assertIn("dl_fleet_split", resolved_ids)
            self.assertIn("chg_low_soc", resolved_ids)

            # Unanswered required_questions must be persisted to .cad2sim/history/requirements.json
            reqs = changes.list_requirements(hub.ws)
            req_by_id = {r["req_id"]: r for r in reqs}
            self.assertIn("tplq-dl_wip_slots", req_by_id)
            self.assertEqual(req_by_id["tplq-dl_wip_slots"]["status"], "pending_confirmation")
            self.assertIn("阻断确认项", req_by_id["tplq-dl_wip_slots"]["reason"])
            self.assertIn("tplq-dl_return_dispatch", req_by_id)
            self.assertIn("行业默认值", req_by_id["tplq-dl_return_dispatch"]["reason"])

            # Layout diagnostics should flag missing dual_line / charging roles on a simple conveyor layout
            diag = res["layout_diagnostics"]
            self.assertFalse(diag["ready"])
            self.assertIn("charging_station", diag["missing_roles"])
            self.assertIn("loading_bay", diag["missing_roles"])

    def test_06_tool_catalog_surface_end_to_end(self) -> None:
        cat = ToolCatalog()
        listed = cat.call_tool("list_process_templates", {"kind": "base"})
        self.assertEqual(listed["status"], "ok")
        self.assertEqual(len(listed["data"]["templates"]), 4)

        described = cat.call_tool("describe_process_template", {"template_id": "rework_loop"})
        self.assertEqual(described["status"], "ok")
        self.assertEqual(described["data"]["template"]["kind"], "mixin")

        unknown = cat.call_tool("describe_process_template", {"template_id": "nonexistent_tpl"})
        self.assertEqual(unknown["status"], "unsupported")

        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "proj-tool")
            hub = Cad2SimHub(proj)
            applied = cat.call_tool(
                "apply_process_template",
                {
                    "template_id": "continuous_conveyor",
                    "mixins": ["shift_cutoff"],
                    "clauses_patch": [
                        {"target_path": "params.physical.conveyor_speed_mps", "value": 60, "unit": "m/min"},
                        {"target_path": "params.physical.item_pitch_m", "value": 500, "unit": "mm"},
                        {"target_path": "params.demand.target_pick_boxes", "value": 50},
                        {"target_path": "rules.cutoff_mode", "value": "drain_all_orders"},
                    ],
                },
                ctx={"hub": hub},
            )
            self.assertEqual(applied["status"], "ok")
            self.assertEqual(len(applied["data"]["blocking_questions"]), 0)
            self.assertTrue(applied["data"]["layout_diagnostics"]["ready"])


if __name__ == "__main__":
    unittest.main()
