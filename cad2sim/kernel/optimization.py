"""Deterministic Explainable Layered Optimizer (P6) & Multi-Objective Pareto Selector (P7).

Strict decoupling guarantees:
- Optimizer ONLY proposes valid overrides via core/experiments.propose_candidates and runs via run_experiment_queue.
- Optimizer NEVER mutates confirmed design, formal runs, or root HTML, and NEVER increases Layer B bounds.
- Hard constraints & physical validity ALWAYS take precedence over objectives.
- Unknown/null metrics (cost, energy, etc.) are NEVER coerced to 0 and NEVER dominate measured candidates.
"""

from __future__ import annotations

import copy
import itertools
import statistics
import time
from typing import Any

from cad2sim.core import experiments as exp
from cad2sim.core import model
from cad2sim.plugins.strategies.policies import (
    ALL_HOOKS,
    ENGINE_HOOK_MATRIX,
    infer_engine_mode,
)


def _check_goal_op(val: Any, op: str, target: Any) -> bool:
    if val is None:
        return False
    if isinstance(target, bool):
        return bool(val) == target if op == "==" else False
    try:
        fv = float(val)
        ft = float(target)
    except (TypeError, ValueError):
        return False
    if op == "<=":
        return fv <= ft + 1e-9
    if op == "<":
        return fv < ft - 1e-9
    if op == ">=":
        return fv >= ft - 1e-9
    if op == ">":
        return fv > ft + 1e-9
    if op == "==":
        return abs(fv - ft) <= 1e-9
    return False


def _metric_value_from_attempt(att: dict[str, Any], metric_id: str) -> tuple[Any, dict[str, Any] | None]:
    m = (att.get("metrics") or {}).get(metric_id)
    if not isinstance(m, dict):
        return None, None
    return m.get("value"), m


def aggregate_candidate_summary(
    spec: dict[str, Any],
    state: dict[str, Any],
    cand_id: str,
    *,
    scenarios: list[str] | None = None,
    seeds: list[int] | None = None,
) -> dict[str, Any]:
    """Aggregate all attempts of a candidate over a comparable (scenarios, seeds) slice."""
    cand = state["candidates"][cand_id]
    target_scenarios = list(scenarios or [s["scenario_id"] for s in spec["scenarios"]])
    target_seeds = [int(s) for s in (seeds or spec["seeds"])]

    expected_keys = [(sc, sd) for sc in target_scenarios for sd in target_seeds]
    attempts: list[dict[str, Any]] = []
    missing_pairs: list[list[Any]] = []
    for sc, sd in expected_keys:
        aid = f"att-{cand_id}-{sc}-s{sd}"
        att = state["attempts"].get(aid)
        if att is None:
            missing_pairs.append([sc, sd])
        else:
            attempts.append(att)

    total_expected = len(expected_keys)
    ok_attempts = [a for a in attempts if a.get("status") == "ok" and a.get("physically_valid") == "pass"]

    if cand.get("status") in ("invalid", "unsupported", "failed"):
        physically_valid = "fail"
    elif not expected_keys or len(attempts) < total_expected:
        physically_valid = "unverified"
    elif len(ok_attempts) == total_expected:
        physically_valid = "pass"
    else:
        physically_valid = "fail"

    # Evaluate goal constraints per attempt
    goals = list(spec.get("goal_constraints") or [])
    goal_eval_per_attempt: list[dict[str, Any]] = []
    feasible_attempts = 0
    weights = {sc["scenario_id"]: float(sc.get("weight", 1)) for sc in spec["scenarios"]}
    soft_penalty = 0.0
    for att in attempts:
        att_ok = att.get("status") == "ok" and att.get("physically_valid") == "pass"
        g_checks = []
        if att.get("business_feasible") == "fail":
            att_ok = False
        for g in goals:
            val, _ = _metric_value_from_attempt(att, g["metric_id"])
            passed = _check_goal_op(val, g["op"], g["value"])
            g_checks.append(
                {
                    "metric_id": g["metric_id"],
                    "op": g["op"],
                    "target": g["value"],
                    "actual": val,
                    "unit": g["unit"],
                    "passed": passed,
                }
            )
            if not passed:
                if g.get("hard", True):
                    att_ok = False
                else:
                    soft_penalty += weights[att["scenario_id"]]
        if att_ok:
            feasible_attempts += 1
        goal_eval_per_attempt.append(
            {
                "attempt_id": att["attempt_id"],
                "scenario_id": att["scenario_id"],
                "seed": att["seed"],
                "feasible": att_ok,
                "checks": g_checks,
            }
        )

    if physically_valid != "pass":
        business_feasible = "fail" if physically_valid == "fail" else "unverified"
    elif feasible_attempts == total_expected:
        business_feasible = "pass"
    else:
        business_feasible = "fail"

    # Aggregate metrics across ok_attempts (never turning None into 0!)
    all_metric_ids: list[str] = []
    for o in spec.get("objectives") or []:
        if o["metric_id"] not in all_metric_ids:
            all_metric_ids.append(o["metric_id"])
    for a in ok_attempts:
        for mid in (a.get("metrics") or {}):
            if mid not in all_metric_ids:
                all_metric_ids.append(mid)

    agg_metrics: dict[str, dict[str, Any]] = {}
    per_scenario: dict[str, dict[str, Any]] = {}
    for mid in all_metric_ids:
        vals: list[float] = []
        sample_weights = []
        unit = "unknown"
        direction = "info"
        missing_reasons: list[str] = []
        for a in ok_attempts:
            v, meta = _metric_value_from_attempt(a, mid)
            if meta:
                unit = meta.get("unit", unit)
                direction = meta.get("direction", direction)
                if meta.get("missing_reason"):
                    missing_reasons.append(meta["missing_reason"])
            if v is None or isinstance(v, bool):
                continue
            vals.append(float(v))
            sample_weights.append(weights[a["scenario_id"]])
        if not vals:
            agg_metrics[mid] = {
                "metric_id": mid,
                "value": None,
                "mean": None,
                "std": None,
                "worst": None,
                "min": None,
                "max": None,
                "unit": unit,
                "direction": direction,
                "sample_count": 0,
                "expected_count": total_expected,
                "missing_reason": missing_reasons[0] if missing_reasons else "无有效实测样本（不填零）",
            }
        else:
            mean_v = round(statistics.fmean(vals, weights=sample_weights), 4)
            std_v = round(statistics.pstdev(vals), 4) if len(vals) > 1 else 0.0
            worst_v = max(vals) if direction == "min" else min(vals)
            agg_metrics[mid] = {
                "metric_id": mid,
                "value": mean_v,
                "mean": mean_v,
                "std": std_v,
                "worst": round(worst_v, 4),
                "min": round(min(vals), 4),
                "max": round(max(vals), 4),
                "unit": unit,
                "direction": direction,
                "sample_count": len(vals),
                "expected_count": total_expected,
                "missing_reason": None if len(vals) == total_expected else "部分样本缺失",
            }

    # Per-scenario breakdown
    for sc in target_scenarios:
        sc_atts = [a for a in ok_attempts if a["scenario_id"] == sc]
        sc_m = {}
        for o in spec.get("objectives") or []:
            mid = o["metric_id"]
            svals = [
                float(v)
                for a in sc_atts
                for v, _ in [_metric_value_from_attempt(a, mid)]
                if v is not None and not isinstance(v, bool)
            ]
            sc_m[mid] = round(statistics.fmean(svals), 4) if svals else None
        per_scenario[sc] = {
            "completed": len(sc_atts),
            "expected": len(target_seeds),
            "metrics": sc_m,
        }

    # Hook telemetry & no-decision-diff detection (P8)
    total_hook_inv = sum(int((a.get("hook_stats") or {}).get("total_invocations", 0)) for a in ok_attempts)
    total_hook_chg = sum(int((a.get("hook_stats") or {}).get("total_changed", 0)) for a in ok_attempts)
    no_decision_diff = (
        cand.get("layer") == "A_strategy"
        and physically_valid == "pass"
        and not cand.get("resource_overrides")
        and total_hook_chg == 0
        and cand.get("strategy") != spec["baseline"]["strategy"]
    )

    # Verification seeds summary if available
    ver_seeds = [int(s) for s in (spec.get("verification_seeds") or [])]
    ver_summary = None
    if ver_seeds:
        ver_atts = [
            state["attempts"][f"att-{cand_id}-{sc}-s{sd}"]
            for sc in target_scenarios
            for sd in ver_seeds
            if f"att-{cand_id}-{sc}-s{sd}" in state["attempts"]
        ]
        if ver_atts:
            ver_ok = [a for a in ver_atts if a.get("status") == "ok" and a.get("physically_valid") == "pass"]
            ver_feas = 0
            for a in ver_ok:
                ok_g = a.get("business_feasible") != "fail" and all(
                    _check_goal_op(_metric_value_from_attempt(a, g["metric_id"])[0], g["op"], g["value"])
                    for g in goals if g.get("hard", True)
                )
                if ok_g:
                    ver_feas += 1
            ver_m = {}
            for o in spec.get("objectives") or []:
                mid = o["metric_id"]
                vv = [
                    float(v)
                    for a in ver_ok
                    for v, _ in [_metric_value_from_attempt(a, mid)]
                    if v is not None and not isinstance(v, bool)
                ]
                if vv:
                    ver_m[mid] = {
                        "mean": round(statistics.fmean(vv), 4),
                        "std": round(statistics.pstdev(vv), 4) if len(vv) > 1 else 0.0,
                        "worst": round(max(vv) if o["direction"] == "min" else min(vv), 4),
                    }
            ver_summary = {
                "verification_seeds": ver_seeds,
                "completed": len(ver_ok),
                "expected": len(target_scenarios) * len(ver_seeds),
                "feasible_count": ver_feas,
                "metrics": ver_m,
                "small_sample_caveat": (
                    "复核种子样本数小于 5，仅作配对复核，不宣称统计显著"
                    if len(ver_seeds) < 5
                    else None
                ),
            }

    # Missing objective flags
    missing_objs = [
        o["metric_id"]
        for o in (spec.get("objectives") or [])
        if (agg_metrics.get(o["metric_id"]) or {}).get("value") is None
    ]

    return {
        "candidate_id": cand_id,
        "layer": cand.get("layer"),
        "round": cand.get("round", 0),
        "parent_candidate_id": cand.get("parent_candidate_id"),
        "status": cand.get("status"),
        "strategy": cand.get("strategy"),
        "strategy_version": cand.get("strategy_version"),
        "strategy_digest": cand.get("strategy_digest"),
        "strategy_params": cand.get("strategy_params") or {},
        "rule_overrides": cand.get("rule_overrides") or {},
        "resource_overrides": cand.get("resource_overrides") or {},
        "changed_fields": cand.get("changed_fields") or [],
        "hypothesis": cand.get("hypothesis") or "",
        "rationale": cand.get("rationale") or "",
        "rejection_reason": cand.get("rejection_reason"),
        "physically_valid": physically_valid,
        "business_feasible": business_feasible,
        "feasible_attempts": feasible_attempts,
        "soft_penalty": soft_penalty,
        "total_attempts": total_expected,
        "missing_pairs": missing_pairs,
        "attempt_ids": [a["attempt_id"] for a in attempts],
        "run_ids": [a.get("run_id") for a in attempts if a.get("run_id")],
        "internal_solves": sum(int(a.get("internal_solves", 0)) for a in attempts),
        "wall_seconds": round(sum(float(a.get("wall_seconds", 0.0)) for a in attempts), 4),
        "metrics": agg_metrics,
        "per_scenario": per_scenario,
        "goal_evaluations": goal_eval_per_attempt,
        "missing_objectives": missing_objs,
        "incomplete_comparison_reason": (
            f"缺少目标值 {', '.join(missing_objs)}，不按零值参与缺失目标的支配比较"
            if missing_objs
            else None
        ),
        "hook_invocations": total_hook_inv,
        "hook_changed_decisions": total_hook_chg,
        "no_decision_diff": no_decision_diff,
        "verification": ver_summary,
        "small_sample_caveat": (
            "确定性单次或少样本配对比较，不虚构统计置信区间"
            if len(target_seeds) < 5
            else None
        ),
    }


