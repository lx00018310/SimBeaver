"""Stage C (C1-C4) tests: capability catalog, declarative recipes, independent synthetic reuse, zero customer-project dependency, and rollback."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cad2sim.core import model
from cad2sim.core.roles import resolve_dual_line_roles
from cad2sim.core.spatial import detect_equipment_candidates
from cad2sim.core.validator import validate_document
from cad2sim.pipeline import Cad2SimHub
from cad2sim.quality.checks import run_checks
from cad2sim.recipes.runner import CapabilityCatalog, load_builtin_recipes, scan_for_customer_leakage
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class TestStageCReuseAndRecipes(unittest.TestCase):
    def setUp(self) -> None:
        self._old_private_root = os.environ.pop("CAD2SIM_PRIVATE_PROJECT_ROOT", None)

    def tearDown(self) -> None:
        if self._old_private_root is not None:
            os.environ["CAD2SIM_PRIVATE_PROJECT_ROOT"] = self._old_private_root

    def test_c1_c2_recipes_and_catalog_schema_and_zero_leakage(self) -> None:
        """All built-in recipes validate against recipe.schema.json and contain zero customer data."""
        recipes = load_builtin_recipes()
        self.assertIn("audit_order_handover", recipes)
        self.assertIn("compare_fleet_configs", recipes)
        for rid, rec in recipes.items():
            issues = validate_document("recipe", rec)
            self.assertEqual(issues, [], f"Recipe {rid} failed schema validation: {issues}")
            self.assertEqual(scan_for_customer_leakage(rec), [], f"Leakage found in {rid}")

        cap = CapabilityCatalog()
        caps = cap.list_capabilities(state="published")
        self.assertGreaterEqual(len(caps), 6)
        self.assertEqual(scan_for_customer_leakage(caps), [])
        self.assertGreaterEqual(len(cap.non_promoted_private_rules), 3)

        tc = ToolCatalog()
        self.assertEqual(tc.call_tool("list_recipes")["status"], "ok")
        cap_res = tc.call_tool("list_capabilities")
        self.assertEqual(cap_res["status"], "ok")
        self.assertGreaterEqual(len(cap_res["data"]["capabilities"]), 6)

    def test_c3_1_independent_synthetic_layout_1_diverter_rework_weigh(self) -> None:
        """Independent layout #1 (never tuned): renamed diverter + rework + weigher with equal-count block split."""
        entities = []
        for i in range(5):
            entities.append({"block": "BLK_ALPHA_CELL", "width": 1200.0, "height": 1000.0, "x": i * 3000.0, "y": 0.0, "layer": "EQ"})
            entities.append({"block": "BLK_BETA_CELL", "width": 1200.0, "height": 1000.0, "x": i * 3000.0, "y": 4000.0, "layer": "EQ"})
        cand = detect_equipment_candidates(entities)
        self.assertEqual(cand["group_count"], 2)
        self.assertTrue(all(g["repeat_count"] == 5 for g in cand["groups"]))
        self.assertTrue(all(g["confirmed_role"] is None for g in cand["groups"]))
        self.assertTrue(all(len(g["counter_evidence"]) > 0 for g in cand["groups"]))

        events = [
            {"t": 0.0, "object_id": "BOX-X1", "order_id": "ORD-SYN-1", "resource_id": "INFEED_A", "action": "enter"},
            {"t": 2.0, "object_id": "BOX-X1", "order_id": "ORD-SYN-1", "resource_id": "CHECK_WEIGH_1", "action": "process"},
            {"t": 5.0, "object_id": "BOX-X1", "order_id": "ORD-SYN-1", "resource_id": "DIVERTER_1", "action": "rework"},
            {"t": 8.0, "object_id": "BOX-X1", "order_id": "ORD-SYN-1", "resource_id": "CHECK_WEIGH_1", "action": "process"},
            {"t": 11.0, "object_id": "BOX-X1", "order_id": "ORD-SYN-1", "resource_id": "OUT_DOCK", "action": "exit"},
        ]
        rep = run_checks(
            {
                "events": events,
                "required_sequence": ["INFEED_A", "CHECK_WEIGH_1", "OUT_DOCK"],
                "rework": {"max_rework": 2, "reject_exit": "SCRAP_LANE"},
                "order_tail_closure": {
                    "order_boxes": 10,
                    "boxes_per_pallet": 6,
                    "delivered_pallets": 2,
                    "stranded_cases": 0,
                },
            }
        )
        by_group = {c["group"]: c["status"] for c in rep["checks"]}
        self.assertEqual(by_group["Q04"], "pass")
        self.assertEqual(by_group["Q06"], "pass")

    def test_c3_1_independent_synthetic_layout_2_warehouse_rotated_nogo_mutex(self) -> None:
        """Independent layout #2: renamed warehouse roles, rotated orientation, no-go zone, and shared mutex aisle."""
        renamed_layout = {
            "stations": [
                {"id": "DEP_WEST_1", "kind": "custom_in", "x": 1000, "y": 5000},
                {"id": "PAL_NORTH_1", "kind": "custom_out", "x": 12000, "y": 5000},
                {"id": "PAL_NORTH_2", "kind": "custom_out", "x": 12000, "y": 9000},
            ],
            "conveyors": [
                {"id": "M_WEST", "kind": "main", "start": [1000, 5000], "end": [12000, 5000], "direction": 1},
                {"id": "B_N1", "kind": "branch", "main": "M_WEST", "to_station": "PAL_NORTH_1", "start": [12000, 5000], "end": [12000, 5000]},
                {"id": "B_N2", "kind": "branch", "main": "M_WEST", "to_station": "PAL_NORTH_2", "start": [12000, 5000], "end": [12000, 9000]},
            ],
        }
        roles = resolve_dual_line_roles(
            renamed_layout,
            role_aliases={"DEP_WEST_1": "depalletizer", "PAL_NORTH_1": "palletizer", "PAL_NORTH_2": "palletizer"},
        )
        self.assertTrue(roles["valid"])
        self.assertEqual(len(roles["roles"]["palletizers"]), 2)

        # Missing port/branch layout must be rejected cleanly
        broken_layout = {
            "stations": [{"id": "PAL_ORPHAN", "kind": "palletizer", "x": 0, "y": 0}],
            "conveyors": [],
        }
        bad_roles = resolve_dual_line_roles(broken_layout)
        self.assertFalse(bad_roles["valid"])
        self.assertTrue(bad_roles["errors"])

        # Spatial clearance catches conveyor crossing PILLAR_Z1 + mutex overlap
        rep = run_checks(
            {
                "spatial_clearance": {
                    "layout": renamed_layout,
                    "vehicle_width_m": 1.0,
                    "no_go_boxes": [{"id": "PILLAR_Z1", "bbox": [6000, 4500, 7000, 5500]}],
                },
                "time_and_resource": {
                    "events": [],
                    "mutex_reservations": [
                        (10.0, 22.0, "AMR-1"),
                        (15.0, 25.0, "AMR-2"),
                    ],
                },
            }
        )
        by_group = {c["group"]: c["status"] for c in rep["checks"]}
        self.assertEqual(by_group["Q02"], "fail")
        self.assertEqual(by_group["Q05"], "fail")

    def test_c3_2_recipes_execute_in_blank_project_and_preserve_confirmed_revision(self) -> None:
        """C3.2 & C4.4: Run both built-in declarative recipes in a blank synthetic project with zero customer-project dependency."""
        with tempfile.TemporaryDirectory(prefix="cad2sim_c32_") as tmp:
            proj_dir = build_two_segment_project(Path(tmp) / "syn_blank")
            hub = Cad2SimHub(proj_dir)
            rev_before = model.saved_design(hub.ws).get("revision")
            self.assertIsNotNone(rev_before)

            tc = ToolCatalog()
            ctx = {"hub": hub}

            # 1) compare_fleet_configs runs two trials without mutating confirmed_revision
            cmp_res = tc.call_tool(
                "run_recipe",
                {
                    "recipe_id": "compare_fleet_configs",
                    "params": {
                        "baseline_overrides": {"agv_count": 2},
                        "candidate_overrides": {"agv_count": 4},
                    },
                },
                ctx,
            )
            self.assertEqual(cmp_res["status"], "ok")
            self.assertEqual(cmp_res["data"]["executed_steps"], 3)
            self.assertEqual(model.saved_design(hub.ws).get("revision"), rev_before)

            # 2) audit_order_handover on missing run fails explicitly with step attribution
            missing_run_res = tc.call_tool(
                "run_recipe",
                {
                    "recipe_id": "audit_order_handover",
                    "params": {"order_id": "ORD-01", "required_sequence": ["扫码", "称重"]},
                },
                ctx,
            )
            self.assertEqual(missing_run_res["status"], "failed")
            self.assertEqual(missing_run_res["data"]["failed_step"]["step_id"], "fetch_order_events")
            self.assertEqual(missing_run_res["data"]["failed_step"]["tool_id"], "get_events")

            # 3) An unrelated order and user-supplied counts cannot prove pallet delivery.
            sim_res = tc.call_tool("run_simulation", {"engine_id": "engine-native"}, ctx)
            self.assertEqual(sim_res["status"], "ok")
            rid = sim_res["run_id"]
            audit_res = tc.call_tool(
                "run_recipe",
                {
                    "recipe_id": "audit_order_handover",
                    "params": {
                        "run_id": rid,
                        "order_id": "ORD-01",
                        "required_sequence": ["扫码", "称重"],
                        "order_boxes": 10,
                        "boxes_per_pallet": 6,
                        "delivered_pallets": 2,
                        "stranded_cases": 0,
                    },
                },
                ctx,
            )
            self.assertEqual(audit_res["status"], "needs_input")
            checks = audit_res["data"]["steps"]["run_order_checks"]["data"]["checks"]
            self.assertEqual([r["status"] for r in checks], ["unverified", "unverified"])
            self.assertEqual(audit_res["data"]["executed_steps"], 3)

    def test_c3_4_capability_promotion_duplicate_rejection_leak_block_and_rollback(self) -> None:
        """C3.4: Duplicate ID@version overwrite rejected, customer leak blocked, deprecate/rollback preserves old version."""
        cap = CapabilityCatalog()
        with self.assertRaises(ValueError):
            cap.register_candidate(
                {
                    "capability_id": "audit_order_handover",
                    "version": "1.0.0",
                    "name_zh": "冲突重复项",
                    "kind": "recipe",
                    "fixtures": ["f1"],
                }
            )

        with self.assertRaises(ValueError):
            cap.register_candidate(
                {
                    "capability_id": "bad_leaked_rule",
                    "version": "0.1.0",
                    "name_zh": "客户专用规则",
                    "kind": "check",
                    "fixtures": ["f1"],
                }
            )

        cap.register_candidate(
            {
                "capability_id": "audit_order_handover",
                "version": "1.1.0",
                "name_zh": "订单全过程复核 v1.1",
                "kind": "recipe",
                "fixtures": ["audit_v11_fixture"],
                "verification": dict(positive=True, negative=True, missing_evidence=True,
                                     recovery=True, dependencies=True, independent=True),
                "review": "fixture-only",
            }
        )
        with self.assertRaises(ValueError):
            cap.promote("audit_order_handover", "1.1.0", "published")
        cap.promote("audit_order_handover", "1.1.0", "verified")
        self.assertEqual(cap.get("audit_order_handover")["version"], "1.0.0")
        promoted = cap.promote("audit_order_handover", "1.1.0", "published")
        self.assertEqual(promoted["state"], "published")
        self.assertEqual(cap.get("audit_order_handover")["version"], "1.1.0")
        self.assertEqual(cap.get("audit_order_handover", version="1.0.0")["version"], "1.0.0")

        rb = cap.deprecate_and_rollback("audit_order_handover", "1.1.0")
        self.assertEqual(rb["deprecated"], "audit_order_handover@1.1.0")
        self.assertEqual(rb["active_fallback"], "audit_order_handover@1.0.0")
        self.assertEqual(cap.get("audit_order_handover")["version"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
