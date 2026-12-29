"""PLAN-5 P2 & P3 tests: frozen experiment isolation, baseline parity, provenance, stale detection, independent diagnosis & anti-tampering audit."""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from cad2sim.core import changes, experiments, model
from cad2sim.pipeline import Cad2SimHub
from cad2sim.quality.experiments import (
    audit_experiment_run,
    diagnose_trace,
    union_interval_seconds,
)
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import (
    build_synthetic_dual_line_shipping_project,
    build_two_segment_project,
)


def _dir_snapshot_digests(root: Path, rel_paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in rel_paths:
        p = root / rel
        if p.is_file():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            out[rel] = "<missing>"
    return out


class TestPlan5P2P3ExperimentsAndDiagnosis(unittest.TestCase):
    def test_p2_baseline_parity_isolation_dedup_illegal_and_order_independence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = build_synthetic_dual_line_shipping_project(Path(td) / "syn-dual")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog(hub.registry)

            # Establish a formal normal run + root HTML deliverable BEFORE experiment
            normal_trace = hub.simulate("baseline", "palletizing-priority")
            deliv = hub.deliver("html-bundle", run_id=normal_trace["run_id"])
            self.assertTrue(Path(deliv["html_path"]).is_file())

            watched = [
                "design.json",
                "cad2sim.yml",
                "cad2sim_offline.html",
                ".cad2sim/ir/trace.json",
                ".cad2sim/ir/result.json",
                ".cad2sim/runs/index.json",
            ]
            before_hashes = _dir_snapshot_digests(proj, watched)

            # Create frozen experiment
            r_exp = cat.call_tool(
                "create_experiment",
                {
                    "name": "P2 隔离与同口径基准测试",
                    "baseline_strategy": "palletizing-priority",
                    "baseline_profile": "baseline",
                    "seeds": [20261207],
                },
                {"hub": hub},
            )
            self.assertEqual(r_exp["status"], "ok", r_exp)
            exp_id = r_exp["data"]["experiment_id"]

            # Propose: 2 valid candidates, 1 exact duplicate, 1 illegal Layer A resource mutation, 1 forbidden demand mutation
            r_prop = cat.call_tool(
                "propose_candidates",
                {
                    "experiment_id": exp_id,
                    "request_id": "req-prop-1",
                    "proposals": [
                        {
                            "layer": "A_strategy",
                            "strategy": "fifo-default",
                            "hypothesis": "对比默认 FIFO 排序",
                        },
                        {
                            "layer": "A_strategy",
                            "strategy": "continuous",
                            "hypothesis": "对比连续拆垛策略",
                        },
                        {
                            "layer": "A_strategy",
                            "strategy": "fifo-default",
                            "hypothesis": "重复提案应去重不重算",
                        },
                        {
                            "layer": "A_strategy",
                            "strategy": "palletizing-priority",
                            "resource_overrides": {"params.agv.count": 9},
                            "hypothesis": "非法：A层增车",
                        },
                        {
                            "layer": "A_strategy",
                            "strategy": "palletizing-priority",
                            "rule_overrides": {"window_hours": 12.0},
                            "hypothesis": "非法：暗放宽交期",
                        },
                    ],
                },
                {"hub": hub},
            )
            self.assertEqual(r_prop["status"], "ok", r_prop)
            self.assertEqual(len(r_prop["data"]["accepted"]), 2)
            self.assertEqual(len(r_prop["data"]["deduplicated"]), 1)
            self.assertEqual(len(r_prop["data"]["rejected"]), 2)

            # Idempotent request_id replay
            r_replay = cat.call_tool(
                "propose_candidates",
                {
                    "experiment_id": exp_id,
                    "request_id": "req-prop-1",
                    "proposals": [
                        {"layer": "A_strategy", "strategy": "fifo-default", "hypothesis": "对比默认 FIFO 排序"},
                        {"layer": "A_strategy", "strategy": "continuous", "hypothesis": "对比连续拆垛策略"},
                        {"layer": "A_strategy", "strategy": "fifo-default", "hypothesis": "重复提案应去重不重算"},
                        {"layer": "A_strategy", "strategy": "palletizing-priority", "resource_overrides": {"params.agv.count": 9}, "hypothesis": "非法：A层增车"},
                        {"layer": "A_strategy", "strategy": "palletizing-priority", "rule_overrides": {"window_hours": 12.0}, "hypothesis": "非法：暗放宽交期"},
                    ],
                },
                {"hub": hub},
            )
            self.assertEqual(r_replay["status"], "ok")
            self.assertTrue(r_replay["data"].get("idempotent_replay"))

            # Run experiment sequentially
            r_run = cat.call_tool("run_experiment", {"experiment_id": exp_id}, {"hub": hub})
            self.assertEqual(r_run["status"], "ok", r_run)
            self.assertEqual(r_run["data"]["counts"]["completed"], 3)  # baseline + 2 valid
            self.assertEqual(r_run["data"]["counts"]["invalid"], 2)  # 2 rejected never ranked

            # Formal design, runs, IR, and root HTML MUST be 100% untouched!
            after_hashes = _dir_snapshot_digests(proj, watched)
            self.assertEqual(before_hashes, after_hashes)

            # Verify exact parity between normal_trace and experiment baseline attempt!
            edir = experiments.experiment_dir(hub.ws, exp_id)
            base_att_trace = hub.ws.read_json(
                edir / "candidates" / "attempts" / "att-cand-baseline-baseline-s20261207.trace.json"
            )
            self.assertEqual(base_att_trace["kpis"], normal_trace["kpis"])
            self.assertEqual(base_att_trace["movements"], normal_trace["movements"])
            self.assertEqual(
                base_att_trace["dispatch"]["shipping"]["trucks"],
                normal_trace["dispatch"]["shipping"]["trucks"],
            )
            self.assertEqual(base_att_trace["dispatch"]["batches"], normal_trace["dispatch"]["batches"])

            # Verify execution order independence: create a second experiment and run fifo BEFORE continuous
            r_exp2 = cat.call_tool(
                "create_experiment",
                {"name": "反向执行顺序核对", "baseline_strategy": "palletizing-priority", "seeds": [20261207]},
                {"hub": hub},
            )
            exp2_id = r_exp2["data"]["experiment_id"]
            p2 = cat.call_tool(
                "propose_candidates",
                {
                    "experiment_id": exp2_id,
                    "proposals": [
                        {"layer": "A_strategy", "strategy": "continuous"},
                        {"layer": "A_strategy", "strategy": "fifo-default"},
                    ],
                },
                {"hub": hub},
            )
            self.assertEqual(p2["status"], "ok")
            cat.call_tool("run_experiment", {"experiment_id": exp2_id}, {"hub": hub})
            st1 = experiments.load_experiment_state(hub.ws, exp_id)
            st2 = experiments.load_experiment_state(hub.ws, exp2_id)
            m1 = {
                c["strategy"]: st1["attempts"][f"att-{cid}-baseline-s20261207"]["metrics"]["system_clear_s"]["value"]
                for cid, c in st1["candidates"].items()
                if c["status"] == "completed"
            }
            m2 = {
                c["strategy"]: st2["attempts"][f"att-{cid}-baseline-s20261207"]["metrics"]["system_clear_s"]["value"]
                for cid, c in st2["candidates"].items()
                if c["status"] == "completed"
            }
            self.assertEqual(m1, m2)

    def test_p2_stale_detection_and_version_conflict_and_corrupt_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = build_two_segment_project(Path(td) / "conv-stale")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog(hub.registry)

            r_exp = cat.call_tool("create_experiment", {"name": "过期与恢复测试"}, {"hub": hub})
            exp_id = r_exp["data"]["experiment_id"]
            self.assertEqual(r_exp["status"], "ok")

            # Optimistic version conflict rejected
            r_conf = cat.call_tool(
                "propose_candidates",
                {"experiment_id": exp_id, "expected_version": 99, "proposals": [{"layer": "A_strategy", "strategy": "fifo-default"}]},
                {"hub": hub},
            )
            self.assertEqual(r_conf["status"], "conflict")

            # Run baseline, then corrupt trace file and verify resume quarantines and requeues it
            cat.call_tool("run_experiment", {"experiment_id": exp_id}, {"hub": hub})
            st_ok = cat.call_tool("experiment_status", {"experiment_id": exp_id}, {"hub": hub})
            self.assertEqual(st_ok["data"]["counts"]["completed"], 1)
            self.assertFalse(st_ok["data"]["stale"])

            edir = experiments.experiment_dir(hub.ws, exp_id)
            att_files = list((edir / "candidates" / "attempts").glob("*.trace.json"))
            self.assertEqual(len(att_files), 1)
            att_files[0].write_text("{corrupt-json", encoding="utf-8")

            r_pause = cat.call_tool("pause_experiment", {"experiment_id": exp_id}, {"hub": hub})
            self.assertEqual(r_pause["data"]["status"], "paused")
            r_res = cat.call_tool("resume_experiment", {"experiment_id": exp_id}, {"hub": hub})
            self.assertEqual(r_res["status"], "ok")
            self.assertEqual(len(r_res["data"]["quarantined_attempts"]), 1)
            self.assertEqual(r_res["data"]["requeued_candidates"], ["cand-baseline"])

            # Modify confirmed design -> experiment remains readable but flagged stale=True
            rev = model.saved_design(hub.ws)["revision"]
            ch = changes.propose_change(
                hub,
                {
                    "tool_id": "change_propose",
                    "project_id": "conv-stale",
                    "base_revision": rev,
                    "request_id": "chg-stale-1",
                    "changes": [{"op": "set", "target": "operation:扫码", "field": "seconds", "old": 2.0, "value": 3.0, "unit": "s"}],
                    "allowed_changes": ["operation:扫码.seconds"],
                },
            )
            self.assertEqual(ch["status"], "ok", ch)
            changes.confirm_change_draft(hub, ch["data"]["draft_id"])

            st_stale = cat.call_tool("experiment_status", {"experiment_id": exp_id}, {"hub": hub})
            self.assertEqual(st_stale["status"], "ok")
            self.assertTrue(st_stale["data"]["stale"])
            self.assertTrue(st_stale["data"]["stale_reasons"])

    def test_p3_hand_calculable_diagnosis_union_intervals_and_anti_tampering_audit(self) -> None:
        # 1. Hand-calculable interval union: [0,10] U [5,15] U [20,25] = 20.0 (NOT 10+10+5=25!)
        self.assertEqual(union_interval_seconds([(0, 10), (5, 15), (20, 25)]), 20.0)
        self.assertEqual(union_interval_seconds([(10, 10), (5, 2)]), 0.0)

        # 2. Hand-calculable small shipping trace: 2 trucks (T1 complete in shift=100s, T2 partial in shift)
        # T1: direct 20 boxes at t=40s (dock 5s), pick 10 boxes at t=80s (dock 5s) -> start=0, end=80, sync_gap=+40s
        # T2: direct 20 boxes at t=90s (dock 5s), pick 10 boxes at t=120s (dock 5s) -> start=80, end=120, partial in shift!
        small_trace = {
            "run_id": "run-handcalc",
            "shift_s": 100.0,
            "duration_s": 100.0,
            "replay_s": 120.0,
            "topology": {"mode": "palletizing", "routes": []},
            "lines": [
                {"order_id": "T1", "sku": "S1", "boxes": 10, "release_minute": 0},
                {"order_id": "T2", "sku": "S1", "boxes": 10, "release_minute": 0},
            ],
            "movements": [
                *[[10.0, 20.0, 25.0, 0, 0, 0, 0, 80.0, 11.0] for _ in range(10)],
                *[[50.0, 60.0, 65.0, 0, 1, 0, 0, 120.0, 51.0] for _ in range(10)],
            ],
            "vehicles": [
                {
                    "id": "AGV-1",
                    "fleet": "direct",
                    "trips": [
                        {"start": 0.0, "pickup": 10.0, "end": 40.0, "dock": 5.0, "drop_dock": 5.0, "boxes": 20, "mission": "direct", "order_id": "T1", "loaded": ["asrs_out", "loading:0"]},
                        {"start": 60.0, "pickup": 70.0, "end": 90.0, "dock": 5.0, "drop_dock": 5.0, "boxes": 20, "mission": "direct", "order_id": "T2", "loaded": ["asrs_out", "loading:0"]},
                    ],
                },
                {
                    "id": "AGV-2",
                    "fleet": "loading",
                    "trips": [
                        {"start": 50.0, "pickup": 60.0, "end": 80.0, "dock": 5.0, "drop_dock": 5.0, "boxes": 10, "mission": "wip_to_loading", "order_id": "T1", "loaded": ["wip:0", "loading:0"]},
                        {"start": 95.0, "pickup": 105.0, "end": 120.0, "dock": 5.0, "drop_dock": 5.0, "boxes": 10, "mission": "wip_to_loading", "order_id": "T2", "loaded": ["wip:0", "loading:0"]},
                    ],
                },
            ],
            "dispatch": {
                "all_orders_finish_seconds": 120.0,
                "loading_dock_boxes": [60],
                "loading_dock_pallets": [4],
                "dispatch_overflow": 3,
                "return_to_dispatch_pallets": 4,
                "return_to_asrs_pallets": 3,
                "peak_dispatch_buffer_pallets": 2,
                "dispatch_buffer_hits": 1,
                "batches": [
                    {"batch": 1, "vehicles": 2, "orders": 2, "total_boxes": 60, "pick_boxes": 20, "window_hours": 0.02, "start_seconds": 0.0, "finish_seconds": 120.0, "elapsed_seconds": 120.0, "within_window": False}
                ],
                "shipping": {
                    "trucks": [
                        {"order_id": "T1", "lane": 0, "batch": 1, "start": 0.0, "end": 80.0, "target": 30, "pick_target": 10, "pick": 10, "direct": 20, "pallets": 2},
                        {"order_id": "T2", "lane": 0, "batch": 1, "start": 80.0, "end": 120.0, "target": 30, "pick_target": 10, "pick": 10, "direct": 20, "pallets": 2},
                    ],
                    "boxes": 60,
                    "direct_boxes": 40,
                    "in_shift": 50,
                    "trucks_in_shift": 1,
                },
            },
            "kpis": {
                "delivered_boxes": 10,
                "target_boxes": 20,
                "completion_pct": 50.0,
                "palletizer_utilization": 0.3,
            },
        }
        diag = diagnose_trace(small_trace)
        m = diag["metrics"]
        # Exact hand-calculated checks:
        self.assertEqual(m["in_shift_pick_boxes"]["value"], 10)  # pick-only in shift
        self.assertEqual(m["in_shift_handover_boxes"]["value"], 50)  # T1(30) + T2 direct(20)
        self.assertEqual(m["in_shift_complete_truck_boxes"]["value"], 30)  # only T1 complete
        self.assertEqual(m["in_shift_partial_truck_boxes"]["value"], 20)  # T2's 20 direct boxes on incomplete truck!
        self.assertEqual(m["trucks_completed_in_shift"]["value"], 1)
        self.assertEqual(m["last_truck_complete_s"]["value"], 120.0)
        self.assertEqual(m["system_clear_s"]["value"], 120.0)
        # Parallel order waits: T1 waited [0, 10], T2 waited [0, 50] -> union MUST be 50.0, NOT 60.0!
        self.assertEqual(m["order_wait_union_s"]["value"], 50.0)
        # Per-truck sync gap & lane occupancy vs active dock work
        t_by_id = {t["order_id"]: t for t in diag["drilldown"]["trucks_top_idle"]}
        self.assertEqual(t_by_id["T1"]["sync_gap_s"], 40.0)  # 80 - 40
        self.assertEqual(t_by_id["T1"]["active_dock_s"], 10.0)  # 5 + 5
        self.assertEqual(t_by_id["T1"]["lane_idle_hold_s"], 70.0)  # 80 - 10
        self.assertEqual(t_by_id["T2"]["sync_gap_s"], 30.0)  # 120 - 90
        self.assertTrue(any(f["finding_id"] == "F-LANE-HOLD" for f in diag["findings"]))
        self.assertTrue(any(f["finding_id"] == "F-DISPATCH-OVERFLOW" for f in diag["findings"]))

        # 3. Anti-tampering independent audit on real synthetic dual-line run
        with tempfile.TemporaryDirectory() as td:
            proj = build_synthetic_dual_line_shipping_project(Path(td) / "audit-tamper")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog(hub.registry)
            tr = hub.simulate("baseline", "palletizing-priority")
            saved = hub.ws.load_run_trace(tr["run_id"])

            # Read-only diagnose_run tool succeeds without running a new simulation
            r_diag = cat.call_tool("diagnose_run", {"run_id": tr["run_id"]}, {"hub": hub})
            self.assertEqual(r_diag["status"], "ok", r_diag)
            self.assertEqual(len(hub.ws.list_runs()), 1)

            # Clean run passes independent experiment audit
            clean_aud = audit_experiment_run(saved, baseline_snapshot=saved["snapshot"], candidate_layer="A_strategy")
            self.assertEqual(clean_aud["physically_valid"], "pass", clean_aud)
            self.assertEqual(clean_aud["evidence_sufficient"], "pass")

            # Tamper 1: Forged KPI delivered_boxes
            t_kpi = copy.deepcopy(saved)
            t_kpi["kpis"]["delivered_boxes"] = 999999
            a_kpi = audit_experiment_run(t_kpi, baseline_snapshot=saved["snapshot"])
            self.assertEqual(a_kpi["physically_valid"], "fail")
            self.assertTrue(any(c["check_id"] == "Q06.kpi_integrity" and c["status"] == "fail" for c in a_kpi["checks"]))

            # Tamper 2: Drop one truck
            t_drop = copy.deepcopy(saved)
            t_drop["dispatch"]["shipping"]["trucks"].pop()
            a_drop = audit_experiment_run(t_drop, baseline_snapshot=saved["snapshot"])
            self.assertEqual(a_drop["physically_valid"], "fail")

            # Tamper 3: Swap lane between two trucks
            t_lane = copy.deepcopy(saved)
            t_lane["dispatch"]["shipping"]["trucks"][0]["lane"] = (t_lane["dispatch"]["shipping"]["trucks"][0]["lane"] + 1) % 3
            a_lane = audit_experiment_run(t_lane, baseline_snapshot=saved["snapshot"])
            self.assertEqual(a_lane["physically_valid"], "fail")

            # Tamper 4: Silent deadline relaxation (window_hours increased)
            t_win = copy.deepcopy(saved)
            t_win["snapshot"]["process"]["rules"]["window_hours"] = 99.0
            a_win = audit_experiment_run(t_win, baseline_snapshot=saved["snapshot"])
            self.assertEqual(a_win["physically_valid"], "fail")
            self.assertTrue(any(c["check_id"] == "Q07.experiment_comparability" and c["status"] == "fail" for c in a_win["checks"]))

            # Tamper 5: Layer A unauthorized AGV increase
            t_res = copy.deepcopy(saved)
            t_res["snapshot"]["params"]["agv"]["count"] += 2
            a_res = audit_experiment_run(t_res, baseline_snapshot=saved["snapshot"], candidate_layer="A_strategy")
            self.assertEqual(a_res["physically_valid"], "fail")

            # Tamper 6: Missing snapshot -> unverified, NEVER pass or 0!
            a_missing = audit_experiment_run({"run_id": "empty"})
            self.assertEqual(a_missing["evidence_sufficient"], "unverified")
            self.assertEqual(a_missing["physically_valid"], "fail")


if __name__ == "__main__":
    unittest.main()