def _dominates(
    a: dict[str, Any],
    b: dict[str, Any],
    objectives: list[dict[str, Any]],
) -> bool:
    """Return True iff candidate `a` Pareto-dominates `b` over objectives.

    Rules (PLAN-5 P7):
    - Only physically_valid == 'pass' candidates may dominate or be compared.
    - Missing/None objective value on `a` where `b` has a measured value PREVENTS `a` from dominating `b`
      (missing data can never masquerade as 0 or beat real measurements!).
    - On all shared non-null objectives, `a` must be no worse than `b` within `tolerance`,
      and strictly better than `b` (beyond `tolerance`) on at least one objective.
    """
    if a.get("physically_valid") != "pass" or b.get("physically_valid") != "pass":
        return False

    strictly_better = False
    comparable_count = 0
    for obj in objectives:
        mid = obj["metric_id"]
        direction = obj["direction"]
        tol = float(obj.get("tolerance", 1e-9))
        va = (a.get("metrics") or {}).get(mid, {}).get("value")
        vb = (b.get("metrics") or {}).get(mid, {}).get("value")

        if va is None and vb is None:
            continue
        if va is None and vb is not None:
            # Missing measurement on `a` cannot dominate measured `b`
            return False
        if va is not None and vb is None:
            return False

        comparable_count += 1
        fa, fb = float(va), float(vb)
        if direction == "min":
            if fa > fb + tol:
                return False
            if fa < fb - tol:
                strictly_better = True
        else:  # max
            if fa < fb - tol:
                return False
            if fa > fb + tol:
                strictly_better = True

    return comparable_count > 0 and strictly_better


