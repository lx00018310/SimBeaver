import tempfile
import unittest
from pathlib import Path

from cad2sim.core import changes, experiments as exp, model
from cad2sim.core.offline import page_id
from cad2sim.pipeline import Cad2SimHub
from tests.fixtures.baseline_scenarios import build_two_segment_project


class ExperimentAudit(unittest.TestCase):
    def test_strategy_roundtrip_and_partial_budget(self):
        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_two_segment_project(Path(td) / "p"))
            if not hub.current():
                hub.confirm(hub.propose()["revision"])
            base = model.saved_design(hub.ws)["revision"]
            proposal = changes.propose_change(hub, dict(
                project_id="p", tool_id="change_propose", base_revision=base, request_id="test-policy", reason="测试采纳参数",
                allowed_changes=["strategy.id", "strategy.params"],
                changes=[dict(op="set", unit="none", target="strategy", field="id", value="policy-composite"),
                         dict(op="set", unit="none", target="strategy", field="params", value={"admission_policy": "largest_first"})]))
            self.assertEqual(proposal["status"], "ok", proposal)
            changes.confirm_change_draft(hub, proposal["data"]["draft_id"])
            self.assertEqual(hub.simulate()["strategy"], "policy-composite")
            eid = exp.create_experiment(hub)["experiment_id"]
            exp.run_experiment_queue(hub, eid, max_wall_seconds=0.01)
            state = exp.load_experiment_state(hub.ws, eid)
            self.assertIn("cand-baseline", state["pending_candidates"])
            self.assertEqual(state["attempts"], {})
            self.assertEqual(state["candidates"]["cand-baseline"]["strategy_params"]["admission_policy"], "largest_first")
            self.assertEqual(changes.restore_revision(hub, base)["status"], "ok")
            self.assertFalse(hub.ws.load_manifest().get("strategy_params"))

    def test_replay_distinguishes_seed(self):
        r = dict(kind="experiment-candidate", experiment_id="e", candidate_id="c")
        ids = {page_id(dict(r, meta=dict(scenario_id=s, seed=n))) for s in "ab" for n in [1, 2]}
        self.assertEqual(len(ids), 4)
