"""PLAN-5 Batch 3 (P4 + P5) verification tests:
- All 6 pluggable scheduling decision hooks + hook telemetry + continuous internal_solves
- Delayed lane occupancy (first_pallet_ready, kit_ratio, sync_estimated) + real DeadlockError detection
- Reverse-ranking synthetic scenario pair proving algorithm superiority is data-dependent
- Illegal strategy outputs (invalid ID, dropped order, exception) & unsupported topology hooks
- Serial vs Windows spawn parallel parity, budget exhaustion, pause/resume, and trace_digest tamper quarantine
"""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import experiments as exp
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.strategies.policies import (
    DeadlockError,
    StrategyViolationError,
    partition_truck_batches,
    select_admission,
    select_agv_dispatch,
    select_palletizer_slot,
    select_sku,
    verify_order_permutation,
)
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import (
    build_synthetic_dual_line_shipping_project,
    build_two_segment_project,
)


def _att(state: dict, cid: str) -> dict:
    matches = [a for a in state["attempts"].values() if a["candidate_id"] == cid]
    assert len(matches) == 1, f"Expected 1 attempt for {cid}, got {len(matches)}"
    return matches[0]


class TestPlan5P4P5PoliciesAndLedger(unittest.TestCase):
    def test_p4_all_six_hooks_and_continuous_solves_and_strategy_tools(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "p4_hooks"
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            # Strategy discovery & validation tools
            listed = cat.call_tool("list_strategies", {}, ctx)
            self.assertEqual(listed["status"], "ok")
            ids = {s["id"] for s in listed["data"]["strategies"]}
            self.assertTrue({"fifo-default", "palletizing-priority", "continuous", "policy-composite"} <= ids)

            ok_val = cat.call_tool(
                "validate_strategy",
                {
                    "strategy": "policy-composite",
                    "strategy_params": {"lane_release_policy": "first_pallet_ready", "sku_policy": "reuse_dispatch_first"},
                },
                ctx,
            )
            self.assertEqual(ok_val["status"], "ok")
            self.assertTrue(ok_val["data"]["supported"])

            bad_val = cat.call_tool(
                "validate_strategy",
                {
                    "strategy": "policy-composite",
                    "strategy_params": {"lane_release_policy": "nonexistent_policy"},
                },
                ctx,
            )
            self.assertEqual(bad_val["status"], "failed")

            # Freeze experiment and exercise all 6 hooks individually + combined + legacy continuous
            created = exp.create_experiment(
                hub,
                name="P4 六维决策钩子验证",
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 20, "max_solves": 80, "max_wall_seconds": 300.0},
            )
            eid = created["experiment_id"]

            proposals = [
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"admission_policy": "largest_first"},
                    "hypothesis": "测试 admission=largest_first 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"admission_policy": "dispatch_reuse_priority"},
                    "hypothesis": "测试 admission=dispatch_reuse_priority 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"batch_policy": "pick_balanced"},
                    "hypothesis": "测试 batch=pick_balanced 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"sku_policy": "reuse_dispatch_first"},
                    "hypothesis": "测试 sku=reuse_dispatch_first 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"palletizer_policy": "sku_affinity_balanced"},
                    "hypothesis": "测试 palletizer=sku_affinity_balanced 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"agv_dispatch_policy": "earliest_completion"},
                    "hypothesis": "测试 agv_dispatch=earliest_completion 钩子",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"lane_release_policy": "first_pallet_ready"},
                    "hypothesis": "测试 lane_release=first_pallet_ready 延迟占线",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"lane_release_policy": "kit_ratio", "lane_release_kit_ratio": 0.5, "lane_release_max_wait_s": 300.0},
                    "hypothesis": "测试 lane_release=kit_ratio(0.5) 延迟占线",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {"lane_release_policy": "sync_estimated", "lane_release_max_wait_s": 300.0},
                    "hypothesis": "测试 lane_release=sync_estimated 同步放行",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": {
                        "admission_policy": "sku_overlap",
                        "batch_policy": "sku_clustered_balanced",
                        "sku_policy": "reuse_dispatch_first",
                        "palletizer_policy": "earliest_available",
                        "agv_dispatch_policy": "wait_aging",
                        "lane_release_policy": "first_pallet_ready",
                    },
                    "hypothesis": "测试六维组合策略",
                },
                {
                    "layer": "A_strategy",
                    "strategy": "continuous",
                    "hypothesis": "验证旧 continuous 内部求解计数公开",
                },
            ]
            prop_res = exp.propose_candidates(hub, eid, proposals)
            self.assertEqual(len(prop_res["rejected"]), 0, prop_res["rejected"])
            self.assertEqual(len(prop_res["accepted"]), len(proposals))

            st = exp.run_experiment_queue(hub, eid, max_workers=1)
            self.assertEqual(st["status"], "completed")
            self.assertEqual(st["counts"]["failed"], 0)
            self.assertEqual(st["counts"]["completed"], len(proposals) + 1)

            state = exp.load_experiment_state(hub.ws, eid)
            # Every single candidate must pass independent physical audit with zero shipping errors
            hooks_observed_invoked: set[str] = set()
            hooks_observed_changed: set[str] = set()
            continuous_solves = 0
            for cid, cand in state["candidates"].items():
                att = _att(state, cid)
                aid = att["attempt_id"]
                self.assertEqual(att["status"], "ok", f"{cid} failed: {att.get('error')}")
                self.assertEqual(att["physically_valid"], "pass")
                hs = att.get("hook_stats") or {}
                self.assertEqual(hs.get("engine_mode"), "dual_line_shipping")
                for hname, hdata in (hs.get("hooks") or {}).items():
                    self.assertIn(
                        hdata["status"],
                        ("not_applicable", "not_triggered", "triggered_same_as_baseline", "triggered_changed"),
                    )
                    if hdata["invocations"] > 0:
                        hooks_observed_invoked.add(hname)
                    if hdata["changed_decisions"] > 0:
                        hooks_observed_changed.add(hname)
                if cand["strategy"] == "continuous":
                    continuous_solves = att["internal_solves"]
                    tr = hub.ws.read_json(exp.experiment_dir(hub.ws, eid) / "candidates" / "attempts" / f"{aid}.trace.json")
                    self.assertIn("selected_spread_plan", tr["dispatch"])
                    self.assertGreater(len(tr["dispatch"].get("internal_candidates") or []), 1)

            # All 6 decision hooks were genuinely invoked in the real simulation loop
            self.assertEqual(
                hooks_observed_invoked,
                {"admission", "batch", "sku", "palletizer", "agv_dispatch", "lane_release"},
            )
            # At least 4 distinct hooks actually altered real decisions vs default on this synthetic case
            self.assertGreaterEqual(len(hooks_observed_changed), 4, f"Changed hooks: {hooks_observed_changed}")
            self.assertGreater(continuous_solves, 1, "continuous-throughput must disclose internal_solves > 1")

    def test_p4_delayed_lane_release_deadlock_detection_and_anti_starvation(self) -> None:
        with TemporaryDirectory() as tmp:
            import openpyxl

            root = Path(tmp) / "p4_deadlock"
            # Build project with wip_slots=1 and multi-pallet pick-only trucks (finished_pallet_boxes=30 -> 60 boxes = 2 pallets!)
            # With wip_slots=1 & kit_ratio=1.0 & no max_wait timeout, the first finished pallet occupies the ONLY WIP slot,
            # leaving zero WIP space for the 2nd finished pallet needed to reach 100% kit_ratio -> genuine physical deadlock!
            build_synthetic_dual_line_shipping_project(root, wip_slots=1, batch_count=1, confirm=False)
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "排车明细"
            ws.append(["排车号码", "物料", "物料号码", "整板规格", "交货数量", "整板数量", "整板板数", "零头数量", "零头板数", "备注"])
            # 2 multi-pallet pick trucks (each 60 boxes = 2 finished pallets @ 30 boxes/pallet)
            rows = [
                ("DL-TRUCK-1", "SKU-A", "品项A", 40, 30, 0, 0, 30, 1, None),
                (None, "SKU-B", "品项B", 40, 30, 0, 0, 30, 1, None),
                ("DL-TRUCK-2", "SKU-A", "品项A", 40, 30, 0, 0, 30, 1, None),
                (None, "SKU-B", "品项B", 40, 30, 0, 0, 30, 1, None),
            ]
            for r in rows:
                ws.append(list(r))
            ws.append([2, None, None, None, 120, 0, None, 120, None, None])
            wb.save(root / "sources" / "orders_vehicle.xlsx")

            hub = Cad2SimHub(root)
            draft = hub.propose(
                {
                    "unit_mm": 1.0,
                    "rules": {
                        "scheduler": "dual_line",
                        "batch_count": 1,
                        "window_hours": 1.0,
                        "slice_minutes": 4.0,
                        "layer_take_fraction": 0.4,
                        "source_buffer_pallets_per_side": 3,
                        "dispatch_buffer_target": 2,
                        "enable_wip_buffer": True,
                        "wip_idle_seconds": 120.0,
                        "empty_pallet_mode": "agv_supply",
                        "agv_mode": "layout",
                        "agv_supply_seconds": 20.0,
                        "agv_source_return_seconds": 20.0,
                        "return_to_dispatch_if_needed": True,
                        "finished_to_wip_then_loading": True,
                        "loading_fleet": 1,
                        "direct_fleet": 1,
                    },
                    "params": {"agv": {"count": 5}},
                }
            )
            hub.confirm(draft["revision"])
            self.assertTrue(hub.verify()["ok"])

            created = exp.create_experiment(
                hub,
                name="延迟占线死锁与防饥饿验证",
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 6, "max_solves": 20},
            )
            eid = created["experiment_id"]
            prop = exp.propose_candidates(
                hub,
                eid,
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {
                            "lane_release_policy": "kit_ratio",
                            "lane_release_kit_ratio": 1.0,
                            "lane_release_max_wait_s": None,
                        },
                        "hypothesis": "wip_slots=1 且 kit_ratio=1.0 无防饥饿超时应触发物理死锁检测",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {
                            "lane_release_policy": "kit_ratio",
                            "lane_release_kit_ratio": 1.0,
                            "lane_release_max_wait_s": 120.0,
                        },
                        "hypothesis": "开启防饥饿超时后应解除死锁并守恒完工",
                    },
                ],
            )
            st = exp.run_experiment_queue(hub, eid, max_workers=1)
            state = exp.load_experiment_state(hub.ws, eid)
            deadlock_cid = prop["accepted"][0]["candidate_id"]
            safe_cid = prop["accepted"][1]["candidate_id"]

            dead_att = _att(state, deadlock_cid)
            self.assertEqual(dead_att["status"], "failed")
            self.assertIn("死锁", dead_att["error"])
            self.assertEqual(state["candidates"][deadlock_cid]["status"], "failed")

            # Explicit requeue: archives (never deletes) the old attempt, refunds candidate budget, refuses non-failed
            used_before = state["budget_used"]["candidates_evaluated"]
            rq = exp.requeue_failed_candidates(hub, eid, [deadlock_cid, safe_cid, "cand-nonexistent"], reason="测试重排")
            self.assertEqual(rq["requeued"], [deadlock_cid])
            self.assertEqual({r["candidate_id"] for r in rq["refused"]}, {safe_cid, "cand-nonexistent"})
            self.assertEqual(rq["archived_attempts_total"], 1)
            with self.assertRaises(exp.ExperimentError):
                exp.requeue_failed_candidates(hub, eid, [deadlock_cid], reason=" ")
            st_rq = exp.load_experiment_state(hub.ws, eid)
            self.assertEqual(st_rq["candidates"][deadlock_cid]["status"], "queued")
            self.assertEqual(st_rq["budget_used"]["candidates_evaluated"], used_before - 1)
            self.assertEqual(st_rq["attempt_history"][0]["candidate_id"], deadlock_cid)
            self.assertEqual(st_rq["attempt_history"][0]["archived_reason"], "测试重排")
            exp.run_experiment_queue(hub, eid, candidate_ids=[deadlock_cid], max_workers=1)
            st_again = exp.load_experiment_state(hub.ws, eid)
            # Deterministic deadlock reproduces identically after requeue; candidate budget re-counted exactly once
            self.assertEqual(st_again["candidates"][deadlock_cid]["status"], "failed")
            self.assertEqual(st_again["budget_used"]["candidates_evaluated"], used_before)

            safe_att = _att(state, safe_cid)
            self.assertEqual(safe_att["status"], "ok", safe_att.get("error"))
            self.assertEqual(safe_att["physically_valid"], "pass")

    def test_p4_reverse_ranking_pair_proves_data_dependence(self) -> None:
        """Construct two hand-crafted scenarios on the SAME dual-line topology where
        largest_first beats smallest_first in Scenario A and smallest_first beats largest_first in Scenario B.
        """
        import openpyxl

        def _build_custom_orders(root_dir: Path, order_rows: list[tuple], loading_lanes: int = 2) -> Cad2SimHub:
            build_synthetic_dual_line_shipping_project(
                root_dir,
                dispatch_slots=2,
                wip_slots=6,
                loading_lanes=loading_lanes,
                batch_count=1,
                shift_hours=2.0,
                window_hours=2.0,
                confirm=False,
            )
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "排车明细"
            ws.append(["排车号码", "物料", "物料号码", "整板规格", "交货数量", "整板数量", "整板板数", "零头数量", "零头板数", "备注"])
            trucks_n = sum(1 for r in order_rows if r[0] is not None)
            tot_q = sum(r[4] for r in order_rows)
            tot_w = sum(r[5] for r in order_rows)
            tot_r = sum(r[7] for r in order_rows)
            for r in order_rows:
                ws.append(list(r))
            ws.append([trucks_n, None, None, None, tot_q, tot_w, None, tot_r, None, None])
            wb.save(root_dir / "sources" / "orders_vehicle.xlsx")
            hub = Cad2SimHub(root_dir)
            draft = hub.propose(
                {
                    "unit_mm": 1.0,
                    "rules": {
                        "scheduler": "dual_line",
                        "batch_count": 1,
                        "window_hours": 2.0,
                        "slice_minutes": 4.0,
                        "layer_take_fraction": 0.4,
                        "source_buffer_pallets_per_side": 3,
                        "dispatch_buffer_target": 2,
                        "enable_wip_buffer": True,
                        "wip_idle_seconds": 120.0,
                        "empty_pallet_mode": "agv_supply",
                        "agv_mode": "layout",
                        "agv_supply_seconds": 20.0,
                        "agv_source_return_seconds": 20.0,
                        "return_to_dispatch_if_needed": True,
                        "finished_to_wip_then_loading": True,
                        "loading_fleet": 1,
                        "direct_fleet": 1,
                    },
                    "params": {"agv": {"count": 5}},
                }
            )
            hub.confirm(draft["revision"])
            return hub

        with TemporaryDirectory() as tmp:
            # Scenario A (2 loading lanes, 3 trucks with disjoint SKUs: 1 big 90-box + 2 medium 35-box):
            # largest_first runs the 90-box truck in parallel with the two 35-box trucks -> smaller makespan!
            # smallest_first fills BOTH lanes with the two 35-box trucks first, serializing the 90-box tail!
            hub_a = _build_custom_orders(
                Path(tmp) / "rev_a",
                [
                    ("TA-M1", "SKU-A", "品项A", 40, 35, 0, 0, 35, 1, None),
                    ("TA-M2", "SKU-B", "品项B", 40, 35, 0, 0, 35, 1, None),
                    ("TA-BIG", "SKU-C", "品项C", 40, 30, 0, 0, 30, 1, None),
                    (None, "SKU-D", "品项D", 40, 30, 0, 0, 30, 1, None),
                    (None, "SKU-E", "品项E", 40, 30, 0, 0, 30, 1, None),
                ],
                loading_lanes=2,
            )

            exp_a = exp.create_experiment(hub_a, baseline_strategy="palletizing-priority")
            pa = exp.propose_candidates(
                hub_a,
                exp_a["experiment_id"],
                [
                    {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"admission_policy": "largest_first"}},
                    {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"admission_policy": "smallest_first"}},
                ],
            )
            exp.run_experiment_queue(hub_a, exp_a["experiment_id"])
            st_a = exp.load_experiment_state(hub_a.ws, exp_a["experiment_id"])
            t_lpt_a = _att(st_a, pa["accepted"][0]["candidate_id"])["metrics"]["system_clear_s"]["value"]
            t_spt_a = _att(st_a, pa["accepted"][1]["candidate_id"])["metrics"]["system_clear_s"]["value"]

            # Scenario B (2 loading lanes, 1 direct AGV):
            # Two medium pure-pick trucks (60 pick boxes each, ~300s each, 0 direct) + one tiny-pick / massive-direct truck
            # (10 pick + 800 direct = 20 full pallets, ~1300s of direct AGV work > total pick work!).
            # largest_first (by pick boxes) locks BOTH lanes with the two pure-pick trucks first, idling the direct AGV for ~300s
            # before starting the 1300s direct critical path (~1600s total)!
            # smallest_first admits the massive-direct truck at t=0 so the 1300s direct work overlaps both pick trucks (~1300s total)!
            hub_b = _build_custom_orders(
                Path(tmp) / "rev_b",
                [
                    ("TB-BIG1", "SKU-A", "品项A", 40, 30, 0, 0, 30, 1, None),
                    (None, "SKU-B", "品项B", 40, 30, 0, 0, 30, 1, None),
                    ("TB-BIG2", "SKU-C", "品项C", 40, 30, 0, 0, 30, 1, None),
                    (None, "SKU-D", "品项D", 40, 30, 0, 0, 30, 1, None),
                    ("TB-DIR-HEAVY", "SKU-E", "品项E", 40, 810, 800, 20, 10, 1, None),
                ],
                loading_lanes=2,
            )

            exp_b = exp.create_experiment(hub_b, baseline_strategy="palletizing-priority")
            pb = exp.propose_candidates(
                hub_b,
                exp_b["experiment_id"],
                [
                    {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"admission_policy": "largest_first"}},
                    {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"admission_policy": "smallest_first"}},
                ],
            )
            exp.run_experiment_queue(hub_b, exp_b["experiment_id"])
            st_b = exp.load_experiment_state(hub_b.ws, exp_b["experiment_id"])
            t_lpt_b = _att(st_b, pb["accepted"][0]["candidate_id"])["metrics"]["system_clear_s"]["value"]
            t_spt_b = _att(st_b, pb["accepted"][1]["candidate_id"])["metrics"]["system_clear_s"]["value"]

            # Prove strict opposite ranking on the exact same system_clear_s metric between Scenario A and Scenario B!
            self.assertLess(t_lpt_a, t_spt_a, f"Scenario A expected largest_first ({t_lpt_a}) < smallest_first ({t_spt_a})")
            self.assertLess(t_spt_b, t_lpt_b, f"Scenario B expected smallest_first ({t_spt_b}) < largest_first ({t_lpt_b})")

    def test_p4_illegal_strategy_outputs_and_unsupported_topology_rejected(self) -> None:
        # 1. Direct kernel guard tests for all 6 hooks: illegal ID, duplicate ID, dropped order, exception
        cands = [{"order_id": "O1", "boxes": 10, "release_second": 0.0, "index": 0, "demand": {"A": 10}}]
        with self.assertRaises(StrategyViolationError):
            select_admission("default", cands, 0, active_skus=set(), dispatch_skus={}, custom_fn=lambda c, s: "GHOST_ID")
        with self.assertRaises(StrategyViolationError):
            select_admission("default", cands, 0, active_skus=set(), dispatch_skus={}, custom_fn=lambda c, s: 1 / 0)
        with self.assertRaises(StrategyViolationError):
            select_palletizer_slot("default", [(0, 0)], {"A": 10}, [0], [5.0], [set()], (0, 0), custom_fn=lambda s, o: "R99:9")
        with self.assertRaises(StrategyViolationError):
            select_sku(
                "default", ["SKU-1"], "SKU-1",
                dispatch_reused_skus={}, dispatch_any_skus={}, robot_sku_demand={},
                robot_sku_count={}, next_batch_need_rank={}, default_scores={},
                custom_fn=lambda skus, st: "INVENTED-SKU",
            )
        with self.assertRaises(StrategyViolationError):
            select_agv_dispatch(
                "default",
                [{"priority": 0, "seq": 0, "wait_s": 0.0, "distances_m": [1.0], "est_finish_s": [5.0]}],
                [{"unit_index": 0}],
                (0, 0),
                custom_fn=lambda q, u: (99, 0),
            )
        # Batch partition dropping an order or duplicating an order
        with self.assertRaises(StrategyViolationError):
            partition_truck_batches("volume_split", ["T1", "T2", "T3"], {"T1": 10, "T2": 10, "T3": 10}, {}, {}, 2, custom_fn=lambda items, k: [["T1"], ["T1"]])
        with self.assertRaises(StrategyViolationError):
            partition_truck_batches("volume_split", ["T1", "T2", "T3"], {"T1": 10, "T2": 10, "T3": 10}, {}, {}, 2, custom_fn=lambda items, k: [["T1"], ["T2"]])
        # rank_orders permutation verification dropping or modifying rows
        orig = [{"order_id": "O1", "sku": "A", "boxes": 10, "release_minute": 0.0}, {"order_id": "O2", "sku": "B", "boxes": 5, "release_minute": 0.0}]
        with self.assertRaises(StrategyViolationError):
            verify_order_permutation(orig, [orig[0]])
        with self.assertRaises(StrategyViolationError):
            verify_order_permutation(orig, [orig[0], dict(orig[1], boxes=999)])

        # 2. Unsupported hook on conveyor topology must return status='unsupported' (NEVER silent fallback!)
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "conv_topo"
            hub = Cad2SimHub(build_two_segment_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            v_unsup = cat.call_tool(
                "validate_strategy",
                {"strategy": "policy-composite", "strategy_params": {"lane_release_policy": "first_pallet_ready"}},
                ctx,
            )
            self.assertEqual(v_unsup["status"], "unsupported")

            created = exp.create_experiment(hub, name="输送拓扑不支持钩子反例", baseline_strategy="fifo-default")
            eid = created["experiment_id"]
            prop = exp.propose_candidates(
                hub,
                eid,
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"admission_policy": "largest_first"},
                        "hypothesis": "conveyor 拓扑支持 admission 钩子",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"lane_release_policy": "first_pallet_ready"},
                        "hypothesis": "conveyor 拓扑不支持 lane_release 钩子",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "fifo-default",
                        "rule_overrides": {"sku_policy": "reuse_dispatch_first"},
                        "hypothesis": "conveyor 拓扑通过 rule_overrides 使用 sku 钩子也应报 unsupported",
                    },
                ],
            )
            exp.run_experiment_queue(hub, eid, max_workers=1)
            state = exp.load_experiment_state(hub.ws, eid)
            ok_cid = prop["accepted"][0]["candidate_id"]
            unsup1 = prop["accepted"][1]["candidate_id"]
            unsup2 = prop["accepted"][2]["candidate_id"]

            self.assertEqual(state["candidates"][ok_cid]["status"], "completed")
            self.assertEqual(state["candidates"][unsup1]["status"], "unsupported")
            self.assertEqual(state["candidates"][unsup2]["status"], "unsupported")

    def test_p5_serial_vs_windows_spawn_parallel_parity_and_budget_and_tamper_recovery(self) -> None:
        with TemporaryDirectory() as tmp:
            root_s = Path(tmp) / "p5_serial"
            root_p = Path(tmp) / "p5_parallel"
            hub_s = Cad2SimHub(build_synthetic_dual_line_shipping_project(root_s))
            hub_p = Cad2SimHub(build_synthetic_dual_line_shipping_project(root_p))

            # Capture main project snapshot before running parallel experiments
            formal_before = hub_p.simulate("baseline", "palletizing-priority")
            hub_p.deliver("html-bundle", run_id=formal_before["run_id"])
            html_bytes_before = (root_p / "cad2sim_offline.html").read_bytes()
            runs_before = hub_p.ws.list_runs()

            proposals = [
                {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"admission_policy": "largest_first"}},
                {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"sku_policy": "reuse_dispatch_first"}},
                {"layer": "A_strategy", "strategy": "policy-composite", "strategy_params": {"lane_release_policy": "first_pallet_ready"}},
            ]

            exp_s = exp.create_experiment(hub_s, name="串行对照", baseline_strategy="palletizing-priority", budget={"max_workers": 1})
            exp_p = exp.create_experiment(hub_p, name="并行对照", baseline_strategy="palletizing-priority", budget={"max_workers": 2})

            ps = exp.propose_candidates(hub_s, exp_s["experiment_id"], proposals)
            pp = exp.propose_candidates(hub_p, exp_p["experiment_id"], proposals)

            exp.run_experiment_queue(hub_s, exp_s["experiment_id"], max_workers=1)
            exp.run_experiment_queue(hub_p, exp_p["experiment_id"], max_workers=2)

            st_s = exp.load_experiment_state(hub_s.ws, exp_s["experiment_id"])
            st_p = exp.load_experiment_state(hub_p.ws, exp_p["experiment_id"])

            # Serial and Windows spawn parallel MUST produce identical finished candidate order & identical metrics!
            self.assertEqual(len(st_s["finished_candidates"]), len(st_p["finished_candidates"]))
            for cid_s, cid_p in zip(st_s["finished_candidates"], st_p["finished_candidates"]):
                ms = _att(st_s, cid_s)["metrics"]
                mp = _att(st_p, cid_p)["metrics"]
                for key in ("system_clear_s", "in_shift_handover_boxes", "dispatch_overflow_count", "return_to_dispatch_pallets"):
                    self.assertEqual(ms[key]["value"], mp[key]["value"], f"Serial vs parallel drift on {key}")

            # Parallel experiment MUST NOT mutate formal HTML or formal runs
            self.assertEqual((root_p / "cad2sim_offline.html").read_bytes(), html_bytes_before)
            self.assertEqual(hub_p.ws.list_runs(), runs_before)

            # Budget exhaustion truncation test (max_candidates=2 with 4 total candidates)
            exp_b = exp.create_experiment(
                hub_s,
                name="预算截断测试",
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 2, "max_solves": 10, "max_workers": 1},
            )
            eid_b = exp_b["experiment_id"]
            prop_b = exp.propose_candidates(hub_s, eid_b, proposals, request_id="req-budget-1")
            # Idempotent replay of exact same request_id
            prop_b_dup = exp.propose_candidates(hub_s, eid_b, proposals, request_id="req-budget-1")
            self.assertTrue(prop_b_dup.get("idempotent_replay"))

            st_b = exp.run_experiment_queue(hub_s, eid_b, max_workers=1)
            self.assertEqual(st_b["stop_reason"], "budget_exhausted")
            self.assertEqual(st_b["counts"]["completed"], 2)
            self.assertEqual(st_b["counts"]["queued"], 2)

            # Pause, tamper trace_digest on a completed attempt, and verify resume quarantines & requeues ONLY the tampered one
            p_st = exp.pause_experiment(hub_s, eid_b, expected_version=st_b["version"])
            self.assertEqual(p_st["status"], "paused")
            with self.assertRaises(exp.ExperimentError) as ctx_err:
                exp.run_experiment_queue(hub_s, eid_b)
            self.assertEqual(ctx_err.exception.code, "experiment_paused")

            # Tamper the baseline attempt's trace JSON (valid JSON, wrong KPIs -> trace_digest mismatch!)
            tampered_aid = _att(exp.load_experiment_state(hub_s.ws, eid_b), "cand-baseline")["attempt_id"]
            tr_path = exp.experiment_dir(hub_s.ws, eid_b) / "candidates" / "attempts" / f"{tampered_aid}.trace.json"
            tr_obj = json.loads(tr_path.read_text(encoding="utf-8"))
            tr_obj["duration_s"] = 999999.0
            tr_path.write_text(json.dumps(tr_obj, ensure_ascii=False), encoding="utf-8")

            r_st = exp.resume_experiment(hub_s, eid_b, expected_version=p_st["version"])
            self.assertIn(tampered_aid, r_st["quarantined_attempts"])
            self.assertIn("cand-baseline", r_st["requeued_candidates"])
            self.assertTrue((exp.experiment_dir(hub_s.ws, eid_b) / "artifacts" / "quarantine" / f"{tampered_aid}.trace.json.corrupt").is_file())


if __name__ == "__main__":
    unittest.main()