def compute_pareto_front(
    summaries: list[dict[str, Any]],
    objectives: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute exact non-dominated Pareto sets, strictly excluding physically invalid candidates.

    Handles ties (equivalent solutions all remain non-dominated) and missing objective values safely.
    """
    valid = [s for s in summaries if s.get("physically_valid") == "pass"]
    feasible = [s for s in valid if s.get("business_feasible") == "pass"]
    infeasible = [s for s in valid if s.get("business_feasible") != "pass"]

    def _front(pool: list[dict[str, Any]]) -> tuple[list[str], dict[str, list[str]]]:
        non_dom: list[str] = []
        dominated_by: dict[str, list[str]] = {}
        for cand in pool:
            cid = cand["candidate_id"]
            doms = [
                other["candidate_id"]
                for other in pool
                if other["candidate_id"] != cid and _dominates(other, cand, objectives)
            ]
            if doms:
                dominated_by[cid] = doms
            else:
                non_dom.append(cid)
        return non_dom, dominated_by

    feas_front, feas_dom = _front(feasible)
    infeas_front, infeas_dom = _front(infeasible)
    all_front, all_dom = _front(valid)

    return {
        "objectives": [
            {
                "metric_id": o["metric_id"],
                "direction": o["direction"],
                "unit": o["unit"],
                "tolerance": float(o.get("tolerance", 1e-9)),
                "priority": o.get("priority"),
            }
            for o in objectives
        ],
        "feasible_pareto_ids": feas_front,
        "infeasible_pareto_ids": infeas_front,
        "all_valid_pareto_ids": all_front,
        "dominated_by": all_dom,
        "feasible_dominated_by": feas_dom,
        "infeasible_dominated_by": infeas_dom,
        "incomplete_comparison_candidates": [
            {
                "candidate_id": s["candidate_id"],
                "missing_objectives": s["missing_objectives"],
                "reason": s["incomplete_comparison_reason"],
            }
            for s in valid
            if s.get("missing_objectives")
        ],
    }


def _delta_vs_baseline(
    cand: dict[str, Any],
    baseline: dict[str, Any] | None,
    metric_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Compute absolute and percentage deltas vs baseline; NEVER computes pct when baseline invalid or zero."""
    out: dict[str, dict[str, Any]] = {}
    base_valid = baseline is not None and baseline.get("physically_valid") == "pass"
    for mid in metric_ids:
        cv = (cand.get("metrics") or {}).get(mid, {}).get("value")
        bv = (baseline.get("metrics") or {}).get(mid, {}).get("value") if base_valid else None
        if not base_valid or cv is None or bv is None:
            out[mid] = {
                "candidate": cv,
                "baseline": bv,
                "abs_delta": None,
                "pct_delta": None,
                "note": "基准无效或指标缺失，不计算百分比改善" if not base_valid else "指标缺失",
            }
        else:
            diff = round(float(cv) - float(bv), 4)
            pct = round((diff / float(bv)) * 100.0, 2) if abs(float(bv)) > 1e-9 else None
            out[mid] = {
                "candidate": cv,
                "baseline": bv,
                "abs_delta": diff,
                "pct_delta": pct,
                "note": "基准分母为零，百分比标为不适用" if pct is None else None,
            }
    return out


def _resource_footprint(summary: dict[str, Any], baseline_params: dict[str, Any], baseline_rules: dict[str, Any]) -> tuple[int, float]:
    """Return (layer_b_changed_count, added_resource_units) for comparing resource parsimony."""
    ro = summary.get("resource_overrides") or {}
    if not ro:
        return (0, 0.0)
    added = 0.0
    for field, val in ro.items():
        if field.startswith("params."):
            bv = exp._get_dotted(baseline_params, field.removeprefix("params."), 0.0) or 0.0
        elif field.startswith("rules."):
            bv = baseline_rules.get(field.removeprefix("rules."), 0.0) or 0.0
        else:
            bv = 0.0
        added += max(0.0, float(val) - float(bv))
    return (len(ro), round(added, 4))


def _lexicographic_sort_key(
    summary: dict[str, Any],
    objectives: list[dict[str, Any]],
    baseline_params: dict[str, Any],
    baseline_rules: dict[str, Any],
) -> tuple:
    """Explicit priority-based deterministic ranking key (zero hidden arbitrary weights!)."""
    ordered_objs = sorted(
        enumerate(objectives),
        key=lambda x: (x[1].get("priority", 100 + x[0]), x[0]),
    )
    vals: list[tuple[int, float]] = []
    for _, obj in ordered_objs:
        v = (summary.get("metrics") or {}).get(obj["metric_id"], {}).get("value")
        if v is None:
            vals.append((1, 0.0))  # Missing value ALWAYS ranks worse than measured values!
        else:
            vals.append((0, float(v) if obj["direction"] == "min" else -float(v)))
    layer_rank = 0 if summary.get("layer") in ("baseline", "A_strategy") else 1
    res_fp = _resource_footprint(summary, baseline_params, baseline_rules)
    return (
        0 if summary.get("physically_valid") == "pass" else 1,
        0 if summary.get("business_feasible") == "pass" else 1,
        summary.get("soft_penalty", 0.0),
        *vals,
        layer_rank,
        res_fp,
        len(summary.get("changed_fields") or []),
        summary["candidate_id"],
    )


def compare_experiment(
    hub,
    experiment_id: str,
    *,
    persist: bool = True,
) -> dict[str, Any]:
    """Compute layered comparison (Baseline -> Layer A -> Layer B), exact Pareto front, and labeled recommendations."""
    ws = hub.ws
    edir = exp.experiment_dir(ws, experiment_id)
    spec = exp.load_experiment_spec(ws, experiment_id)
    state = exp.load_experiment_state(ws, experiment_id)
    snapshot = exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    freshness = exp.check_experiment_freshness(hub, experiment_id)

    objectives = list(spec.get("objectives") or [])
    obj_ids = [o["metric_id"] for o in objectives]
    base_params = snapshot.get("effective_params") or {}
    base_rules = (snapshot.get("process") or {}).get("rules") or {}

    summaries = [
        aggregate_candidate_summary(spec, state, cid)
        for cid in state["candidates"]
    ]
    by_id = {s["candidate_id"]: s for s in summaries}
    baseline = by_id.get(state["baseline_candidate_id"])

    # Attach deltas vs baseline
    for s in summaries:
        s["deltas_vs_baseline"] = _delta_vs_baseline(s, baseline, obj_ids)

    valid = [s for s in summaries if s["physically_valid"] == "pass"]
    feasible = [s for s in valid if s["business_feasible"] == "pass"]
    excluded = [s for s in summaries if s["physically_valid"] != "pass"]

    layer_a_all = [s for s in summaries if s["layer"] in ("baseline", "A_strategy")]
    layer_b_all = [s for s in summaries if s["layer"] == "B_resource"]

    layer_a_valid = [s for s in valid if s["layer"] in ("baseline", "A_strategy")]
    layer_b_valid = [s for s in valid if s["layer"] == "B_resource"]

    pareto_all = compute_pareto_front(summaries, objectives)
    pareto_a = compute_pareto_front(layer_a_all, objectives)
    pareto_b = compute_pareto_front(layer_b_all, objectives) if layer_b_all else None

    # Sort valid candidates explicitly by user-declared priority order
    ranked_valid = sorted(valid, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules))
    ranked_feasible = [s for s in ranked_valid if s["business_feasible"] == "pass"]

    # Determine whether Layer B feasible domain was exhaustively verified
    lb_cfg = (spec.get("allowed_changes") or {}).get("layer_b_resources") or {}
    full_domain_verified = bool((state.get("searcher_state") or {}).get("explored_space_exhausted", False))

    # Build labeled recommendations (P7)
    def _rec_entry(label: str, cand: dict[str, Any] | None, basis: str, *, caveat: str | None = None) -> dict[str, Any]:
        if cand is None:
            return {"label": label, "available": False, "candidate_id": None, "reason": basis}
        risks: list[str] = []
        if cand["business_feasible"] != "pass":
            risks.append("尚未满足全部业务目标约束，仅作当前已验证最优参考")
        if cand["layer"] == "B_resource":
            risks.append("涉及 Layer B 获准资源变更，落地前须履行正式资源/布局确认流程")
        if cand.get("no_decision_diff"):
            risks.append("该候选策略未产生实际决策差异（hook_changed_decisions=0）")
        if freshness["stale"]:
            risks.append("所属实验已过期（源工程已变动），采纳前须重算复核")
        return {
            "label": label,
            "available": True,
            "candidate_id": cand["candidate_id"],
            "layer": cand["layer"],
            "strategy": cand["strategy"],
            "changed_fields": cand["changed_fields"],
            "business_feasible": cand["business_feasible"],
            "basis": basis,
            "scope_qualification": caveat,
            "deltas_vs_baseline": cand["deltas_vs_baseline"],
            "resource_overrides": cand["resource_overrides"],
            "risks": risks,
            "next_verification": "查看 cad2sim_offline.html 的方案对比页回放并经 propose_adoption → confirm_change → 正式复算核验",
        }

    # 1. Fastest
    time_obj = next((o for o in objectives if o["metric_id"] in ("system_clear_s", "last_truck_complete_s", "last_pallet_handover_s")), objectives[0])
    fast_pool = [s for s in (ranked_feasible or ranked_valid) if (s["metrics"].get(time_obj["metric_id"]) or {}).get("value") is not None]
    fastest_c = min(
        fast_pool,
        key=lambda s: (
            float(s["metrics"][time_obj["metric_id"]]["value"])
            if time_obj["direction"] == "min"
            else -float(s["metrics"][time_obj["metric_id"]]["value"]),
            s["candidate_id"],
        ),
    ) if fast_pool else None

    # 2. Min resource feasible
    min_res_c = min(
        ranked_feasible,
        key=lambda s: (
            (s["metrics"].get("total_agv_count") or {}).get("value") if
            (s["metrics"].get("total_agv_count") or {}).get("value") is not None else float("inf"),
            _resource_footprint(s, base_params, base_rules),
            _lexicographic_sort_key(s, objectives, base_params, base_rules),
        ),
    ) if ranked_feasible else None
    min_res_qual = "最低可能配置（可行域已穷尽验证）" if (min_res_c and full_domain_verified) else "已测试范围内的最低达标配置"

    # 3. Min cost feasible (ONLY when cost model provided & value measured!)
    cost_pool = [s for s in ranked_feasible if (s["metrics"].get("total_cost") or {}).get("value") is not None]
    min_cost_c = min(cost_pool, key=lambda s: (float(s["metrics"]["total_cost"]["value"]), s["candidate_id"])) if cost_pool else None

    # 4. Min energy feasible (ONLY when energy model provided & value measured!)
    energy_pool = [s for s in ranked_feasible if (s["metrics"].get("energy_kwh") or {}).get("value") is not None]
    min_energy_c = min(energy_pool, key=lambda s: (float(s["metrics"]["energy_kwh"]["value"]), s["candidate_id"])) if energy_pool else None

    # 5. Recommended (explicit priority lexicographic order, no hidden weights)
    recommended_c = ranked_feasible[0] if ranked_feasible else (ranked_valid[0] if ranked_valid else None)
    priority_desc = " > ".join(
        f"{o['metric_id']}({o['direction']})"
        for _, o in sorted(enumerate(objectives), key=lambda x: (x[1].get("priority", 100 + x[0]), x[0]))
    )
    recommendations = {
        "fastest": _rec_entry(
            "最快方案",
            fastest_c,
            f"按主时长指标 {time_obj['metric_id']} 最优" if fastest_c else "无物理有效候选",
            caveat="达标集最快" if (fastest_c and fastest_c["business_feasible"] == "pass") else "当前无达标解，为物理有效集最快",
        ),
        "min_resource_feasible": _rec_entry(
            "达标最省资源方案",
            min_res_c,
            f"达标集中车辆数最少，同车数时优先少改资源（{min_res_qual}）" if min_res_c else "已测试范围内未发现达标方案，不虚构最低达标配置",
            caveat=min_res_qual if min_res_c else None,
        ),
        "min_cost_feasible": _rec_entry(
            "达标最低成本方案",
            min_cost_c,
            "按已提供成本模型 total_cost 最小" if min_cost_c else "未提供设备/运营单价模型或无达标解，成本标为未知（不填零）",
        ),
        "min_energy_feasible": _rec_entry(
            "达标最低能耗方案",
            min_energy_c,
            "按已提供能耗模型 energy_kwh 最小" if min_energy_c else "未提供功率/能耗依据或无达标解，能耗标为未知（不填零）",
        ),
        "recommended": _rec_entry(
            "综合推荐方案",
            recommended_c,
            f"按显式硬约束优先 + 用户目标优先级字典序（{priority_desc}），无隐含暗中赋权"
            if recommended_c
            else "无物理有效候选",
            caveat="按目标优先级推荐" if (recommended_c and recommended_c["business_feasible"] == "pass") else "未达标，仅展示当前最优并需核对约束/资源瓶颈",
        ),
        "alternatives": [
            cid
            for cid in (pareto_all["feasible_pareto_ids"] or pareto_all["all_valid_pareto_ids"])
            if recommended_c is None or cid != recommended_c["candidate_id"]
        ],
    }

    # Marginal gain of Layer B over best Layer A
    best_a = min(layer_a_valid, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules)) if layer_a_valid else None
    best_b = min(layer_b_valid, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules)) if layer_b_valid else None
    marginal_b_over_a = _delta_vs_baseline(best_b, best_a, obj_ids) if (best_a and best_b) else None

    # Load baseline diagnosis capacity analysis if baseline ran
    baseline_capacity_bounds = None
    if baseline and baseline["attempt_ids"]:
        b_diag_p = edir / "candidates" / "attempts" / f"{baseline['attempt_ids'][0]}.diag.json"
        b_diag = ws.read_json(b_diag_p)
        if b_diag:
            baseline_capacity_bounds = b_diag.get("capacity_analysis") or b_diag.get("capacity_bounds")

    comparison = {
        "comparison_id": "cmp-" + model.digest([experiment_id, state["version"], len(summaries)])[:12],
        "experiment_id": experiment_id,
        "experiment_version": state["version"],
        "base_revision": spec["base_revision"],
        "snapshot_digest": spec["snapshot_digest"],
        "stale": freshness["stale"],
        "stale_reasons": freshness["reasons"],
        "baseline_candidate_id": state["baseline_candidate_id"],
        "baseline_summary": baseline,
        "baseline_capacity_bounds": baseline_capacity_bounds,
        "layer_a_report": {
            "total": len(layer_a_all),
            "valid": len(layer_a_valid),
            "feasible": sum(1 for s in layer_a_valid if s["business_feasible"] == "pass"),
            "best_candidate_id": best_a["candidate_id"] if best_a else None,
            "pareto_ids": pareto_a["feasible_pareto_ids"] or pareto_a["all_valid_pareto_ids"],
            "candidates": sorted(layer_a_all, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules)),
        },
        "layer_b_report": {
            "authorized": bool(lb_cfg.get("enabled", False)),
            "authorized_fields": list(lb_cfg.get("fields") or []),
            "total": len(layer_b_all),
            "valid": len(layer_b_valid),
            "feasible": sum(1 for s in layer_b_valid if s["business_feasible"] == "pass"),
            "best_candidate_id": best_b["candidate_id"] if best_b else None,
            "pareto_ids": (pareto_b["feasible_pareto_ids"] or pareto_b["all_valid_pareto_ids"]) if pareto_b else [],
            "marginal_gain_over_best_layer_a": marginal_b_over_a,
            "candidates": sorted(layer_b_all, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules)),
        },
        "pareto": pareto_all,
        "recommendations": recommendations,
        "ranked_valid_candidates": ranked_valid,
        "excluded_candidates": [
            {
                "candidate_id": s["candidate_id"],
                "layer": s["layer"],
                "strategy": s["strategy"],
                "status": s["status"],
                "physically_valid": s["physically_valid"],
                "reason": s["rejection_reason"] or "未完成或物理审查未通过",
                "changed_fields": s["changed_fields"],
            }
            for s in excluded
        ],
        "coverage": {
            "total_candidates": len(summaries),
            "valid_candidates": len(valid),
            "feasible_candidates": len(feasible),
            "excluded_candidates": len(excluded),
            "stop_reason": state.get("stop_reason"),
            "budget": spec["budget"],
            "budget_used": state["budget_used"],
            "round_history": (state.get("searcher_state") or {}).get("round_history") or [],
            "full_domain_verified": full_domain_verified,
            "claim_limit_note": (
                "已穷尽声明可行域内所有离散组合"
                if full_domain_verified
                else "受限于搜索空间或预算，仅保证为已测试范围内的非支配/最优解，不宣称全局最优"
            ),
        },
    }

    if persist:
        with ws.write_lock():
            current = exp.load_experiment_state(ws, experiment_id)
            exp._mutable(current)
            if current["version"] != state["version"]:
                raise exp.ExperimentError("比较期间实验发生变化", status="conflict", code="version_conflict")
            ws.write_json(edir / "comparison.json", comparison)
    return comparison


