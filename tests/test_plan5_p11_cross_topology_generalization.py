"""PLAN-5 Batch 6 (P11) Cross-Topology Generalization Tests:
Verifies that the exact same experiment, diagnosis, layered optimization, comparison, offline HTML delivery,
adoption, formal verification, reproduction, and rollback pipeline works cleanly on a SECOND completely different
topology (`conveyor` two-segment flow), with zero dependence on dual-line shipping column names, fleets, or hardcoding.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import experiments as exp
from cad2sim.core import model
from cad2sim.kernel.optimization import compare_experiment, optimize_experiment
from cad2sim.core.offline import unpack
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project

ROOT = Path(__file__).resolve().parents[1]


class TestPlan5P11CrossTopologyGeneralization(unittest.TestCase):
    def test_p11_conveyor_topology_full_experiment_optimize_compare_deliver_and_adopt(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "conveyor_p11_topo"
            hub = Cad2SimHub(build_two_segment_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            orig_rev = model.saved_design(hub.ws)["revision"]

            # 1. Run formal baseline + independent diagnose_run
            base_run = hub.simulate("baseline", "fifo-default")
            hub.deliver("html-bundle", run_id=base_run["run_id"])
            main_html_before = (root / "cad2sim_offline.html").read_bytes()

            diag = cat.call_tool("diagnose_run", {"run_id": base_run["run_id"]}, ctx)
            self.assertEqual(diag["status"], "ok")
            self.assertGreater(diag["data"]["metrics"]["system_clear_s"]["value"], 0)

            # 2. Freeze experiment on conveyor topology (Layer A + authorized Layer B conveyor_speed_mps)
            created = cat.call_tool(
                "create_experiment",
                {
                    "name": "第二拓扑（连续输送）通用化实验",
                    "baseline_strategy": "fifo-default",
                    "goal_constraints": [
                        {"metric_id": "in_shift_handover_boxes", "op": ">=", "value": 1, "unit": "boxes"},
                    ],
                    "allowed_changes": {
                        "layer_a_strategy": {"hooks": ["admission", "lane_release"]},
                        "layer_b_resources": {
                            "enabled": True,
                            "fields": [
                                {
                                    "field": "params.physical.conveyor_speed_mps",
                                    "value_type": "number",
                                    "min": 1.0,
                                    "max": 2.0,
                                    "step": 0.5,
                                    "unit": "m/s",
                                }
                            ],
                        },
                    },
                    "budget": {"max_candidates": 10, "max_solves": 20, "max_wall_seconds": 120.0},
                },
                ctx,
            )
            self.assertEqual(created["status"], "ok", created.get("summary"))
            eid = created["data"]["experiment_id"]

            # 3. Explicitly propose an unsupported hook counterexample (lane_release on conveyor)
            # AND an applicable policy (admission=largest_first)
            prop = cat.call_tool(
                "propose_candidates",
                {
                    "experiment_id": eid,
                    "proposals": [
                        {
                            "layer": "A_strategy",
                            "strategy": "policy-composite",
                            "strategy_params": {"lane_release_policy": "first_pallet_ready"},
                            "hypothesis": "反例：连续输送拓扑不支持 lane_release 钩子",
                        }
                    ],
                },
                ctx,
            )
            self.assertEqual(prop["status"], "ok")
            unsup_cid = prop["data"]["accepted"][0]["candidate_id"]
            cat.call_tool("run_experiment", {"experiment_id": eid, "candidate_ids": [unsup_cid]}, ctx)
            st_after_unsup = exp.load_experiment_state(hub.ws, eid)
            self.assertEqual(st_after_unsup["candidates"][unsup_cid]["status"], "unsupported")

            # 4. Run full layered automatic optimizer (Layer A admission + Layer B conveyor speed!)
            opt = cat.call_tool("optimize_experiment", {"experiment_id": eid, "max_rounds": 4}, ctx)
            self.assertEqual(opt["status"], "ok", opt.get("summary"))
            cmp = opt["data"]["comparison"]

            # Verify unsupported candidate is excluded from rankings & Pareto, while Layer A & B valid candidates exist
            excluded_ids = {x["candidate_id"] for x in cmp["excluded_candidates"]}
            self.assertIn(unsup_cid, excluded_ids)
            self.assertGreaterEqual(cmp["layer_a_report"]["valid"], 2)
            self.assertGreaterEqual(cmp["layer_b_report"]["valid"], 1)
            self.assertTrue(cmp["recommendations"]["recommended"]["available"])
            rec_cid = cmp["recommendations"]["recommended"]["candidate_id"]

            # 5. Deliver offline compare HTML to root (preserve main page bytes)
            deliv = cat.call_tool("deliver_experiment", {"experiment_id": eid}, ctx)
            self.assertEqual(deliv["status"], "ok", deliv.get("summary"))
            self.assertEqual(Path(deliv["data"]["html_path"]), root / "cad2sim_offline.html")
            self.assertEqual(unpack((root / "cad2sim_offline.html").read_bytes(), hub.ws.load_deliveries()["cad2sim_offline.html"])["html-bundle"][1], main_html_before)

            # 6. Reproduce & Adopt fastest Layer B candidate -> Confirm -> Formal run -> Verify parity -> Rollback
            b_cands = [c for c in cmp["layer_b_report"]["candidates"] if c["physically_valid"] == "pass"]
            self.assertTrue(b_cands)
            b_cid = b_cands[0]["candidate_id"]

            repro = cat.call_tool("reproduce_candidate", {"experiment_id": eid, "candidate_id": b_cid, "execute": True}, ctx)
            self.assertEqual(repro["status"], "ok")
            self.assertTrue(repro["data"]["live_verification"]["exact_digest_match"])

            adopt = cat.call_tool("propose_adoption", {"experiment_id": eid, "candidate_id": b_cid}, ctx)
            self.assertEqual(adopt["status"], "ok", adopt.get("summary"))
            conf = cat.call_tool("confirm_change", {"draft_id": adopt["data"]["draft_id"]}, ctx)
            self.assertEqual(conf["status"], "ok", conf.get("summary"))

            formal_new = hub.simulate("baseline", hub.ws.load_manifest().get("strategy"))
            parity = exp.verify_adopted_run(hub, eid, b_cid, formal_new["run_id"])
            self.assertTrue(parity["ok"], parity)

            rb = cat.call_tool("restore_revision", {"target_revision": orig_rev}, ctx)
            self.assertEqual(rb["status"], "ok", rb.get("summary"))


if __name__ == "__main__":
    unittest.main()
