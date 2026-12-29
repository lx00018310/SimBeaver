"""PLAN-5 Batch 4 (P6 + P7 + P8) verification tests:
- P6: Deterministic multi-round layered optimization, Round 2 dependence on Round 1, verification_seeds separation,
      pause/resume exact determinism, stop reasons (budget_exhausted, stagnation, target_met_first_feasible).
- P7: Hand-calculated Pareto front (ties, dominated removal, physically invalid exclusion, infeasible separation,
      missing cost/energy never coerced to 0), Layer A -> Layer B gating, integer/step bounds, boundary backtest.
- P8: Controlled declarative strategy extensions (weighted_score), no-decision-diff guard, unapproved/timeout sandbox
      refusal, sanitized capability card distillation with customer-leakage guard & zero global catalog mutation.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import experiments as exp
from cad2sim.kernel.optimization import (
    compare_experiment,
    compute_pareto_front,
    optimize_experiment,
)
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.strategies.policies import (
    StrategyViolationError,
    create_strategy_extension,
    distill_strategy_card,
)
from cad2sim.recipes.runner import CATALOG_PATH
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_synthetic_dual_line_shipping_project


class TestPlan5P6P7P8OptimizationParetoExtensions(unittest.TestCase):
    def test_p6_multi_round_dependence_verification_seeds_stop_reasons_and_resume_determinism(self) -> None:
        with TemporaryDirectory() as tmp:
            # 1. Full 2-round Layer A optimization + verification_seeds separation
            root1 = Path(tmp) / "p6_full"
            hub1 = Cad2SimHub(build_synthetic_dual_line_shipping_project(root1))
            created = exp.create_experiment(
                hub1,
                name="P6 多轮依赖与独立复核种子测试",
                baseline_strategy="palletizing-priority",
                scenarios=[{"scenario_id": "noisy", "profile": "baseline", "service_noise": 0.05, "weight": 1.0}],
                seeds=[1, 2],
                verification_seeds=[101, 102],
                budget={
                    "max_candidates": 8,
                    "max_solves": 40,
                    "max_wall_seconds": 180.0,
                    "max_workers": 1,
                    "reserve_verification_solves": 10,
                    "patience_rounds": 3,
                },
            )
            eid1 = created["experiment_id"]
            res1 = optimize_experiment(hub1, eid1, max_rounds=2)
            hist = res1["comparison"]["coverage"]["round_history"]
            phases = [h["phase"] for h in hist]
            self.assertIn("layer_a_single_factor", phases)
            self.assertIn("layer_a_combine_refine", phases)

            # Verify Round 2 parent_refs strictly point to Round 1 completed candidates!
            r1_ids = set(next(h for h in hist if h["phase"] == "layer_a_single_factor")["proposed_candidate_ids"])
            r2_entry = next(h for h in hist if h["phase"] == "layer_a_combine_refine")
            self.assertTrue(r1_ids)
            if r2_entry["proposed_candidate_ids"]:
                self.assertTrue(
                    any(pid in r1_ids for pid in r2_entry["parent_refs"]),
                    f"Round 2 parents {r2_entry['parent_refs']} must depend on Round 1 {r1_ids}",
                )

            # Verify verification_seeds were evaluated separately and small_sample_caveat is attached
            self.assertTrue(res1["verification_candidates"])
            base_summ = res1["comparison"]["baseline_summary"]
            self.assertIsNotNone(base_summ["verification"])
            self.assertEqual(base_summ["verification"]["verification_seeds"], [101, 102])
            self.assertIsNotNone(base_summ["verification"]["small_sample_caveat"])

            # 2. Pause / Resume Determinism on the SAME frozen project snapshot:
            # Experiment A runs 2 rounds continuously; Experiment B runs 1 round -> pause -> resume -> round 2.
            root_a = Path(tmp) / "p6_det_same"
            hub_a = Cad2SimHub(build_synthetic_dual_line_shipping_project(root_a))
            common_budget = {"max_candidates": 9, "max_solves": 30, "max_wall_seconds": 120.0, "max_workers": 1}

            ea = exp.create_experiment(hub_a, name="连续两轮", baseline_strategy="palletizing-priority", seeds=[7], budget=common_budget)
            eb = exp.create_experiment(hub_a, name="暂停恢复两轮", baseline_strategy="palletizing-priority", seeds=[7], budget=common_budget)

            out_a = optimize_experiment(hub_a, ea["experiment_id"], max_rounds=2)

            # Run only round 1 on B, pause, resume, then continue to round 2
            optimize_experiment(hub_a, eb["experiment_id"], max_rounds=1)
            st_b1 = exp.pause_experiment(hub_a, eb["experiment_id"])
            self.assertEqual(st_b1["status"], "paused")
            with self.assertRaises(exp.ExperimentError):
                optimize_experiment(hub_a, eb["experiment_id"], max_rounds=2)
            exp.resume_experiment(hub_a, eb["experiment_id"])
            out_b = optimize_experiment(hub_a, eb["experiment_id"], max_rounds=2)

            # Exact same set of evaluated canonical configs (byte-for-byte digest match!) and identical metrics!
            digs_a = sorted(exp.load_experiment_state(hub_a.ws, ea["experiment_id"])["canonical_index"].keys())
            digs_b = sorted(exp.load_experiment_state(hub_a.ws, eb["experiment_id"])["canonical_index"].keys())
            self.assertEqual(digs_a, digs_b)
            self.assertEqual(
                out_a["comparison"]["recommendations"]["recommended"]["deltas_vs_baseline"],
                out_b["comparison"]["recommendations"]["recommended"]["deltas_vs_baseline"],
            )

            # 3. Stop reasons: target_met_first_feasible & budget_exhausted & stagnation
            e_first = exp.create_experiment(
                hub_a,
                baseline_strategy="palletizing-priority",
                goal_constraints=[{"metric_id": "system_clear_s", "op": "<=", "value": 99999.0, "unit": "s"}],
                budget={"max_candidates": 10, "max_solves": 20, "stop_on_first_feasible": True},
            )
            r_first = optimize_experiment(hub_a, e_first["experiment_id"], max_rounds=3)
            self.assertEqual(r_first["stop_reason"], "target_met_first_feasible")
            self.assertEqual(r_first["status"]["counts"]["completed"], 1)

            e_tiny = exp.create_experiment(
                hub_a,
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 2, "max_solves": 4},
            )
            r_tiny = optimize_experiment(hub_a, e_tiny["experiment_id"], max_rounds=3)
            self.assertEqual(r_tiny["stop_reason"], "budget_exhausted")
            self.assertEqual(r_tiny["status"]["counts"]["completed"], 2)

            e_stag = exp.create_experiment(
                hub_a,
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 6, "max_solves": 20, "patience_rounds": 1, "min_improvement": 1e9},
            )
            r_stag = optimize_experiment(hub_a, e_stag["experiment_id"], max_rounds=3)
            self.assertEqual(r_stag["stop_reason"], "stagnation")

    def test_p7_hand_calculated_pareto_and_layer_b_bounds_and_missing_cost_energy(self) -> None:
        # 1. Exact hand-calculated Pareto matrix verification
        objectives = [
            {"metric_id": "system_clear_s", "direction": "min", "unit": "s", "tolerance": 1e-6, "priority": 1},
            {"metric_id": "total_agv_count", "direction": "min", "unit": "count", "tolerance": 1e-6, "priority": 2},
            {"metric_id": "total_cost", "direction": "min", "unit": "CNY", "tolerance": 1e-6, "priority": 3},
        ]

        def _row(cid: str, t: float, agv: int, cost: float | None, *, valid: str = "pass", feas: str = "pass") -> dict:
            return {
                "candidate_id": cid,
                "physically_valid": valid,
                "business_feasible": feas,
                "metrics": {
                    "system_clear_s": {"value": t},
                    "total_agv_count": {"value": agv},
                    "total_cost": {"value": cost},
                },
                "missing_objectives": ["total_cost"] if cost is None else [],
                "incomplete_comparison_reason": "缺少 total_cost" if cost is None else None,
            }

        matrix = [
            _row("C1", 100.0, 10, 500.0),  # feasible, fastest -> Pareto!
            _row("C2", 120.0, 8, 400.0),   # feasible, fewer AGVs & cheaper -> Pareto!
            _row("C3", 120.0, 8, 400.0),   # feasible, exact tie with C2 -> MUST ALSO stay in Pareto!
            _row("C4", 130.0, 10, 600.0),  # dominated by C1 and C2 -> excluded from Pareto!
            _row("C5", 80.0, 6, 300.0, valid="fail"),  # physically invalid -> MUST NEVER enter Pareto or dominate anyone!
            _row("C6", 90.0, 7, None),     # missing cost -> MUST NOT dominate C1/C2/C3 as if cost==0!
            _row("C7", 95.0, 9, 450.0, feas="fail"),   # valid but infeasible -> separate infeasible Pareto set!
        ]
        pf = compute_pareto_front(matrix, objectives)

        # C1, C2, C3, C6 are non-dominated among feasible valid candidates; C4 is dominated; C5 & C7 excluded from feasible front!
        self.assertEqual(set(pf["feasible_pareto_ids"]), {"C1", "C2", "C3", "C6"})
        self.assertNotIn("C4", pf["feasible_pareto_ids"])
        self.assertNotIn("C5", pf["all_valid_pareto_ids"])
        self.assertEqual(pf["infeasible_pareto_ids"], ["C7"])
        # C6 missing cost MUST NOT dominate C1, C2, or C3!
        for cid in ("C1", "C2", "C3"):
            self.assertNotIn("C6", pf["dominated_by"].get(cid, []))
        self.assertEqual([x["candidate_id"] for x in pf["incomplete_comparison_candidates"]], ["C6"])

        # 2. Live Layer A -> Layer B optimization, strict bounds enforcement, no-cost/no-energy vs cost/energy models
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "p7_layered"
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            # Case 2A: Layer B NOT authorized -> must refuse include_layer_b=True
            e_no_b = exp.create_experiment(hub, baseline_strategy="palletizing-priority")
            r_refuse = cat.call_tool(
                "optimize_experiment",
                {"experiment_id": e_no_b["experiment_id"], "include_layer_b": True},
                ctx,
            )
            self.assertEqual(r_refuse["status"], "failed")

            # Case 2B: Layer B authorized with integer AGV count + palletizer BPM, WITHOUT cost/energy models
            e_b = exp.create_experiment(
                hub,
                name="P7 分层与无成本能耗模型验证",
                baseline_strategy="palletizing-priority",
                goal_constraints=[{"metric_id": "system_clear_s", "op": "<=", "value": 800.0, "unit": "s"}],
                allowed_changes={
                    "layer_a_strategy": {"hooks": ["admission", "lane_release"]},
                    "layer_b_resources": {
                        "enabled": True,
                        "fields": [
                            {"field": "params.agv.count", "value_type": "integer", "min": 5, "max": 6, "step": 1, "unit": "count"},
                            {"field": "params.equipment.palletizer_bpm", "value_type": "number", "min": 12, "max": 14, "step": 2, "unit": "bpm"},
                        ],
                    },
                },
                budget={"max_candidates": 12, "max_solves": 30, "max_wall_seconds": 180.0},
            )
            eid_b = e_b["experiment_id"]

            # Reject continuous float on integer resource field & out-of-bounds value
            bad_props = exp.propose_candidates(
                hub,
                eid_b,
                [
                    {"layer": "B_resource", "resource_overrides": {"params.agv.count": 5.5}},
                    {"layer": "B_resource", "resource_overrides": {"params.agv.count": 9}},
                ],
            )
            self.assertEqual(len(bad_props["rejected"]), 2)
            self.assertEqual(len(bad_props["accepted"]), 0)

            opt_res = optimize_experiment(hub, eid_b, max_rounds=4)
            cmp = opt_res["comparison"]
            self.assertGreater(cmp["layer_a_report"]["valid"], 0)
            self.assertGreater(cmp["layer_b_report"]["valid"], 0)
            self.assertIsNotNone(cmp["layer_b_report"]["marginal_gain_over_best_layer_a"])
            # Missing cost/energy models MUST NOT fabricate 0!
            self.assertFalse(cmp["recommendations"]["min_cost_feasible"]["available"])
            self.assertFalse(cmp["recommendations"]["min_energy_feasible"]["available"])
            self.assertIsNone(cmp["baseline_summary"]["metrics"]["total_cost"]["value"])
            self.assertIsNone(cmp["baseline_summary"]["metrics"]["energy_kwh"]["value"])

            # Case 2C: Provide explicit cost & energy models -> measured values & recommendations produced
            e_ce = exp.create_experiment(
                hub,
                name="P7 含成本能耗模型验证",
                baseline_strategy="palletizing-priority",
                goal_constraints=[{"metric_id": "system_clear_s", "op": "<=", "value": 900.0, "unit": "s"}],
                objectives=[
                    {"metric_id": "system_clear_s", "direction": "min", "unit": "s", "priority": 1},
                    {"metric_id": "total_cost", "direction": "min", "unit": "CNY", "priority": 2},
                    {"metric_id": "energy_kwh", "direction": "min", "unit": "kWh", "priority": 3},
                ],
                allowed_changes={
                    "layer_a_strategy": {"hooks": ["lane_release"]},
                    "layer_b_resources": {
                        "enabled": True,
                        "fields": [
                            {"field": "params.agv.count", "value_type": "integer", "min": 5, "max": 6, "step": 1, "unit": "count"},
                        ],
                        "cost_model": {"currency": "CNY", "period": "capital", "unit_costs": {"params.agv.count": 150000}},
                        "energy_model": {"agv_kw": 1.2, "agv_idle_kw": 0.1},
                    },
                },
                budget={"max_candidates": 8, "max_solves": 20},
            )
            opt_ce = optimize_experiment(hub, e_ce["experiment_id"], max_rounds=3)
            cmp_ce = opt_ce["comparison"]
            self.assertTrue(cmp_ce["recommendations"]["min_cost_feasible"]["available"])
            self.assertTrue(cmp_ce["recommendations"]["min_energy_feasible"]["available"])
            self.assertGreater(cmp_ce["baseline_summary"]["metrics"]["total_cost"]["value"], 0)
            self.assertGreater(cmp_ce["baseline_summary"]["metrics"]["energy_kwh"]["value"], 0)

    def test_p8_controlled_extensions_no_diff_guard_sandbox_refusal_and_sanitized_distillation(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "p8_ext_proj"
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}
            catalog_hash_before = hashlib.sha256(CATALOG_PATH.read_bytes()).hexdigest()

            proposal_doc = {
                "problem": "入场即占线叠加固定按号入场造成高装车线占用与余料反复回库",
                "hypothesis": "以加权打分综合余料复用与订单体量并配合首托就绪延迟占线可改变调度决策",
                "tunable_hooks": ["admission", "lane_release"],
                "expected_change": "缩短装车线空等时间并改变入场次序",
                "failure_risk": "WIP 缓冲极小时延迟占线可能触发反压",
                "test_scenarios": ["synthetic_dual_line_shipping"],
            }

            # 1. Unapproved arbitrary sandbox code MUST be rejected!
            bad_sandbox = cat.call_tool(
                "create_strategy_extension",
                {
                    "strategy_id": "unsafe-code-ext",
                    "name": "未授权代码插件",
                    "proposal": proposal_doc,
                    "policies": {"admission_policy": "largest_first"},
                    "execution_policy": "approved_local_sandbox",
                    "approved_by_user": False,
                    "sandbox_script": "print('hi')",
                },
                ctx,
            )
            self.assertEqual(bad_sandbox["status"], "failed")

            # 2. Approved sandbox script that hangs MUST be killed by timeout & rejected!
            timeout_sandbox = cat.call_tool(
                "create_strategy_extension",
                {
                    "strategy_id": "slow-sandbox-ext",
                    "name": "超时沙箱插件",
                    "proposal": proposal_doc,
                    "policies": {"admission_policy": "largest_first"},
                    "execution_policy": "approved_local_sandbox",
                    "approved_by_user": True,
                    "sandbox_script": "import time; time.sleep(5)",
                    "sandbox_timeout_s": 0.6,
                },
                ctx,
            )
            self.assertEqual(timeout_sandbox["status"], "failed")

            # 3. Valid declarative weighted_score + first_pallet_ready extension
            ok_ext = cat.call_tool(
                "create_strategy_extension",
                {
                    "strategy_id": "custom-weighted-reuse",
                    "name": "余料加权联合首托放线策略",
                    "version": "1.0.0",
                    "proposal": proposal_doc,
                    "policies": {
                        "admission_policy": "weighted_score",
                        "admission_weights": {"boxes": -1.5, "sku_overlap_ratio": -80.0, "dispatch_reuse_boxes": -5.0},
                        "lane_release_policy": "first_pallet_ready",
                    },
                    "supported_engines": ["dual_line_shipping"],
                },
                ctx,
            )
            self.assertEqual(ok_ext["status"], "ok")
            self.assertEqual(ok_ext["data"]["scope"], "project_local")

            # Same version with different content must be rejected (version immutability)
            dup_ver = cat.call_tool(
                "create_strategy_extension",
                {
                    "strategy_id": "custom-weighted-reuse",
                    "name": "冲突版本",
                    "version": "1.0.0",
                    "proposal": proposal_doc,
                    "policies": {"admission_policy": "smallest_first"},
                    "supported_engines": ["dual_line_shipping"],
                },
                ctx,
            )
            self.assertEqual(dup_ver["status"], "failed")

            # 4. Also create a no-op alias strategy (renaming default without altering any decision)
            noop_ext = cat.call_tool(
                "create_strategy_extension",
                {
                    "strategy_id": "renamed-default-noop",
                    "name": "仅改名默认策略反例",
                    "version": "1.0.0",
                    "proposal": proposal_doc,
                    "policies": {"base_algorithm": "palletizing"},
                    "supported_engines": ["dual_line_shipping"],
                },
                ctx,
            )
            self.assertEqual(noop_ext["status"], "ok")

            # Run both in a frozen experiment
            e = exp.create_experiment(hub, name="P8 扩展验证", baseline_strategy="palletizing-priority")
            eid = e["experiment_id"]
            p = exp.propose_candidates(
                hub,
                eid,
                [
                    {"layer": "A_strategy", "strategy": "custom-weighted-reuse", "hypothesis": "检验真实新策略决策差异"},
                    {"layer": "A_strategy", "strategy": "renamed-default-noop", "hypothesis": "检验仅改名伪新策略拦截"},
                ],
            )
            self.assertEqual(len(p["accepted"]), 2)
            exp.run_experiment_queue(hub, eid)
            cmp = compare_experiment(hub, eid)

            real_cid = p["accepted"][0]["candidate_id"]
            noop_cid = p["accepted"][1]["candidate_id"]
            by_id = {c["candidate_id"]: c for c in cmp["ranked_valid_candidates"]}
            self.assertGreater(by_id[real_cid]["hook_changed_decisions"], 0)
            self.assertFalse(by_id[real_cid]["no_decision_diff"])
            self.assertEqual(by_id[noop_cid]["hook_changed_decisions"], 0)
            self.assertTrue(by_id[noop_cid]["no_decision_diff"])

            # 5. Distilling the no-op renamed strategy MUST be rejected!
            distill_noop = cat.call_tool(
                "distill_strategy",
                {
                    "experiment_id": eid,
                    "candidate_id": noop_cid,
                    "capability_id": "cap-noop-bad",
                    "title_zh": "无效伪策略",
                    "applicable_conditions": ["双线出货"],
                    "non_applicable_conditions": ["单输送线"],
                    "parameter_ranges": {},
                    "maintenance_cost_note": "低",
                    "negative_case_evidence": {"description": "无差异"},
                    "second_topology_evidence": {"topology": "conveyor", "result": "unsupported"},
                    "legacy_regression_verified": True,
                },
                ctx,
            )
            self.assertEqual(distill_noop["status"], "failed")

            # 6. Distilling with leaked project name / source filename / path MUST be blocked!
            distill_leak = cat.call_tool(
                "distill_strategy",
                {
                    "experiment_id": eid,
                    "candidate_id": real_cid,
                    "capability_id": "cap-leaked-bad",
                    "title_zh": "含私有路径与工程名的错误卡片 p8_ext_proj",
                    "applicable_conditions": ["来自 orders_vehicle.xlsx 的数据"],
                    "non_applicable_conditions": ["C:\\Users\\admin\\secret"],
                    "parameter_ranges": {},
                    "maintenance_cost_note": "低",
                    "negative_case_evidence": {"description": "紧缺 WIP 下会触发反压"},
                    "second_topology_evidence": {"topology": "conveyor", "result": "lane_release unsupported"},
                    "legacy_regression_verified": True,
                },
                ctx,
            )
            self.assertEqual(distill_leak["status"], "failed")

            # 7. Clean sanitized distillation succeeds as candidate draft and NEVER touches global catalog.json!
            distill_ok = cat.call_tool(
                "distill_strategy",
                {
                    "experiment_id": eid,
                    "candidate_id": real_cid,
                    "capability_id": "cap-weighted-reuse-first-pallet",
                    "version": "1.0.0",
                    "title_zh": "余料加权排序联合首托就绪延迟占线策略",
                    "applicable_conditions": ["具备独立 WIP 成品缓冲的双线混合出货场景"],
                    "non_applicable_conditions": ["无 WIP 缓冲或仅单输送段拓扑"],
                    "parameter_ranges": {"admission_weights.boxes": [-5.0, 5.0]},
                    "maintenance_cost_note": "纯声明式策略组合，无新增外部依赖",
                    "negative_case_evidence": {"description": "在 wip_slots=1 且 100% 齐套无超时时会触发物理死锁"},
                    "second_topology_evidence": {"topology": "conveyor", "result": "lane_release 明确返回 unsupported"},
                    "legacy_regression_verified": True,
                    "synthetic_examples": [{"name": "通用双线混合出货脱敏夹具 A", "trucks": 8}],
                },
                ctx,
            )
            self.assertEqual(distill_ok["status"], "ok")
            self.assertEqual(distill_ok["data"]["state"], "candidate")
            self.assertFalse(distill_ok["data"]["global_catalog_modified"])
            self.assertTrue(Path(distill_ok["data"]["saved_path"]).is_file())
            self.assertEqual(hashlib.sha256(CATALOG_PATH.read_bytes()).hexdigest(), catalog_hash_before)


if __name__ == "__main__":
    unittest.main()