# --- P6 Deterministic Explainable Layered Searcher ---

def _primary_score(summary: dict[str, Any], primary_obj: dict[str, Any]) -> float | None:
    if summary.get("physically_valid") != "pass":
        return None
    val = (summary.get("metrics") or {}).get(primary_obj["metric_id"], {}).get("value")
    if val is None:
        return None
    return float(val) if primary_obj["direction"] == "min" else -float(val)


def _generate_layer_a_single_factors(
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    baseline_diag: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build diagnosis-guided, topology-valid Layer A single-factor candidates."""
    process = snapshot["process"]
    mode = infer_engine_mode(process)
    matrix = ENGINE_HOOK_MATRIX.get(mode, {h: False for h in ALL_HOOKS})
    la = (spec.get("allowed_changes") or {}).get("layer_a_strategy") or {}
    allowed_hooks = set(la.get("hooks") or ALL_HOOKS)
    allow_batch = bool(la.get("allow_batch_rebalance", True))

    findings = {f.get("finding_id") for f in ((baseline_diag or {}).get("findings") or [])}
    skipped_notes: list[str] = []

    # Priority boost based on baseline diagnostic findings
    hook_groups: list[tuple[int, str, list[dict[str, Any]]]] = []

    if matrix.get("lane_release") and "lane_release" in allowed_hooks:
        prio = 1 if "F-LANE-HOLD" in findings else 3
        hook_groups.append(
            (
                prio,
                "lane_release",
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"lane_release_policy": "first_pallet_ready"},
                        "hypothesis": "由首托就绪延迟占线替代入场即占线，减少装车线空等占用",
                        "rationale": "针对 F-LANE-HOLD 检验装车线延迟占线单因素效应",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {
                            "lane_release_policy": "kit_ratio",
                            "lane_release_kit_ratio": 0.5,
                            "lane_release_max_wait_s": 600.0,
                        },
                        "hypothesis": "配零达到 50% 齐套再占线（带防饥饿超时），验证缩短单车占线时长",
                        "rationale": "单因素测试齐套率阈值 0.5",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {
                            "lane_release_policy": "sync_estimated",
                            "lane_release_max_wait_s": 600.0,
                        },
                        "hypothesis": "按预计配零与直发完工同步触发占线",
                        "rationale": "单因素测试两路预计同步放线",
                    },
                ],
            )
        )
    elif "lane_release" in allowed_hooks:
        skipped_notes.append(f"拓扑 {mode} 不支持 lane_release 钩子，已跳过")

    if matrix.get("sku") and "sku" in allowed_hooks:
        prio = 1 if "F-DISPATCH-OVERFLOW" in findings else 4
        hook_groups.append(
            (
                prio,
                "sku",
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"sku_policy": "reuse_dispatch_first"},
                        "hypothesis": "优先消耗中转位可复用余料，压降满位回库与溢流",
                        "rationale": "针对 F-DISPATCH-OVERFLOW 单因素检验余料优先策略",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"sku_policy": "next_need_first"},
                        "hypothesis": "优先安排后续急需 SKU 拆垛减少换料次数",
                        "rationale": "单因素检验下一次需求远近拆垛排序",
                    },
                ],
            )
        )
    elif "sku" in allowed_hooks:
        skipped_notes.append(f"拓扑 {mode} 不支持 sku 钩子，已跳过")

    if matrix.get("batch") and "batch" in allowed_hooks:
        if allow_batch:
            prio = 2 if "F-BATCH-OVERTIME" in findings else 5
            hook_groups.append(
                (
                    prio,
                    "batch",
                    [
                        {
                            "layer": "A_strategy",
                            "strategy": "policy-composite",
                            "strategy_params": {"batch_policy": "pick_balanced"},
                            "hypothesis": "按配零负荷均衡重新分批（保持整车不拆与批数不变），消峰填谷",
                            "rationale": "针对 F-BATCH-OVERTIME 单因素检验配零负荷均衡分批",
                        },
                        {
                            "layer": "A_strategy",
                            "strategy": "policy-composite",
                            "strategy_params": {"batch_policy": "sku_clustered_balanced"},
                            "hypothesis": "按相似 SKU 聚类并兼顾配零均衡分批，提升批内余料复用率",
                            "rationale": "单因素检验 SKU 聚类均衡分批",
                        },
                    ],
                )
            )
        else:
            skipped_notes.append("allow_batch_rebalance=False，已锁定原始分批")

    if matrix.get("admission") and "admission" in allowed_hooks:
        hook_groups.append(
            (
                3,
                "admission",
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"admission_policy": "largest_first"},
                        "hypothesis": "大单优先（LPT）均衡末端负载、减少长尾",
                        "rationale": "单因素检验大单优先入场排序",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"admission_policy": "smallest_first"},
                        "hypothesis": "小单优先（SPT）快速释放车道并重叠直发作业",
                        "rationale": "单因素检验小单优先入场排序",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"admission_policy": "sku_overlap"},
                        "hypothesis": "重合 SKU 优先入场，提升拆垛整盘共享利用率",
                        "rationale": "单因素检验 SKU 重合度优先入场",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"admission_policy": "dispatch_reuse_priority"},
                        "hypothesis": "优先放行可立即消耗在途余料的车次",
                        "rationale": "单因素检验余料消费优先入场",
                    },
                ],
            )
        )

    if matrix.get("palletizer") and "palletizer" in allowed_hooks:
        hook_groups.append(
            (
                6,
                "palletizer",
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"palletizer_policy": "earliest_available"},
                        "hypothesis": "选择当前预计完工最早的码垛工位平衡机器人负荷",
                        "rationale": "单因素检验最早可用码垛选位",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"palletizer_policy": "sku_affinity_balanced"},
                        "hypothesis": "分散同 SKU 避免单支线拥堵并均衡码垛机负载",
                        "rationale": "单因素检验 SKU 亲和均衡选位",
                    },
                ],
            )
        )

    if matrix.get("agv_dispatch") and "agv_dispatch" in allowed_hooks:
        hook_groups.append(
            (
                7,
                "agv_dispatch",
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"agv_dispatch_policy": "nearest_reachable"},
                        "hypothesis": "最近可达 AGV 派单压缩空驶里程与空驶时间",
                        "rationale": "单因素检验最近可达派单",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"agv_dispatch_policy": "earliest_completion"},
                        "hypothesis": "预计最早完成派单优化任务交付时间",
                        "rationale": "单因素检验最早完成派单",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"agv_dispatch_policy": "wait_aging", "agv_aging_scale_s": 30.0},
                        "hypothesis": "等待时间老化补偿防止低优先级搬运任务饥饿",
                        "rationale": "单因素检验等待老化派单",
                    },
                ],
            )
        )

    # Sort deterministically by (priority, hook_name)
    hook_groups.sort(key=lambda x: (x[0], x[1]))
    proposals: list[dict[str, Any]] = []
    for _, _, plist in hook_groups:
        proposals.extend(plist)
    return proposals, skipped_notes


def _generate_layer_a_combinations(
    spec: dict[str, Any],
    state: dict[str, Any],
    primary_obj: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Round 2+: Strictly depend on Round 1 completed & audited results to combine best complementary hooks."""
    base_id = state["baseline_candidate_id"]
    base_sum = aggregate_candidate_summary(spec, state, base_id)
    base_score = _primary_score(base_sum, primary_obj)

    # Group completed Layer A single-factor candidates by their single changed hook key
    best_by_hook: dict[str, tuple[float, dict[str, Any], dict[str, Any]]] = {}
    hook_param_keys = (
        "lane_release_policy",
        "sku_policy",
        "batch_policy",
        "admission_policy",
        "palletizer_policy",
        "agv_dispatch_policy",
    )
    for cid, cand in state["candidates"].items():
        if cand.get("layer") != "A_strategy" or cand.get("round") != 1:
            continue
        summ = aggregate_candidate_summary(spec, state, cid)
        sc = _primary_score(summ, primary_obj)
        if sc is None:
            continue
        sp = cand.get("strategy_params") or {}
        active_keys = [k for k in hook_param_keys if k in sp]
        if len(active_keys) != 1:
            continue
        hk = active_keys[0]
        prev = best_by_hook.get(hk)
        if prev is None or sc < prev[0] - 1e-9 or (abs(sc - prev[0]) <= 1e-9 and cid < prev[1]["candidate_id"]):
            best_by_hook[hk] = (sc, cand, summ)

    # Rank dimensions by improvement over baseline (include improving first, then non-degrading best)
    ranked_dims = sorted(
        best_by_hook.items(),
        key=lambda kv: (kv[1][0], kv[0]),
    )
    proposals: list[dict[str, Any]] = []
    parent_refs: list[str] = []

    if len(ranked_dims) >= 2:
        # Pairwise combinations among top 3 complementary dimensions
        top_dims = ranked_dims[:3]
        for (hk1, (sc1, c1, _)), (hk2, (sc2, c2, _)) in itertools.combinations(top_dims, 2):
            merged = dict(c1.get("strategy_params") or {})
            merged.update(c2.get("strategy_params") or {})
            parent_refs.extend([c1["candidate_id"], c2["candidate_id"]])
            proposals.append(
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": merged,
                    "parent_candidate_id": c1["candidate_id"],
                    "round": 2,
                    "hypothesis": f"组合第 1 轮最优单因素 {hk1} 与 {hk2}，检验协同增益",
                    "rationale": (
                        f"依赖第 1 轮实测结果：父候选 {c1['candidate_id']} ({sc1:.2f}) 与 "
                        f"{c2['candidate_id']} ({sc2:.2f}) 相对基准 ({base_score}) 表现最佳"
                    ),
                }
            )
        # Full combination of top improving dimensions (up to 4)
        improving = [
            (hk, tup)
            for hk, tup in ranked_dims
            if base_score is None or tup[0] < base_score - 1e-6
        ]
        combo_src = improving[:4] if len(improving) >= 3 else ranked_dims[:3]
        if len(combo_src) >= 3:
            merged_all: dict[str, Any] = {}
            pids = []
            for _, (_, c, _) in combo_src:
                merged_all.update(c.get("strategy_params") or {})
                pids.append(c["candidate_id"])
            proposals.append(
                {
                    "layer": "A_strategy",
                    "strategy": "policy-composite",
                    "strategy_params": merged_all,
                    "parent_candidate_id": pids[0],
                    "round": 2,
                    "hypothesis": f"组合全部 {len(combo_src)} 个第 1 轮占优策略维度",
                    "rationale": f"基于第 1 轮结果合并 {', '.join(pids)}",
                }
            )

    # Local boundary refinement around winning parameterized hook (e.g. kit_ratio or agv_aging_scale_s)
    if "lane_release_policy" in best_by_hook:
        _, best_lr, _ = best_by_hook["lane_release_policy"]
        if (best_lr.get("strategy_params") or {}).get("lane_release_policy") == "kit_ratio":
            for ratio in (0.25, 0.75):
                proposals.append(
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {
                            "lane_release_policy": "kit_ratio",
                            "lane_release_kit_ratio": ratio,
                            "lane_release_max_wait_s": 600.0,
                        },
                        "parent_candidate_id": best_lr["candidate_id"],
                        "round": 2,
                        "hypothesis": f"在最优齐套放线策略附近细化齐套率阈值至 {ratio}",
                        "rationale": f"围绕第 1 轮胜出候选 {best_lr['candidate_id']} 做局部参数细化",
                    }
                )
    if "agv_dispatch_policy" in best_by_hook:
        _, best_agv, _ = best_by_hook["agv_dispatch_policy"]
        if (best_agv.get("strategy_params") or {}).get("agv_dispatch_policy") == "wait_aging":
            for scale in (15.0, 60.0):
                proposals.append(
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"agv_dispatch_policy": "wait_aging", "agv_aging_scale_s": scale},
                        "parent_candidate_id": best_agv["candidate_id"],
                        "round": 2,
                        "hypothesis": f"在等待老化派单附近细化老化系数至 {scale}s",
                        "rationale": f"围绕第 1 轮胜出候选 {best_agv['candidate_id']} 做局部细化",
                    }
                )

    return proposals, sorted(set(parent_refs))


