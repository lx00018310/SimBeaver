"""Integration regressions at the experiment, template and tool boundaries."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cad2sim.core import experiments as exp
from cad2sim.core.design import Design
from cad2sim.core.process_compiler import compile_process
from cad2sim.core.process_templates import normalize_patch_value, load_process_template
from cad2sim.kernel.optimization import aggregate_candidate_summary
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class MergeReview(TestCase):
    def project(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Cad2SimHub(build_two_segment_project(Path(tmp.name) / "工况 合并"))

    def test_drawing_and_dispatch_catalog(self):
        cat = ToolCatalog()
        hub = self.project()
        desc = cat.describe_tool("run_experiment")
        self.assertIn("retry_candidate_ids", desc["input_schema"]["properties"])
        self.assertEqual(cat.list_tools_grouped()["total"], 86)
        hub.ws.invalidate()
        result = cat.call_tool("inspect_drawing", {}, {"hub": hub})
        self.assertNotEqual(result["status"], "ok")
        options = Design(unit_mm=1, unit_override_reason="核对尺寸", road_snap_mm=0).checked()
        self.assertEqual(options["road_snap_mm"], 0)
        with self.assertRaises(ValueError):
            Design(road_snap_mm=-1)
        with self.assertRaises(ValueError):
            load_process_template("../continuous_conveyor")

    def test_dispatch_station_roles(self):
        from cad2sim.core.process_templates import diagnose_layout_requirements

        layout = {"stations": [{"kind": "asrs_supply"}, {"kind": "loading_dock"}]}
        requirements = {"required_roles": ["loading_bay", "source_station"]}
        self.assertTrue(diagnose_layout_requirements(requirements, layout)["ready"])
        layout["stations"].pop()
        self.assertEqual(diagnose_layout_requirements(requirements, layout)["missing_roles"], ["loading_bay"])

    def test_template_questions_gate_and_multi_turn_run(self):
        hub = self.project()
        args = dict(template_id="continuous_conveyor")
        pending = compile_process(hub, args)
        self.assertFalse(hub.ws.read_ir("draft")["ready"])
        with self.assertRaises(ValueError):
            hub.confirm(pending["revision"])
        compile_process(hub, dict(args, question_answers={"conv_speed": 1.0, "conv_item_pitch": 0.5}))
        done = compile_process(hub, dict(args, question_answers={"conv_target_boxes": 40, "conv_shift_hours": 8}))
        self.assertTrue(done["ready"], done["questions"])
        self.assertFalse(hub.ledger()["requirements"])
        hub.confirm(done["revision"])
        self.assertTrue(hub.verify()["ok"])
        self.assertEqual(hub.simulate()["kpis"]["delivered_boxes"], 40)
        for target, unit in [("shift_hours", "m/s"), ("agv.count", "s"), ("physical.item_pitch_m", "km")]:
            with self.assertRaises(ValueError):
                normalize_patch_value("params." + target, 4, unit)
        with self.assertRaises(ValueError):
            compile_process(hub, dict(args, question_answers={"does_not_exist": 2}))

    def test_frozen_profile_isolation_and_snapshot_corruption(self):
        hub = self.project()
        ws = hub.ws
        ws.save_profile("short", {"shift_hours": 0.05})
        scenarios = [{"scenario_id": p, "profile": p} for p in ("short", "baseline")]
        with self.assertRaises(exp.ExperimentError):
            exp.create_experiment(hub, name="dup", scenarios=scenarios * 2)
        eid = exp.create_experiment(hub, name="separate", scenarios=scenarios)["experiment_id"]
        spec = exp.load_experiment_spec(ws, eid)
        snap = exp.load_snapshot(ws, eid, spec["snapshot_digest"])
        self.assertEqual(snap["effective_params"]["shift_hours"], 0.05)
        original = ws.read_ir("params")["shift_hours"]
        self.assertNotEqual(original, 0.05)
        params = exp._prepare_candidate_inputs(snap, spec, {}, "baseline", 1)[2]
        self.assertEqual(params["shift_hours"], original)
        snap["base_params"]["shift_hours"] = 999
        ws.write_json(exp.experiment_dir(ws, eid) / "snapshots" / (spec["snapshot_digest"] + ".json"), snap)
        with self.assertRaisesRegex(exp.ExperimentError, "摘要"):
            exp.load_snapshot(ws, eid, spec["snapshot_digest"])

    def test_integrity_archive_and_mismatched_seed_exclusion(self):
        hub = self.project()
        ws = hub.ws
        eid = exp.create_experiment(hub, name="evidence", seeds=[13])["experiment_id"]
        spec = exp.load_experiment_spec(ws, eid)
        snap = exp.load_snapshot(ws, eid, spec["snapshot_digest"])
        state = exp.load_experiment_state(ws, eid)
        cand = state["candidates"]["cand-baseline"]
        outcome = exp.execute_single_attempt_pure(hub, spec, snap, cand, cand["scenarios"][0], 13)
        state = exp.commit_attempt_result(ws, eid, *outcome)
        att = outcome[0]
        self.assertEqual(att["status"], "ok", att["error"])
        directory = exp.experiment_dir(ws, eid)
        tr, audit, diag = exp.verify_attempt_files(ws, directory, att)
        tr["snapshot"]["params"]["shift_hours"] = 999
        path = directory / "candidates" / "attempts" / (att["attempt_id"] + ".trace.json")
        ws.write_json(path, tr)
        with self.assertRaisesRegex(ValueError, "摘要"):
            exp.verify_attempt_files(ws, directory, att)
        spec["seeds"] = [13, 14]
        summary = aggregate_candidate_summary(spec, state, "cand-baseline")
        self.assertNotEqual(summary["physically_valid"], "pass")
        exp.archive_experiment(hub, eid)
        for call in [exp.pause_experiment, exp.resume_experiment, exp.run_experiment_queue]:
            with self.assertRaises(exp.ExperimentError):
                call(hub, eid)
        self.assertEqual(exp.load_experiment_state(ws, eid)["status"], "archived")

    def test_delivery_ledger_failure_and_script_refusal(self):
        from unittest.mock import patch

        hub = self.project()
        ws = hub.ws
        staged = ws.cache_dir / "stage.html"
        staged.write_text("old", encoding="utf8")
        ws.publish_html(staged, "html-bundle")
        staged.write_text("new", encoding="utf8")
        with patch.object(ws, "write_json", side_effect=OSError("ledger failed")):
            with self.assertRaises(OSError):
                ws.publish_html(staged, "html-bundle")
        self.assertEqual((ws.root / "cad2sim_offline.html").read_text("utf8"), "old")
        with patch("subprocess.run") as run:
            result = ToolCatalog().call_tool("create_strategy_extension", {
                "strategy_id": "demo-guard", "name": "test",
                "proposal": {k: "test" for k in ("problem", "hypothesis", "tunable_hooks",
                             "expected_change", "failure_risk", "test_scenarios")},
                "policies": {}, "approved_by_user": True, "execution_policy": "approved_local_sandbox",
                "sandbox_script": "print(1)",
            }, {"hub": hub})
            self.assertNotEqual(result["status"], "ok")
            run.assert_not_called()

    def test_legacy_resume_and_unauthorized_hooks_fail_closed(self):
        hub = self.project()
        ws = hub.ws
        eid = exp.create_experiment(hub, name="locked", allowed_changes={
            "layer_a_strategy": {"hooks": ["admission"], "allow_batch_rebalance": False},
        })["experiment_id"]
        spec = exp.load_experiment_spec(ws, eid)
        snap = exp.load_snapshot(ws, eid, spec["snapshot_digest"])
        accepted, reason, _ = exp.validate_candidate_proposal(hub, spec, snap, {
            "layer": "A_strategy", "strategy": "policy-composite",
            "strategy_params": {"lane_release_policy": "first_pallet_ready"},
        })
        self.assertFalse(accepted)
        self.assertIn("未授权", reason)
        root = exp.experiment_dir(ws, eid)
        path = root / "comparison.json"
        response = ToolCatalog().call_tool("compare_experiment", {"experiment_id": eid}, {"hub": hub})
        self.assertEqual(response["status"], "ok", response)
        self.assertFalse(path.exists())
        before = exp.load_experiment_state(ws, eid)
        with self.assertRaisesRegex(exp.ExperimentError, "旧版"):
            exp.require_current_engine({})
        self.assertEqual(before, exp.load_experiment_state(ws, eid))

    def test_dual_line_template_rejects_fictitious_slots_then_runs(self):
        from tests.fixtures.baseline_scenarios import build_synthetic_dual_line_shipping_project

        with TemporaryDirectory() as tmp:
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(Path(tmp) / "dual"))
            params = hub.ws.read_ir("params")
            zones = hub.ws.read_ir("layout")["zones"]
            slots = next(z["capacity"] for z in zones if z["kind"] == "wip_buffer")
            answers = {
                "dl_fleet_split": params["agv"]["count"], "dl_wip_slots": slots + 1,
                "dl_return_dispatch": True, "dl_truck_schedule": params["demand"]["orders"],
            }
            args = {"template_id": "dual_line_zero_pick", "question_answers": answers}
            self.assertFalse(compile_process(hub, args)["ready"])
            args["question_answers"] = {"dl_wip_slots": slots}
            result = compile_process(hub, args)
            self.assertTrue(result["ready"], result["questions"])
            hub.confirm(result["revision"])
            self.assertTrue(hub.verify()["ok"])
            self.assertTrue(hub.simulate()["kpis"]["conservation_ok"])

    def test_timeout_even_with_one_worker(self):
        hub = self.project()
        eid = exp.create_experiment(hub, name="timeout", budget={"per_attempt_timeout_s": 0.0001})["experiment_id"]
        exp.run_experiment_queue(hub, eid)
        state = exp.load_experiment_state(hub.ws, eid)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(next(iter(state["attempts"].values()))["status"], "timeout")
        self.assertNotIn("runner_pid", state)
