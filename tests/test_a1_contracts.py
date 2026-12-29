"""A1 contract & schema executability tests (positive + negative assertions)."""

from __future__ import annotations

import copy
import unittest

from cad2sim.core.validator import validate_document
from scripts.check_contracts import (
    run_contract_checks,
    sample_edit_station_time_change,
    sample_experiment,
    sample_plugin_manifest,
    sample_query_conveyors_tool,
    sample_recipe,
)


class TestA1Contracts(unittest.TestCase):
    def test_a1_all_schemas_and_standards_clean(self) -> None:
        report = run_contract_checks()
        self.assertTrue(report["ok"], f"Contract check failed: {report['errors']}")
        self.assertEqual(len(report["schemas"]), 14)
        self.assertIn("exchange", report["schemas"])
        self.assertIn("experiment", report["schemas"])
        self.assertIn("process_template", report["schemas"])

    def test_a1_experiment_contract_positive_and_negative(self) -> None:
        good = sample_experiment()
        self.assertEqual(validate_document("experiment", good), [])

        # Missing objectives rejected
        bad_obj = copy.deepcopy(good)
        bad_obj["objectives"] = []
        self.assertTrue(validate_document("experiment", bad_obj))

        # Invalid experiment_id (traversal) rejected
        bad_id = copy.deepcopy(good)
        bad_id["experiment_id"] = "../evil"
        self.assertTrue(validate_document("experiment", bad_id))

        # Unbounded max_candidates rejected
        bad_budget = copy.deepcopy(good)
        bad_budget["budget"]["max_candidates"] = 99999
        self.assertTrue(validate_document("experiment", bad_budget))

    def test_a1_query_conveyors_tool_positive_and_negative(self) -> None:
        good = sample_query_conveyors_tool()
        self.assertEqual(validate_document("tool", good), [])

        # Invalid tool_id (uppercase/spaces)
        bad_id = copy.deepcopy(good)
        bad_id["tool_id"] = "Query Conveyors"
        self.assertTrue(validate_document("tool", bad_id))

        # Invalid side_effect
        bad_side = copy.deepcopy(good)
        bad_side["side_effect"] = "mutate_everything"
        self.assertTrue(validate_document("tool", bad_side))

    def test_a1_change_propose_positive_and_negative(self) -> None:
        good = sample_edit_station_time_change()
        self.assertEqual(validate_document("change", good), [])

        # Missing unit on 'set' operation must be rejected
        no_unit = copy.deepcopy(good)
        del no_unit["changes"][0]["unit"]
        self.assertTrue(validate_document("change", no_unit))

        # Unknown op must be rejected
        bad_op = copy.deepcopy(good)
        bad_op["changes"][0]["op"] = "overwrite_all"
        self.assertTrue(validate_document("change", bad_op))

        # Missing base_revision must be rejected
        no_rev = copy.deepcopy(good)
        del no_rev["base_revision"]
        self.assertTrue(validate_document("change", no_rev))

        # Bad project_id (path traversal attempt) must be rejected
        bad_proj = copy.deepcopy(good)
        bad_proj["project_id"] = "../other-project"
        self.assertTrue(validate_document("change", bad_proj))

        # Empty changes list must be rejected
        empty_changes = copy.deepcopy(good)
        empty_changes["changes"] = []
        self.assertTrue(validate_document("change", empty_changes))

    def test_a1_plugin_manifest_positive_and_negative(self) -> None:
        good = sample_plugin_manifest()
        self.assertEqual(validate_document("plugin", good), [])

        # Incomplete manifest (missing entrypoint)
        incomplete = copy.deepcopy(good)
        del incomplete["entrypoint"]
        self.assertTrue(validate_document("plugin", incomplete))

        # Bad entrypoint format (no colon)
        bad_ep = copy.deepcopy(good)
        bad_ep["entrypoint"] = "cad2sim.plugins.fake"
        self.assertTrue(validate_document("plugin", bad_ep))

        # Bad SemVer version
        bad_ver = copy.deepcopy(good)
        bad_ver["version"] = "v1"
        self.assertTrue(validate_document("plugin", bad_ver))

    def test_a1_check_and_run_and_recipe_contracts(self) -> None:
        check_ok = {
            "check_id": "Q04.required_sequence",
            "version": "1.0.0",
            "group": "Q04",
            "status": "fail",
            "severity": "blocker",
            "applicable_scope": "run:r01",
            "required_evidence": ["box_events", "confirmed_process"],
            "expected": ["扫码", "称重", "sink"],
            "actual": ["扫码", "sink"],
            "violation_count": 10,
            "first_violation": {"load_id": "box-1", "missing": ["称重"]},
        }
        self.assertEqual(validate_document("check", check_ok), [])

        bad_check = copy.deepcopy(check_ok)
        bad_check["status"] = "maybe_ok"
        self.assertTrue(validate_document("check", bad_check))

        run_ok = {
            "run_id": "run-20261225-001",
            "project_id": "line-a",
            "model_revision": "r12",
            "engine": "cad2sim-native",
            "engine_version": "2.2.0",
            "strategy": "fifo-default",
            "profile": "baseline",
            "seed": 1,
            "duration_s": 42.5,
            "input_digest": "abcdef1234567890",
            "status": "ok",
            "created_at": "2026-12-25T11:30:00+08:00",
        }
        self.assertEqual(validate_document("run", run_ok), [])

        recipe_ok = sample_recipe()
        self.assertEqual(validate_document("recipe", recipe_ok), [])

        # Unbounded iterations in recipe must be rejected
        bad_recipe = copy.deepcopy(recipe_ok)
        bad_recipe["max_iterations"] = 9999
        self.assertTrue(validate_document("recipe", bad_recipe))


if __name__ == "__main__":
    unittest.main()