def _enumerate_field_values(field_bound: dict[str, Any], base_val: float) -> list[int | float]:
    """Generate sorted valid discrete values within [min, max] obeying step and value_type."""
    if field_bound.get("allowed_values"):
        vals = sorted(set(field_bound["allowed_values"]))
    else:
        lo = float(field_bound["min"])
        hi = float(field_bound["max"])
        step = float(field_bound["step"])
        vals = []
        n = int(round((hi - lo) / step)) if step > 0 else 0
        for i in range(n + 1):
            v = lo + i * step
            if v <= hi + 1e-9:
                vals.append(int(round(v)) if field_bound["value_type"] == "integer" else round(v, 6))
    # Order by distance from baseline (smallest resource increase first!)
    return sorted(vals, key=lambda v: (max(0.0, float(v) - float(base_val)), abs(float(v) - float(base_val)), float(v)))


def _generate_layer_b_grid(
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    best_a: dict[str, Any],
    round_num: int,
) -> tuple[list[dict[str, Any]], int]:
    """Build ordered Layer B resource proposals starting from smallest resource increments."""
    lb = (spec.get("allowed_changes") or {}).get("layer_b_resources") or {}
    if not lb.get("enabled", False):
        return [], 0
    fields = list(lb.get("fields") or [])
    if not fields:
        return [], 0

    base_params = snapshot.get("effective_params") or {}
    base_rules = (snapshot.get("process") or {}).get("rules") or {}

    base_vals: dict[str, float] = {}
    value_lists: list[list[tuple[str, int | float]]] = []
    for fb in fields:
        f = fb["field"]
        if f.startswith("params."):
            bv = float(exp._get_dotted(base_params, f.removeprefix("params."), fb["min"]) or fb["min"])
        elif f.startswith("rules."):
            bv = float(base_rules.get(f.removeprefix("rules."), fb["min"]) or fb["min"])
        else:
            bv = float(fb["min"])
        base_vals[f] = bv
        vals = _enumerate_field_values(fb, bv)
        value_lists.append([(f, v) for v in vals])

    total_combinations = 1
    for vl in value_lists:
        total_combinations *= max(1, len(vl))

    # Enumerate Cartesian product (capped deterministically for large spaces) ordered by minimal total added units
    combos: list[tuple[float, int, dict[str, Any]]] = []
    for prod in itertools.islice(itertools.product(*value_lists), 512):
        ov = {f: v for f, v in prod}
        # Skip zero-change config (identical to Layer A baseline resources)
        if all(abs(float(v) - base_vals[f]) <= 1e-9 for f, v in ov.items()):
            continue
        added = sum(max(0.0, float(v) - base_vals[f]) for f, v in ov.items())
        changed_n = sum(1 for f, v in ov.items() if abs(float(v) - base_vals[f]) > 1e-9)
        combos.append((round(added, 6), changed_n, ov))
    combos.sort(key=lambda x: (x[0], x[1], sorted(x[2].items())))

    proposals: list[dict[str, Any]] = []
    for added, _, ov in combos:
        proposals.append(
            {
                "layer": "B_resource",
                "strategy": best_a["strategy"],
                "strategy_params": copy.deepcopy(best_a.get("strategy_params") or {}),
                "rule_overrides": copy.deepcopy(best_a.get("rule_overrides") or {}),
                "resource_overrides": ov,
                "parent_candidate_id": best_a["candidate_id"],
                "round": round_num,
                "hypothesis": f"基于 Layer A 最优策略 {best_a['candidate_id']}，在获准范围内试探资源调整 {ov}",
                "rationale": f"按最小资源增量顺序探测达标边界（增量合计 {added}）",
            }
        )
    return proposals, max(0, total_combinations - 1)


def _adjacent_smaller_resource_configs(
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    best_a: dict[str, Any],
    feasible_b: dict[str, Any],
    round_num: int,
) -> list[dict[str, Any]]:
    """Boundary probe: for the minimal feasible Layer B point, test every adjacent smaller step to verify tightness."""
    lb = (spec.get("allowed_changes") or {}).get("layer_b_resources") or {}
    bounds = {fb["field"]: fb for fb in (lb.get("fields") or [])}
    cur_ov = dict(feasible_b.get("resource_overrides") or {})
    proposals: list[dict[str, Any]] = []
    for field, val in sorted(cur_ov.items()):
        fb = bounds.get(field)
        if not fb:
            continue
        step = float(fb["step"])
        smaller = float(val) - step
        if smaller < float(fb["min"]) - 1e-9:
            continue
        smaller_val: int | float = int(round(smaller)) if fb["value_type"] == "integer" else round(smaller, 6)
        probe_ov = dict(cur_ov)
        probe_ov[field] = smaller_val
        proposals.append(
            {
                "layer": "B_resource",
                "strategy": best_a["strategy"],
                "strategy_params": copy.deepcopy(best_a.get("strategy_params") or {}),
                "rule_overrides": copy.deepcopy(best_a.get("rule_overrides") or {}),
                "resource_overrides": probe_ov,
                "parent_candidate_id": feasible_b["candidate_id"],
                "round": round_num,
                "hypothesis": f"对达标边界配置 {feasible_b['candidate_id']} 回测邻近较小资源 {field}={smaller_val}",
                "rationale": "边界回测验证是否存在更省资源的达标配置",
            }
        )
    return proposals


def optimize_experiment(
    hub,
    experiment_id: str,
    *,
    max_rounds: int = 4,
    max_workers: int | None = None,
    include_layer_b: bool | None = None,
    stop_on_first_feasible: bool | None = None,
) -> dict[str, Any]:
    """Run deterministic, explainable, multi-round layered optimization with checkpointing & verification seeds."""
    ws = hub.ws
    edir = exp.experiment_dir(ws, experiment_id)
    spec = exp.load_experiment_spec(ws, experiment_id)
    snapshot = exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    state = exp.load_experiment_state(ws, experiment_id)

    exp._mutable(state)
    exp.require_current_engine(snapshot)
    if state["status"] == "paused":
        raise exp.ExperimentError("实验处于暂停状态，请先调用 resume_experiment 恢复", status="conflict", code="experiment_paused")

    budget = spec["budget"]
    objectives = list(spec.get("objectives") or [])
    primary_obj = sorted(enumerate(objectives), key=lambda x: (x[1].get("priority", 100 + x[0]), x[0]))[0][1]
    patience = int(budget.get("patience_rounds", 2))
    min_improve = float(budget.get("min_improvement", 0.0))
    stop_first = bool(budget.get("stop_on_first_feasible", False) if stop_on_first_feasible is None else stop_on_first_feasible)
    reserve_ver = int(budget.get("reserve_verification_solves", 0))
    ver_seeds = [int(s) for s in (spec.get("verification_seeds") or [])]
    if ver_seeds and reserve_ver == 0:
        # Automatically reserve enough solves to verify baseline + top 2 candidates on verification_seeds
        reserve_ver = len(spec["scenarios"]) * len(ver_seeds) * 3

    allow_b = bool((spec.get("allowed_changes") or {}).get("layer_b_resources", {}).get("enabled", False))
    if include_layer_b is not None:
        if include_layer_b and not allow_b:
            raise exp.ExperimentError(
                "实验未授权 Layer B 资源调整（allowed_changes.layer_b_resources.enabled=False）",
                status="failed",
                code="layer_b_not_authorized",
            )
        allow_b = allow_b and include_layer_b

    initial_wall = float(state["budget_used"].get("wall_seconds", 0.0))
    t_opt_start = time.perf_counter()
    wall_budget = float(budget["max_wall_seconds"])
    workers = max(1, min(int(max_workers or budget.get("max_workers", 1)), int(budget.get("max_workers", 1))))

    def _remaining_search_solves(st: dict[str, Any]) -> int:
        return max(0, int(budget["max_solves"]) - reserve_ver - int(st["budget_used"].get("solves", 0)))

    def _remaining_cands(st: dict[str, Any]) -> int:
        return max(0, int(budget["max_candidates"]) - int(st["budget_used"].get("candidates_evaluated", 0)))

    def _wall_exhausted(st: dict[str, Any]) -> bool:
        return (initial_wall + (time.perf_counter() - t_opt_start)) >= wall_budget

    def _record_round_history(
        round_idx: int,
        phase: str,
        parent_refs: list[str],
        rationale: str,
        proposed_ids: list[str],
        unexplored: list[str],
        stop_reason: str | None = None,
        space_exhausted: bool | None = None,
    ) -> dict[str, Any]:
        with ws.write_lock():
            st = exp.load_experiment_state(ws, experiment_id)
            sstate = st.setdefault("searcher_state", {})
            sstate["round"] = max(int(sstate.get("round", 0)), round_idx)
            hist = sstate.setdefault("round_history", [])
            hist.append(
                {
                    "round": round_idx,
                    "phase": phase,
                    "parent_refs": parent_refs,
                    "rationale": rationale,
                    "proposed_candidate_ids": proposed_ids,
                    "covered_count": len(st["finished_candidates"]),
                    "unexplored_summary": unexplored,
                    "stop_reason": stop_reason,
                }
            )
            if space_exhausted is not None:
                sstate["explored_space_exhausted"] = space_exhausted
            st["round"] = sstate["round"]
            if stop_reason:
                st["stop_reason"] = stop_reason
            st["version"] += 1
            exp._save_experiment_state_unlocked(ws, edir, st)
            return st

    def _update_best_and_check_stagnation(round_idx: int) -> tuple[bool, float | None, bool]:
        """Update searcher best primary score; return (stagnated, best_score, any_feasible)."""
        st = exp.load_experiment_state(ws, experiment_id)
        best_sc = None
        any_feas = False
        for cid in st["finished_candidates"]:
            summ = aggregate_candidate_summary(spec, st, cid)
            if summ["business_feasible"] == "pass":
                any_feas = True
            sc = _primary_score(summ, primary_obj)
            if sc is not None and (best_sc is None or sc < best_sc):
                best_sc = sc
        with ws.write_lock():
            st = exp.load_experiment_state(ws, experiment_id)
            sstate = st.setdefault("searcher_state", {})
            prev_best = sstate.get("best_primary")
            if round_idx >= 1:
                if best_sc is not None and (prev_best is None or (prev_best - best_sc) > min_improve + 1e-9):
                    sstate["no_improve_rounds"] = 0
                else:
                    sstate["no_improve_rounds"] = int(sstate.get("no_improve_rounds", 0)) + 1
            if best_sc is not None:
                sstate["best_primary"] = best_sc
            sstate["explored_digests"] = sorted(st["canonical_index"].keys())
            st["version"] += 1
            exp._save_experiment_state_unlocked(ws, edir, st)
            stagnated = int(sstate.get("no_improve_rounds", 0)) >= patience
        return stagnated, best_sc, any_feas

    def _authorized(props):
        allowed = spec["allowed_changes"]["layer_a_strategy"]["strategies"]
        return [p for p in props if not allowed or p.get("strategy", spec["baseline"]["strategy"]) in allowed]

    # --- Round 0: Baseline Evaluation ---
    state = exp.load_experiment_state(ws, experiment_id)
    base_id = state["baseline_candidate_id"]
    if state["pending_candidates"]:
        exp.run_experiment_queue(hub, experiment_id, max_workers=workers, reserve_solves=reserve_ver)
        state = exp.load_experiment_state(ws, experiment_id)

    base_sum = aggregate_candidate_summary(spec, state, base_id)
    if state["status"] == "paused" or (state.get("stop_reason") == "budget_exhausted" and state["pending_candidates"]):
        return {"experiment_id": experiment_id, "stop_reason": state["stop_reason"],
                "status": exp.get_experiment_status(hub, experiment_id),
                "comparison": compare_experiment(hub, experiment_id, persist=False)}
    if base_sum["physically_valid"] != "pass":
        _record_round_history(0, "baseline", [], "基准未通过物理审查，停止寻优", [base_id], ["所有后续轮次因基准失效中止"], stop_reason="baseline_invalid")
        with ws.write_lock():
            st = exp.load_experiment_state(ws, experiment_id)
            st["status"] = "failed"
            st["stop_reason"] = "baseline_invalid"
            st["version"] += 1
            exp._save_experiment_state_unlocked(ws, edir, st)
        return {
            "experiment_id": experiment_id,
            "stop_reason": "baseline_invalid",
            "status": exp.get_experiment_status(hub, experiment_id),
            "comparison": compare_experiment(hub, experiment_id),
        }

    # Load baseline diagnosis for finding-guided Round 1
    b_diag = ws.read_json(edir / "candidates" / "attempts" / f"{base_sum['attempt_ids'][0]}.diag.json") if base_sum["attempt_ids"] else None
    _, _, any_feas = _update_best_and_check_stagnation(0)
    if stop_first and any_feas:
        _record_round_history(0, "baseline", [], "基准已满足目标且用户要求首个可行解即停", [base_id], ["未展开后续策略组合"], stop_reason="target_met_first_feasible")
        return _finalize_optimization(hub, experiment_id, "target_met_first_feasible", workers)

    # Track completed phases from checkpoint so pause/resume is 100% deterministic!
    def _done_phases() -> set[str]:
        st = exp.load_experiment_state(ws, experiment_id)
        return {h["phase"] for h in (st.get("searcher_state") or {}).get("round_history", [])}

    stop_reason: str | None = None

    # --- Round 1: Layer A Single-Factor Exploration ---
    if "layer_a_single_factor" not in _done_phases() and max_rounds >= 1:
        state = exp.load_experiment_state(ws, experiment_id)
        if _remaining_cands(state) <= 0 or _remaining_search_solves(state) <= 0 or _wall_exhausted(state):
            stop_reason = "budget_exhausted"
        else:
            r1_props, skipped_notes = _generate_layer_a_single_factors(spec, snapshot, b_diag)
            for p in r1_props:
                p["round"] = 1
                p["parent_candidate_id"] = base_id
            # Respect remaining candidate budget deterministically (independent of call-time max_rounds so pause/resume is identical!)
            rem_c = _remaining_cands(state)
            if len(r1_props) > rem_c and rem_c >= 4:
                r1_cap = max(3, int(rem_c * 0.65))
                budget_hit_in_r1 = False
            else:
                r1_cap = rem_c
                budget_hit_in_r1 = len(r1_props) > rem_c
            unexplored = list(skipped_notes)
            if len(r1_props) > r1_cap:
                unexplored.append(f"受预算配额限制，Round 1 选取前 {r1_cap} 项高优先级单因素，未执行 {len(r1_props) - r1_cap} 项")
            to_prop = r1_props[:r1_cap]
            if to_prop:
                pres = exp.propose_candidates(hub, experiment_id, _authorized(to_prop))
                new_ids = [a["candidate_id"] for a in pres["accepted"]]
                if new_ids:
                    run_st = exp.run_experiment_queue(hub, experiment_id, candidate_ids=new_ids, max_workers=workers, reserve_solves=reserve_ver)
                    if run_st.get("stop_reason") in ("budget_exhausted", "user_paused", "user_cancelled"):
                        stop_reason = run_st["stop_reason"]
                stagnated, _, any_feas = _update_best_and_check_stagnation(1)
                if not stop_reason:
                    if stop_first and any_feas:
                        stop_reason = "target_met_first_feasible"
                    elif budget_hit_in_r1:
                        stop_reason = "budget_exhausted"
                    elif stagnated and not allow_b:
                        stop_reason = "stagnation"
                _record_round_history(
                    1,
                    "layer_a_single_factor",
                    [base_id],
                    "依据基准诊断与拓扑支持矩阵执行 Layer A 单因素对照",
                    new_ids,
                    unexplored,
                    stop_reason=stop_reason,
                )
            else:
                _record_round_history(1, "layer_a_single_factor", [base_id], "当前拓扑无更多可探索的 Layer A 单因素", [], skipped_notes)

    # --- Round 2: Result-Driven Layer A Combinations & Local Refinement ---
    if not stop_reason and "layer_a_combine_refine" not in _done_phases() and max_rounds >= 2:
        state = exp.load_experiment_state(ws, experiment_id)
        if _remaining_cands(state) <= 0 or _remaining_search_solves(state) <= 0 or _wall_exhausted(state):
            stop_reason = "budget_exhausted"
        else:
            r2_props, parent_refs = _generate_layer_a_combinations(spec, state, primary_obj)
            rem_c = _remaining_cands(state)
            unexplored = []
            if len(r2_props) > rem_c:
                unexplored.append(f"受预算限制，Round 2 截断未执行 {len(r2_props) - rem_c} 项组合/细化候选")
            to_prop = r2_props[:rem_c]
            if to_prop:
                pres = exp.propose_candidates(hub, experiment_id, _authorized(to_prop))
                new_ids = [a["candidate_id"] for a in pres["accepted"]]
                if new_ids:
                    run_st = exp.run_experiment_queue(hub, experiment_id, candidate_ids=new_ids, max_workers=workers, reserve_solves=reserve_ver)
                    if run_st.get("stop_reason") in ("budget_exhausted", "user_paused", "user_cancelled"):
                        stop_reason = run_st["stop_reason"]
                stagnated, _, any_feas = _update_best_and_check_stagnation(2)
                if not stop_reason:
                    if stop_first and any_feas:
                        stop_reason = "target_met_first_feasible"
                    elif len(r2_props) > rem_c:
                        stop_reason = "budget_exhausted"
                    elif stagnated and not allow_b:
                        stop_reason = "stagnation"
                _record_round_history(
                    2,
                    "layer_a_combine_refine",
                    parent_refs or [base_id],
                    "严格基于第 1 轮已提交且审查通过的结果，组合最优互补钩子并局部细化边界参数",
                    new_ids,
                    unexplored,
                    stop_reason=stop_reason,
                )
            else:
                _record_round_history(
                    2,
                    "layer_a_combine_refine",
                    [base_id],
                    "第 1 轮无足够互补有效维度可组合",
                    [],
                    ["未产生额外 Layer A 组合"],
                )

    # --- Round 3+: Layer B Authorized Resource Exploration & Boundary Backtest ---
    if not stop_reason and allow_b and "layer_b_resources" not in _done_phases() and max_rounds >= 3:
        state = exp.load_experiment_state(ws, experiment_id)
        if _remaining_cands(state) <= 0 or _remaining_search_solves(state) <= 0 or _wall_exhausted(state):
            stop_reason = "budget_exhausted"
        else:
            # Select best physically valid Layer A candidate as fixed strategy anchor for Layer B
            base_params = snapshot.get("effective_params") or {}
            base_rules = (snapshot.get("process") or {}).get("rules") or {}
            a_valid = [
                aggregate_candidate_summary(spec, state, cid)
                for cid, c in state["candidates"].items()
                if c["layer"] in ("baseline", "A_strategy")
            ]
            a_valid = [s for s in a_valid if s["physically_valid"] == "pass"]
            best_a = min(a_valid, key=lambda s: _lexicographic_sort_key(s, objectives, base_params, base_rules))

            b_props, total_domain = _generate_layer_b_grid(spec, snapshot, best_a, round_num=3)
            rem_c = _remaining_cands(state)
            unexplored = []
            truncated = len(b_props) > rem_c
            if truncated:
                unexplored.append(f"受预算限制，Layer B 截断未执行 {len(b_props) - rem_c} / {total_domain} 项资源组合")
            to_prop = b_props[:rem_c]
            new_b_ids: list[str] = []
            if to_prop:
                pres = exp.propose_candidates(hub, experiment_id, _authorized(to_prop))
                new_b_ids = [a["candidate_id"] for a in pres["accepted"]]
                if new_b_ids:
                    run_st = exp.run_experiment_queue(hub, experiment_id, candidate_ids=new_b_ids, max_workers=workers, reserve_solves=reserve_ver)
                    if run_st.get("stop_reason") in ("budget_exhausted", "user_paused", "user_cancelled"):
                        stop_reason = run_st["stop_reason"]

            # Boundary backtest around minimal feasible Layer B config (if any feasible found and budget allows!)
            state = exp.load_experiment_state(ws, experiment_id)
            b_feas = [
                aggregate_candidate_summary(spec, state, cid)
                for cid in new_b_ids
                if aggregate_candidate_summary(spec, state, cid)["business_feasible"] == "pass"
            ]
            probe_ids: list[str] = []
            if b_feas and not stop_reason and _remaining_cands(state) > 0 and _remaining_search_solves(state) > 0:
                min_feas_b = min(b_feas, key=lambda s: _resource_footprint(s, base_params, base_rules))
                probes = _adjacent_smaller_resource_configs(spec, snapshot, best_a, min_feas_b, round_num=4)
                if probes:
                    p_res = exp.propose_candidates(hub, experiment_id, _authorized(probes[: _remaining_cands(state)]))
                    probe_ids = [a["candidate_id"] for a in p_res["accepted"]]
                    if probe_ids:
                        exp.run_experiment_queue(hub, experiment_id, candidate_ids=probe_ids, max_workers=workers, reserve_solves=reserve_ver)

            stagnated, _, any_feas = _update_best_and_check_stagnation(3)
            space_exhausted = (not truncated) and (stop_reason is None) and (len(b_props) >= total_domain)
            if not stop_reason:
                if stop_first and any_feas:
                    stop_reason = "target_met_first_feasible"
                elif truncated:
                    stop_reason = "budget_exhausted"
                elif space_exhausted:
                    stop_reason = "space_exhausted"
                elif stagnated:
                    stop_reason = "stagnation"

            _record_round_history(
                3,
                "layer_b_resources",
                [best_a["candidate_id"]],
                f"在 Layer A 完整评估后，于获准范围内枚举 {len(new_b_ids)} 项资源组合并执行 {len(probe_ids)} 项临界边界回测",
                new_b_ids + probe_ids,
                unexplored,
                stop_reason=stop_reason,
                space_exhausted=space_exhausted,
            )

    if not stop_reason:
        stop_reason = "max_rounds" if max_rounds <= 2 else "space_exhausted"

    return _finalize_optimization(hub, experiment_id, stop_reason, workers)


def _finalize_optimization(
    hub,
    experiment_id: str,
    stop_reason: str,
    workers: int,
) -> dict[str, Any]:
    """Run separate verification_seeds check (if configured), persist final stop_reason & comparison."""
    ws = hub.ws
    edir = exp.experiment_dir(ws, experiment_id)
    spec = exp.load_experiment_spec(ws, experiment_id)
    snapshot = exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    ver_seeds = [int(s) for s in (spec.get("verification_seeds") or [])]

    # Run separate verification_seeds on baseline + Pareto / recommended candidates (never leaking into search!)
    verified_ids: list[str] = []
    if ver_seeds and stop_reason not in ("baseline_invalid", "user_paused", "user_cancelled"):
        pre_cmp = compare_experiment(hub, experiment_id, persist=False)
        state = exp.load_experiment_state(ws, experiment_id)
        targets = [state["baseline_candidate_id"]]
        rec_id = (pre_cmp["recommendations"].get("recommended") or {}).get("candidate_id")
        if rec_id and rec_id not in targets:
            targets.append(rec_id)
        for pid in (pre_cmp["pareto"]["feasible_pareto_ids"] or pre_cmp["pareto"]["all_valid_pareto_ids"]):
            if pid not in targets and len(targets) < 4:
                targets.append(pid)

        budget_solves = int(spec["budget"]["max_solves"])
        for cid in targets:
            state = exp.load_experiment_state(ws, experiment_id)
            cand = state["candidates"][cid]
            for sc in cand["scenarios"]:
                for vsd in ver_seeds:
                    aid = f"att-{cid}-{sc}-s{vsd}"
                    if aid in state["attempts"]:
                        continue
                    left = budget_solves - int(state["budget_used"].get("solves", 0))
                    wall = spec["budget"]["max_wall_seconds"] - state["budget_used"]["wall_seconds"]
                    if left < exp.solve_bound(snapshot, cand, sc) or wall <= 0 or state["status"] == "paused":
                        break
                    from multiprocessing import TimeoutError as PoolTimeout, get_context
                    with get_context("spawn").Pool(1) as pool:
                        job = pool.apply_async(exp._worker_execute_attempt,
                            (str(ws.root), spec, snapshot, cand, sc, vsd, hub.allow_external))
                        try:
                            att, tr, aud, diag = job.get(timeout=min(wall, spec["budget"]["per_attempt_timeout_s"]))
                        except PoolTimeout:
                            stop_reason = "budget_exhausted"
                            break
                    state = exp.commit_attempt_result(ws, experiment_id, att, tr, aud, diag)
            if all(state["attempts"].get(f"att-{cid}-{sc}-s{sd}", {}).get("status") == "ok"
                   for sc in cand["scenarios"] for sd in ver_seeds):
                verified_ids.append(cid)

    with ws.write_lock():
        st = exp.load_experiment_state(ws, experiment_id)
        st["stop_reason"] = stop_reason
        if st["status"] not in ("paused", "failed"):
            st["status"] = "partial" if st["pending_candidates"] else "completed"
        st["version"] += 1
        exp._save_experiment_state_unlocked(ws, edir, st)

    cmp_report = compare_experiment(hub, experiment_id, persist=True)
    return {
        "experiment_id": experiment_id,
        "stop_reason": stop_reason,
        "verification_candidates": verified_ids,
        "status": exp.get_experiment_status(hub, experiment_id),
        "comparison": cmp_report,
    }
