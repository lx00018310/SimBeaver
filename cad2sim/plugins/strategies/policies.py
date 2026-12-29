"""Pluggable scheduling decision hooks, kernel verification guards, and composable strategies (P4 + P8)."""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from cad2sim.runtime.contracts import PluginManifest, StrategyPlugin

ALL_HOOKS = ("admission", "batch", "sku", "palletizer", "agv_dispatch", "lane_release")

ADMISSION_POLICIES = (
    "default",
    "fcfs",
    "largest_first",
    "smallest_first",
    "sku_overlap",
    "dispatch_reuse_priority",
    "weighted_score",
)
BATCH_POLICIES = (
    "volume_split",
    "pick_balanced",
    "sku_clustered_balanced",
)
SKU_POLICIES = (
    "default",
    "reuse_dispatch_first",
    "next_need_first",
)
PALLETIZER_POLICIES = (
    "default",
    "earliest_available",
    "sku_affinity_balanced",
)
AGV_DISPATCH_POLICIES = (
    "default",
    "nearest_reachable",
    "earliest_completion",
    "wait_aging",
)
LANE_RELEASE_POLICIES = (
    "immediate",
    "first_pallet_ready",
    "kit_ratio",
    "sync_estimated",
)

ENGINE_HOOK_MATRIX: dict[str, dict[str, bool]] = {
    "dual_line_shipping": {
        "admission": True,
        "batch": True,
        "sku": True,
        "palletizer": True,
        "agv_dispatch": True,
        "lane_release": True,
    },
    "dual_line": {
        "admission": True,
        "batch": True,
        "sku": True,
        "palletizer": True,
        "agv_dispatch": True,
        "lane_release": False,
    },
    "palletizing": {
        "admission": True,
        "batch": False,
        "sku": False,
        "palletizer": True,
        "agv_dispatch": True,
        "lane_release": False,
    },
    "conveyor": {
        "admission": True,
        "batch": False,
        "sku": False,
        "palletizer": False,
        "agv_dispatch": False,
        "lane_release": False,
    },
    "agv": {
        "admission": True,
        "batch": False,
        "sku": False,
        "palletizer": False,
        "agv_dispatch": True,
        "lane_release": False,
    },
    "exchange": {h: False for h in ALL_HOOKS},
    "openflow3d": {h: False for h in ALL_HOOKS},
}


class StrategyViolationError(ValueError):
    """Raised when a strategy returns an illegal choice, drops orders, mutates state, or fails."""


class DeadlockError(RuntimeError):
    """Raised when a scheduling policy (e.g., strict kit_ratio with full WIP) deadlocks physically."""

    def __init__(self, message: str, *, wait_chain: list[str] | None = None):
        super().__init__(message)
        self.wait_chain = list(wait_chain or [])


def infer_engine_mode(process: dict[str, Any]) -> str:
    """Infer specific engine topology key for hook support matrix lookup."""
    rules = (process or {}).get("rules") or {}
    if rules.get("scheduler") == "dual_line":
        return "dual_line_shipping" if rules.get("loading_fleet") else "dual_line"
    from cad2sim.core.design import process_mode

    try:
        return process_mode(process)
    except Exception:
        return "unknown"


class HookRecorder:
    """Records hook invocations, actual decision changes vs default, and traceable samples."""

    def __init__(self, engine_mode: str, max_samples_per_hook: int = 5):
        self.engine_mode = engine_mode
        self.max_samples = max_samples_per_hook
        support = ENGINE_HOOK_MATRIX.get(engine_mode, {h: False for h in ALL_HOOKS})
        self.hooks: dict[str, dict[str, Any]] = {
            h: {
                "supported": bool(support.get(h, False)),
                "invocations": 0,
                "changed_decisions": 0,
                "samples": [],
            }
            for h in ALL_HOOKS
        }

    def record(
        self,
        hook: str,
        *,
        time_s: float,
        default_choice: Any,
        chosen: Any,
        reason: str = "",
        feasible_count: int = 0,
    ) -> None:
        entry = self.hooks.setdefault(
            hook,
            {"supported": True, "invocations": 0, "changed_decisions": 0, "samples": []},
        )
        entry["invocations"] += 1
        changed = chosen != default_choice
        if changed:
            entry["changed_decisions"] += 1
        if changed and len(entry["samples"]) < self.max_samples:
            entry["samples"].append(
                {
                    "time_s": round(float(time_s), 3),
                    "hook": hook,
                    "default_choice": default_choice,
                    "chosen": chosen,
                    "reason": reason,
                    "feasible_count": feasible_count,
                }
            )
        elif not entry["samples"] and entry["invocations"] == 1:
            entry["samples"].append(
                {
                    "time_s": round(float(time_s), 3),
                    "hook": hook,
                    "default_choice": default_choice,
                    "chosen": chosen,
                    "reason": reason or "same_as_default",
                    "feasible_count": feasible_count,
                }
            )

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {"engine_mode": self.engine_mode, "hooks": {}, "total_invocations": 0, "total_changed": 0}
        for h, data in self.hooks.items():
            if not data["supported"]:
                status = "not_applicable"
            elif data["invocations"] == 0:
                status = "not_triggered"
            elif data["changed_decisions"] == 0:
                status = "triggered_same_as_baseline"
            else:
                status = "triggered_changed"
            out["hooks"][h] = {
                "supported": data["supported"],
                "status": status,
                "invocations": data["invocations"],
                "changed_decisions": data["changed_decisions"],
                "samples": list(data["samples"]),
            }
            out["total_invocations"] += data["invocations"]
            out["total_changed"] += data["changed_decisions"]
        return out


# --- Kernel-validated decision implementations for the 6 scheduling hooks ---

def select_admission(
    policy_name: str,
    candidates: list[dict[str, Any]],
    default_index: int,
    *,
    active_skus: set[str],
    dispatch_skus: Counter[str],
    custom_fn: Callable[[list[dict[str, Any]], dict[str, Any]], Any] | None = None,
    state_snapshot: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Select an order index from feasible candidates; strictly validated by kernel."""
    if not candidates:
        raise StrategyViolationError("admission 钩子无可行候选订单")
    if custom_fn is not None:
        ro_cands = copy.deepcopy(candidates)
        ro_state = copy.deepcopy(state_snapshot or {})
        try:
            res = custom_fn(ro_cands, ro_state)
        except Exception as exc:
            raise StrategyViolationError(f"自定义 admission 策略执行异常: {exc}") from exc
        if isinstance(res, tuple):
            chosen_id, reason = res[0], str(res[1]) if len(res) > 1 else "custom"
        else:
            chosen_id, reason = res, "custom"
        valid_ids = [c["order_id"] for c in candidates]
        if chosen_id not in valid_ids:
            raise StrategyViolationError(f"admission 策略返回非法订单编号: {chosen_id!r}（可行集 {valid_ids[:5]}）")
        return valid_ids.index(chosen_id), reason

    if policy_name == "default":
        return default_index, "default"
    if policy_name == "fcfs":
        idx = min(range(len(candidates)), key=lambda i: (candidates[i]["release_second"], candidates[i]["index"]))
        return idx, "fcfs:earliest_release"
    if policy_name == "largest_first":
        idx = min(range(len(candidates)), key=lambda i: (-candidates[i]["boxes"], candidates[i]["release_second"], candidates[i]["index"]))
        return idx, "largest_first:max_boxes"
    if policy_name == "smallest_first":
        idx = min(range(len(candidates)), key=lambda i: (candidates[i]["boxes"], candidates[i]["release_second"], candidates[i]["index"]))
        return idx, "smallest_first:min_boxes"
    if policy_name == "sku_overlap":
        def _overlap_key(i: int):
            c = candidates[i]
            ov = sum(q for sku, q in c["demand"].items() if sku in active_skus)
            ratio = ov / max(1, c["boxes"])
            return (-round(ratio, 6), -ov, -c["boxes"], c["index"])
        idx = min(range(len(candidates)), key=_overlap_key)
        return idx, "sku_overlap:max_active_sku_share"
    if policy_name == "dispatch_reuse_priority":
        def _reuse_key(i: int):
            c = candidates[i]
            reuse_boxes = sum(min(q, dispatch_skus.get(sku, 0)) for sku, q in c["demand"].items())
            ov = sum(q for sku, q in c["demand"].items() if sku in active_skus)
            return (-reuse_boxes, -ov, -c["boxes"], c["index"])
        idx = min(range(len(candidates)), key=_reuse_key)
        return idx, "dispatch_reuse_priority:consume_cached_surplus"
    if policy_name == "weighted_score":
        # Safe declarative linear scoring extension (zero eval / zero arbitrary code execution)
        weights = dict((state_snapshot or {}).get("admission_weights") or {})
        w_boxes = float(weights.get("boxes", -1.0))
        w_overlap = float(weights.get("sku_overlap_ratio", -50.0))
        w_reuse = float(weights.get("dispatch_reuse_boxes", -2.0))
        w_skus = float(weights.get("sku_count", 0.0))
        w_release = float(weights.get("release_second", 0.0))

        def _w_key(i: int):
            c = candidates[i]
            ov = sum(q for sku, q in c["demand"].items() if sku in active_skus)
            ov_ratio = ov / max(1, c["boxes"])
            reuse_b = sum(min(q, dispatch_skus.get(sku, 0)) for sku, q in c["demand"].items())
            score = (
                w_boxes * float(c["boxes"])
                + w_overlap * ov_ratio
                + w_reuse * float(reuse_b)
                + w_skus * float(len(c["demand"]))
                + w_release * float(c["release_second"])
            )
            return (round(score, 6), c["index"])

        idx = min(range(len(candidates)), key=_w_key)
        return idx, f"weighted_score:{weights}"
    raise StrategyViolationError(f"未知入场策略: {policy_name}")


def select_palletizer_slot(
    policy_name: str,
    free_slots: list[tuple[int, int]],
    order_demand: dict[str, int],
    robot_loads: list[int],
    robot_times: list[float],
    robot_skus: list[set[str]],
    default_slot: tuple[int, int],
    *,
    custom_fn: Callable[[list[dict[str, Any]], dict[str, Any]], Any] | None = None,
) -> tuple[tuple[int, int], str]:
    """Select a feasible (robot, rack) slot from free_slots."""
    if not free_slots:
        raise StrategyViolationError("palletizer 钩子无可行空闲托位")
    if custom_fn is not None:
        slot_dicts = [
            {
                "slot_id": f"R{r + 1}:{rk}",
                "robot": r,
                "rack": rk,
                "load_boxes": robot_loads[r],
                "load_seconds": round(robot_loads[r] * robot_times[r], 3),
                "active_skus": sorted(robot_skus[r]),
            }
            for r, rk in free_slots
        ]
        try:
            res = custom_fn(copy.deepcopy(slot_dicts), {"order_demand": dict(order_demand)})
        except Exception as exc:
            raise StrategyViolationError(f"自定义 palletizer 策略执行异常: {exc}") from exc
        chosen_id = res[0] if isinstance(res, tuple) else res
        reason = str(res[1]) if isinstance(res, tuple) and len(res) > 1 else "custom"
        valid_map = {f"R{r + 1}:{rk}": (r, rk) for r, rk in free_slots}
        if chosen_id not in valid_map:
            raise StrategyViolationError(f"palletizer 策略返回非法托位编号: {chosen_id!r}")
        return valid_map[chosen_id], reason

    if policy_name == "default":
        return default_slot, "default"
    if policy_name == "earliest_available":
        chosen = min(free_slots, key=lambda s: (robot_loads[s[0]] * robot_times[s[0]], s[0], s[1]))
        return chosen, "earliest_available:min_robot_workload_s"
    if policy_name == "sku_affinity_balanced":
        o_skus = set(order_demand)
        def _aff_key(s: tuple[int, int]):
            r, rk = s
            # Avoid duplicating same SKU on same robot (causes branch queue) while balancing load
            dup = len(o_skus & robot_skus[r])
            return (round(robot_loads[r] * robot_times[r], 3) + dup * 30.0, dup, r, rk)
        chosen = min(free_slots, key=_aff_key)
        return chosen, "sku_affinity_balanced:spread_sku_and_balance_load"
    raise StrategyViolationError(f"未知码垛选位策略: {policy_name}")


def select_sku(
    policy_name: str,
    available_skus: list[str],
    default_sku: str,
    *,
    dispatch_reused_skus: Counter[str],
    dispatch_any_skus: Counter[str],
    robot_sku_demand: dict[str, int],
    robot_sku_count: dict[str, int],
    next_batch_need_rank: dict[str, int],
    default_scores: dict[str, Any],
    custom_fn: Callable[[list[str], dict[str, Any]], Any] | None = None,
) -> tuple[str, str]:
    """Select next SKU to feed a depalletizer pick position from kernel-provided available_skus."""
    if not available_skus:
        raise StrategyViolationError("sku 钩子无可选 SKU")
    if custom_fn is not None:
        state = {
            "dispatch_reused_skus": dict(dispatch_reused_skus),
            "dispatch_any_skus": dict(dispatch_any_skus),
            "robot_sku_demand": dict(robot_sku_demand),
            "robot_sku_count": dict(robot_sku_count),
            "next_need_rank": dict(next_batch_need_rank),
        }
        try:
            res = custom_fn(list(available_skus), copy.deepcopy(state))
        except Exception as exc:
            raise StrategyViolationError(f"自定义 sku 策略执行异常: {exc}") from exc
        chosen = res[0] if isinstance(res, tuple) else res
        reason = str(res[1]) if isinstance(res, tuple) and len(res) > 1 else "custom"
        if chosen not in available_skus:
            raise StrategyViolationError(f"sku 策略返回非法 SKU: {chosen!r}")
        return chosen, reason

    if policy_name == "default":
        return default_sku, "default"
    if policy_name == "reuse_dispatch_first":
        chosen = max(
            available_skus,
            key=lambda s: (
                1 if dispatch_reused_skus.get(s, 0) > 0 else 0,
                1 if dispatch_any_skus.get(s, 0) > 0 else 0,
                default_scores.get(s, (0,)),
                s,
            ),
        )
        return chosen, "reuse_dispatch_first:prefer_cached_surplus"
    if policy_name == "next_need_first":
        chosen = max(
            available_skus,
            key=lambda s: (
                -next_batch_need_rank.get(s, 10**9),
                robot_sku_count.get(s, 0),
                robot_sku_demand.get(s, 0),
                default_scores.get(s, (0,)),
                s,
            ),
        )
        return chosen, "next_need_first:earliest_subsequent_demand"
    raise StrategyViolationError(f"未知拆垛 SKU 策略: {policy_name}")


def select_agv_dispatch(
    policy_name: str,
    queued_tasks: list[dict[str, Any]],
    idle_units: list[dict[str, Any]],
    default_pair: tuple[int, int],
    *,
    aging_scale_s: float = 30.0,
    custom_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]]], Any] | None = None,
) -> tuple[tuple[int, int], str]:
    """Select (task_list_idx, unit_list_idx) from queued tasks and idle AGV units."""
    if not queued_tasks or not idle_units:
        raise StrategyViolationError("agv_dispatch 钩子缺少可行任务或空闲车辆")
    if custom_fn is not None:
        try:
            res = custom_fn(copy.deepcopy(queued_tasks), copy.deepcopy(idle_units))
        except Exception as exc:
            raise StrategyViolationError(f"自定义 agv_dispatch 策略执行异常: {exc}") from exc
        chosen = res[0] if isinstance(res, tuple) else res
        reason = str(res[1]) if isinstance(res, tuple) and len(res) > 1 else "custom"
        if (
            not isinstance(chosen, (tuple, list))
            or len(chosen) != 2
            or not (0 <= int(chosen[0]) < len(queued_tasks))
            or not (0 <= int(chosen[1]) < len(idle_units))
        ):
            raise StrategyViolationError(f"agv_dispatch 策略返回非法索引对: {chosen!r}")
        return (int(chosen[0]), int(chosen[1])), reason

    if policy_name == "default":
        return default_pair, "default"
    if policy_name == "nearest_reachable":
        # Pick highest priority tier's minimum deadhead pair (keeps urgent missions responsive while cutting empty travel)
        min_prio = min(t["priority"] for t in queued_tasks)
        best = min(
            (
                (
                    t["distances_m"][u_idx],
                    t["priority"],
                    t["seq"],
                    u["unit_index"],
                    t_idx,
                    u_idx,
                )
                for t_idx, t in enumerate(queued_tasks)
                if t["priority"] <= min_prio + 1
                for u_idx, u in enumerate(idle_units)
            ),
            key=lambda x: x[:4],
        )
        return (best[4], best[5]), "nearest_reachable:min_deadhead_m"
    if policy_name == "earliest_completion":
        best = min(
            (
                (
                    t["est_finish_s"][u_idx],
                    t["priority"],
                    t["seq"],
                    u["unit_index"],
                    t_idx,
                    u_idx,
                )
                for t_idx, t in enumerate(queued_tasks)
                for u_idx, u in enumerate(idle_units)
            ),
            key=lambda x: x[:4],
        )
        return (best[4], best[5]), "earliest_completion:min_est_finish_s"
    if policy_name == "wait_aging":
        scale = max(1.0, float(aging_scale_s))
        best_t = min(
            range(len(queued_tasks)),
            key=lambda i: (
                queued_tasks[i]["priority"] - queued_tasks[i]["wait_s"] / scale,
                queued_tasks[i]["seq"],
            ),
        )
        best_u = min(
            range(len(idle_units)),
            key=lambda j: (queued_tasks[best_t]["distances_m"][j], idle_units[j]["unit_index"]),
        )
        return (best_t, best_u), f"wait_aging:scale={scale}s"
    raise StrategyViolationError(f"未知 AGV 派单策略: {policy_name}")


def partition_truck_batches(
    policy_name: str,
    truck_ids: list[str],
    totals: dict[str, int],
    pick_boxes: dict[str, int],
    truck_skus: dict[str, set[str]],
    batch_count: int,
    *,
    custom_fn: Callable[[list[dict[str, Any]], int], Any] | None = None,
) -> tuple[list[list[str]], str]:
    """Partition whole truck IDs into exactly batch_count non-empty groups; strictly verified by kernel."""
    if batch_count <= 0 or len(truck_ids) < batch_count:
        raise StrategyViolationError("车次数不足以划分为指定批次数")

    if custom_fn is not None:
        items = [
            {
                "truck_id": tid,
                "total_boxes": int(totals[tid]),
                "pick_boxes": int(pick_boxes.get(tid, 0)),
                "skus": sorted(truck_skus.get(tid, set())),
            }
            for tid in truck_ids
        ]
        try:
            res = custom_fn(copy.deepcopy(items), batch_count)
        except Exception as exc:
            raise StrategyViolationError(f"自定义 batch 策略执行异常: {exc}") from exc
        groups = res[0] if isinstance(res, tuple) else res
        reason = str(res[1]) if isinstance(res, tuple) and len(res) > 1 else "custom"
        _verify_batch_partition(truck_ids, groups, batch_count)
        return [list(g) for g in groups], reason

    if policy_name == "volume_split":
        from itertools import accumulate

        prefix = list(accumulate((totals[tid] for tid in truck_ids), initial=0))
        cuts = [0]
        for i in range(1, batch_count):
            cuts.append(
                min(
                    range(cuts[-1] + 1, len(truck_ids) - batch_count + i + 1),
                    key=lambda j: abs(prefix[j] * batch_count - prefix[-1] * i),
                )
            )
        cuts.append(len(truck_ids))
        groups = [truck_ids[a:b] for a, b in zip(cuts, cuts[1:])]
        _verify_batch_partition(truck_ids, groups, batch_count)
        return groups, "volume_split:original_prefix"

    if policy_name == "pick_balanced":
        # LPT greedy balancing pick workload first, then total boxes (keeps every batch non-empty & whole trucks)
        groups = [[] for _ in range(batch_count)]
        pick_loads = [0] * batch_count
        tot_loads = [0] * batch_count
        ordered = sorted(
            truck_ids,
            key=lambda tid: (-pick_boxes.get(tid, 0), -totals[tid], truck_ids.index(tid)),
        )
        for tid in ordered:
            b_idx = min(range(batch_count), key=lambda b: (pick_loads[b], tot_loads[b], len(groups[b]), b))
            groups[b_idx].append(tid)
            pick_loads[b_idx] += pick_boxes.get(tid, 0)
            tot_loads[b_idx] += totals[tid]
        # Preserve original relative order inside each batch for deterministic admission
        pos = {tid: i for i, tid in enumerate(truck_ids)}
        groups = [sorted(g, key=lambda tid: pos[tid]) for g in groups]
        _verify_batch_partition(truck_ids, groups, batch_count)
        return groups, "pick_balanced:min_max_pick_load"

    if policy_name == "sku_clustered_balanced":
        # Assign trucks to batches balancing pick load while rewarding SKU overlap with existing batch SKUs
        groups = [[] for _ in range(batch_count)]
        batch_skus: list[set[str]] = [set() for _ in range(batch_count)]
        pick_loads = [0] * batch_count
        tot_loads = [0] * batch_count
        avg_pick = sum(pick_boxes.get(tid, 0) for tid in truck_ids) / max(1, batch_count)
        ordered = sorted(
            truck_ids,
            key=lambda tid: (-pick_boxes.get(tid, 0), -len(truck_skus.get(tid, set())), truck_ids.index(tid)),
        )
        for tid in ordered:
            skus = truck_skus.get(tid, set())
            pb = pick_boxes.get(tid, 0)
            def _b_score(b: int):
                # Enforce at least one truck per batch first
                if not groups[b]:
                    return (-10**9, 0.0, b)
                ov = len(skus & batch_skus[b]) / max(1, len(skus)) if skus else 0.0
                # Trade off load balance against SKU affinity (strongly penalize exceeding 1.08x avg)
                overload = max(0.0, (pick_loads[b] + pb) - avg_pick * 1.08)
                return (round(overload * 10.0 + pick_loads[b] * 0.5 - ov * avg_pick * 0.25, 4), tot_loads[b], b)
            b_idx = min(range(batch_count), key=_b_score)
            groups[b_idx].append(tid)
            batch_skus[b_idx] |= skus
            pick_loads[b_idx] += pb
            tot_loads[b_idx] += totals[tid]
        pos = {tid: i for i, tid in enumerate(truck_ids)}
        groups = [sorted(g, key=lambda tid: pos[tid]) for g in groups]
        _verify_batch_partition(truck_ids, groups, batch_count)
        return groups, "sku_clustered_balanced:sku_affinity_with_pick_balance"

    raise StrategyViolationError(f"未知分批策略: {policy_name}")


def _verify_batch_partition(expected_ids: list[str], groups: Any, batch_count: int) -> None:
    if not isinstance(groups, list) or len(groups) != batch_count:
        raise StrategyViolationError(f"分批策略返回的批次数不等于 {batch_count}")
    flat: list[str] = []
    for g in groups:
        if not isinstance(g, list) or not g:
            raise StrategyViolationError("分批策略不允许产生空批次")
        flat.extend(g)
    if len(flat) != len(expected_ids) or set(flat) != set(expected_ids):
        raise StrategyViolationError("分批策略丢单、重复或伪造了车次编号")


def verify_order_permutation(original_rows: list[dict[str, Any]], ranked_rows: Any) -> list[dict[str, Any]]:
    """Kernel verification for rank_orders: exact multiset permutation, zero dropped/duplicated/invented rows."""
    if not isinstance(ranked_rows, list) or len(ranked_rows) != len(original_rows):
        raise StrategyViolationError("rank_orders 返回行数与输入不一致（疑似删单或增单）")
    def _sig(r: dict[str, Any]) -> tuple:
        return (
            str(r.get("order_id", "")),
            str(r.get("sku", "")),
            int(r.get("boxes", 0)),
            float(r.get("release_minute", 0.0)),
            str(r.get("flow", "pick")),
        )
    if Counter(_sig(r) for r in original_rows) != Counter(_sig(r) for r in ranked_rows):
        raise StrategyViolationError("rank_orders 篡改了订单内容、箱数或放单时间")
    return ranked_rows


# --- Built-in Composable Policy Strategy Plugin ---

class CompositePolicyStrategy(StrategyPlugin):
    """Composable scheduling policy exposing all 6 pluggable decision hooks without kernel branching."""

    manifest = PluginManifest(
        id="policy-composite",
        name="可组合六维调度策略（排序/分批/拆垛缓存/码垛/AGV/装车放线）",
        kind="strategy",
        version="1.0.0",
        entrypoint="cad2sim.plugins.strategies.policies:CompositePolicyStrategy",
        builtin=True,
        description="按声明式策略组合控制入场排序、分批均衡、拆垛余料优先、码垛选位、AGV 派单与装车延迟占线。",
        settings_schema={
            "type": "object",
            "properties": {
                "base_algorithm": {"type": "string", "enum": ["default", "palletizing", "continuous"]},
                "admission_policy": {"type": "string", "enum": list(ADMISSION_POLICIES)},
                "batch_policy": {"type": "string", "enum": list(BATCH_POLICIES)},
                "sku_policy": {"type": "string", "enum": list(SKU_POLICIES)},
                "palletizer_policy": {"type": "string", "enum": list(PALLETIZER_POLICIES)},
                "agv_dispatch_policy": {"type": "string", "enum": list(AGV_DISPATCH_POLICIES)},
                "lane_release_policy": {"type": "string", "enum": list(LANE_RELEASE_POLICIES)},
                "lane_release_kit_ratio": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "lane_release_max_wait_s": {"type": ["number", "null"], "exclusiveMinimum": 0.0},
                "agv_aging_scale_s": {"type": "number", "exclusiveMinimum": 0.0},
                "admission_weights": {
                    "type": "object",
                    "properties": {
                        "boxes": {"type": "number"},
                        "sku_overlap_ratio": {"type": "number"},
                        "dispatch_reuse_boxes": {"type": "number"},
                        "sku_count": {"type": "number"},
                        "release_second": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
            },
            "additionalProperties": False,
        },
    )
    supported_engines = ("dual_line_shipping", "dual_line", "palletizing", "conveyor", "agv")
    supported_hooks = ALL_HOOKS
    deterministic = True

    def get_hook_policies(self) -> dict[str, Any]:
        s = self.settings or {}
        return {
            "base_algorithm": s.get("base_algorithm", "palletizing"),
            "admission_policy": s.get("admission_policy", "default"),
            "admission_weights": dict(s.get("admission_weights") or {}),
            "batch_policy": s.get("batch_policy", "volume_split"),
            "sku_policy": s.get("sku_policy", "default"),
            "palletizer_policy": s.get("palletizer_policy", "default"),
            "agv_dispatch_policy": s.get("agv_dispatch_policy", "default"),
            "lane_release_policy": s.get("lane_release_policy", "immediate"),
            "lane_release_kit_ratio": float(s.get("lane_release_kit_ratio", 0.5)),
            "lane_release_max_wait_s": s.get("lane_release_max_wait_s"),
            "agv_aging_scale_s": float(s.get("agv_aging_scale_s", 30.0)),
        }

    def check_support(
        self,
        layout: dict[str, Any],
        process: dict[str, Any],
        params: dict[str, Any],
    ) -> tuple[bool, str]:
        mode = infer_engine_mode(process)
        matrix = ENGINE_HOOK_MATRIX.get(mode, {h: False for h in ALL_HOOKS})
        p = self.get_hook_policies()
        rules = (process or {}).get("rules") or {}

        # Merge rule-level policy overrides too when checking support
        eff_batch = rules.get("batch_policy") or p["batch_policy"]
        eff_sku = rules.get("sku_policy") or p["sku_policy"]
        eff_pal = rules.get("palletizer_policy") or p["palletizer_policy"]
        eff_agv = rules.get("agv_dispatch_policy") or p["agv_dispatch_policy"]
        eff_lane = rules.get("lane_release_policy") or p["lane_release_policy"]

        if eff_batch != "volume_split" and not matrix["batch"]:
            return False, f"当前拓扑 {mode} 不支持 batch 决策钩子（请求 {eff_batch}）"
        if eff_sku != "default" and not matrix["sku"]:
            return False, f"当前拓扑 {mode} 不支持 sku 拆垛缓存决策钩子（请求 {eff_sku}）"
        if eff_pal != "default" and not matrix["palletizer"]:
            return False, f"当前拓扑 {mode} 不支持 palletizer 码垛选位钩子（请求 {eff_pal}）"
        if eff_agv == "wait_aging" and not mode.startswith("dual_line"):
            return False, f"{mode} 不支持 wait_aging"
        if eff_agv != "default" and not matrix["agv_dispatch"]:
            return False, f"当前拓扑 {mode} 不支持 agv_dispatch 派单钩子（请求 {eff_agv}）"
        if eff_lane != "immediate" and not matrix["lane_release"]:
            return False, f"当前拓扑 {mode} 不支持 lane_release 延迟占线钩子（请求 {eff_lane}）"
        return True, ""

    def rank_orders(self, orders: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
        adm = (self.settings or {}).get("admission_policy", "default")
        if adm == "fcfs" or adm == "default":
            return sorted(orders, key=lambda o: (o.get("release_minute", 0.0), o.get("order_id", "")))
        if adm == "largest_first":
            totals = Counter()
            for o in orders:
                totals[o["order_id"]] += int(o["boxes"])
            return sorted(orders, key=lambda o: (o.get("release_minute", 0.0), -totals[o["order_id"]], o.get("order_id", "")))
        if adm == "smallest_first":
            totals = Counter()
            for o in orders:
                totals[o["order_id"]] += int(o["boxes"])
            return sorted(orders, key=lambda o: (o.get("release_minute", 0.0), totals[o["order_id"]], o.get("order_id", "")))
        if adm in ("sku_overlap", "dispatch_reuse_priority"):
            sku_freq = Counter(o["sku"] for o in orders)
            return sorted(
                orders,
                key=lambda o: (o.get("release_minute", 0.0), -sku_freq[o["sku"]], o["sku"], -int(o["boxes"]), o.get("order_id", "")),
            )
        if adm == "weighted_score":
            w = dict((self.settings or {}).get("admission_weights") or {})
            w_boxes = float(w.get("boxes", -1.0))
            w_rel = float(w.get("release_second", 0.0))
            totals = Counter()
            for o in orders:
                totals[o["order_id"]] += int(o["boxes"])
            return sorted(
                orders,
                key=lambda o: (
                    o.get("release_minute", 0.0),
                    round(w_boxes * totals[o["order_id"]] + w_rel * float(o.get("release_minute", 0.0)) * 60.0, 6),
                    o.get("order_id", ""),
                ),
            )
        raise StrategyViolationError(f"不支持的排序策略: {adm}")

    def choose_palletizer(
        self,
        sku: str,
        palletizers: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> str | None:
        if not palletizers:
            return None
        pol = (self.settings or {}).get("palletizer_policy", "default")
        if pol == "earliest_available":
            return min(palletizers, key=lambda p: (p.get("busy_until", 0.0), p.get("queue_boxes", 0), p["id"]))["id"]
        if pol == "sku_affinity_balanced":
            return min(
                palletizers,
                key=lambda p: (p.get("queue_boxes", 0), 0 if p.get("active_sku") == sku else 1, p.get("busy_until", 0.0), p["id"]),
            )["id"]
        return min(palletizers, key=lambda p: (p.get("queue_boxes", 0), p["id"]))["id"]


def check_rule_hook_support(process: dict[str, Any]) -> tuple[bool, str]:
    """Validate that any policy hooks declared on process.rules are supported by the topology."""
    mode = infer_engine_mode(process)
    matrix = ENGINE_HOOK_MATRIX.get(mode, {h: False for h in ALL_HOOKS})
    rules = (process or {}).get("rules") or {}
    checks = [
        ("batch_policy", "volume_split", "batch"),
        ("sku_policy", "default", "sku"),
        ("palletizer_policy", "default", "palletizer"),
        ("agv_dispatch_policy", "default", "agv_dispatch"),
        ("lane_release_policy", "immediate", "lane_release"),
    ]
    for rkey, default_val, hook in checks:
        val = rules.get(rkey)
        if val is not None and val != default_val and not matrix.get(hook, False):
            return False, f"当前拓扑 {mode} 不支持 {hook} 决策钩子（rules.{rkey}={val}）"
    return True, ""


def strategy_code_digest(cls_or_obj: Any) -> str:
    """Compute a stable SHA-256 digest of a strategy implementation or declarative spec."""
    if getattr(cls_or_obj, "declarative_digest", None):
        return cls_or_obj.declarative_digest
    cls = cls_or_obj if isinstance(cls_or_obj, type) else cls_or_obj.__class__
    try:
        src = inspect.getsource(cls)
    except (OSError, TypeError):
        src = f"{cls.__module__}:{cls.__qualname__}"
    manifest_d = cls.manifest.to_dict() if hasattr(cls, "manifest") else {}
    return hashlib.sha256(
        json.dumps({"manifest": manifest_d, "source": src}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def list_all_strategies(hub) -> list[dict[str, Any]]:
    """Return capabilities & hook support matrix for all registered built-in and local strategies."""
    items: list[dict[str, Any]] = []
    for pid, cls in sorted(hub.registry._plugins.items()):
        if cls.manifest.kind != "strategy":
            continue
        st = hub.registry.plugin_status(pid)
        caps = cls.strategy_capabilities() if hasattr(cls, "strategy_capabilities") else {
            "id": cls.manifest.id,
            "name": cls.manifest.name,
            "version": cls.manifest.version,
            "supported_engines": ["dual_line_shipping", "dual_line", "palletizing", "conveyor", "agv"],
            "supported_hooks": ["admission", "palletizer"],
            "parameters_schema": dict(cls.manifest.settings_schema or {}),
            "deterministic": True,
            "failure_behavior": "fail_attempt_no_fallback",
            "builtin": bool(cls.manifest.builtin),
            "trusted": bool(cls.manifest.trusted),
        }
        caps["supported_engines"] = list(getattr(cls, "supported_engines", caps["supported_engines"]))
        caps["status"] = st["status"]
        caps["code_digest"] = strategy_code_digest(cls)
        items.append(caps)

    # Include any project-local declarative strategy definitions in .cad2sim/experiments/_strategies/
    if hub is not None and hasattr(hub, "ws"):
        sdir = hub.ws.experiments_dir / "_strategies"
        if sdir.is_dir():
            for p in sorted(sdir.glob("*.json")):
                try:
                    spec = json.loads(p.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "id": spec["strategy_id"],
                            "name": spec.get("name", spec["strategy_id"]),
                            "version": spec.get("version", "1.0.0"),
                            "supported_engines": spec.get("supported_engines", ["dual_line_shipping", "dual_line"]),
                            "supported_hooks": spec.get("supported_hooks", []),
                            "parameters_schema": spec.get("parameters_schema", {}),
                            "deterministic": bool(spec.get("deterministic", True)),
                            "failure_behavior": spec.get("failure_behavior", "fail_attempt_no_fallback"),
                            "builtin": False,
                            "trusted": True,
                            "execution_policy": spec.get("execution_policy", "declarative_dsl"),
                            "status": "ready",
                            "code_digest": spec.get("code_digest", ""),
                            "scope": "project_local",
                        }
                    )
                except Exception:
                    continue
    return items


def is_registered_strategy_or_extension(hub, strategy_id: str) -> bool:
    if not re.fullmatch(_STRATEGY_ID_RE_STR, strategy_id):
        return False
    st = hub.registry.plugin_status(strategy_id)
    if st["status"] == "ready":
        cls = hub.registry._plugins[strategy_id]
        return cls.manifest.kind == "strategy"
    if hub is not None and hasattr(hub, "ws"):
        sdir = hub.ws.experiments_dir / "_strategies"
        if (sdir / f"{strategy_id}.json").is_file():
            return True
    return False


def validate_settings(settings, schema):
    import jsonschema
    try:
        jsonschema.validate(settings, schema or {"type": "object", "maxProperties": 0})
    except jsonschema.ValidationError as exc:
        raise StrategyViolationError(f"策略参数无效: {exc.message}") from exc


def require_strategy_support(inst, layout, process, params):
    mode = infer_engine_mode(process)
    if mode not in getattr(inst, "supported_engines", (mode,)):
        raise StrategyViolationError(f"{inst.manifest.id} 不支持 {mode}")
    ok, reason = check_rule_hook_support(process)
    if ok and hasattr(inst, "check_support"):
        ok, reason = inst.check_support(layout, process, params)
    if not ok:
        raise StrategyViolationError(reason)


def resolve_strategy_instance(
    hub,
    strategy_id: str,
    strategy_params: dict[str, Any] | None = None,
    *,
    process: dict[str, Any] | None = None,
    frozen: dict | None = None,
):
    """Instantiate a registered or project-local declarative strategy with validation."""
    if not re.fullmatch(_STRATEGY_ID_RE_STR, strategy_id):
        raise StrategyViolationError("非法策略编号")
    if hub.registry.plugin_status(strategy_id)["status"] == "ready":
        cls = hub.registry._plugins[strategy_id]
        if cls.manifest.kind != "strategy":
            raise StrategyViolationError(f"{strategy_id} 不是策略插件")
        validate_settings(strategy_params or {}, cls.manifest.settings_schema)
        return hub.registry.get(strategy_id, settings=strategy_params or {})
    if hub is not None and hasattr(hub, "ws"):
        local_p = hub.ws.experiments_dir / "_strategies" / f"{strategy_id}.json"
        if strategy_id in frozen if frozen is not None else local_p.is_file():
            spec = frozen[strategy_id] if frozen is not None else json.loads(local_p.read_text(encoding="utf-8"))
            if spec.get("strategy_id") != strategy_id:
                raise StrategyViolationError("策略文件与编号不匹配")
            if spec.get("execution_policy") != "declarative_dsl":
                raise StrategyViolationError("仅支持声明式扩展，请重新核验历史策略")
            merged = dict(spec.get("policies") or {})
            merged.update(strategy_params or {})
            validate_settings(merged, CompositePolicyStrategy.manifest.settings_schema)
            inst = CompositePolicyStrategy(settings=merged)
            inst.declarative_digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            inst.manifest = PluginManifest(
                id=spec["strategy_id"],
                name=spec.get("name", spec["strategy_id"]),
                kind="strategy",
                version=spec.get("version", "1.0.0"),
                entrypoint="cad2sim.plugins.strategies.policies:CompositePolicyStrategy",
                builtin=False,
                trusted=True,
            )
            inst.supported_engines = tuple(spec.get("supported_engines") or CompositePolicyStrategy.supported_engines)
            return inst
    raise StrategyViolationError(f"未找到可用策略: {strategy_id}")


# --- P8 Controlled Project-Local Strategy Extensions & Sanitized Distillation ---

_STRATEGY_ID_RE_STR = r"^[a-z0-9][a-z0-9._-]{2,63}$"


def create_strategy_extension(
    hub,
    *,
    strategy_id: str,
    name: str,
    version: str = "1.0.0",
    proposal: dict[str, Any],
    policies: dict[str, Any],
    supported_engines: list[str] | None = None,
    execution_policy: str = "declarative_dsl",
    approved_by_user: bool = False,
    sandbox_script: str | None = None,
    sandbox_timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Create a frozen, experiment-local controlled strategy extension without mutating global defaults.

    - Defaults strictly to `declarative_dsl` (schema-validated hook composition & weighted scoring, zero arbitrary eval).
    - Script probes are disabled: the Python -I option is not a sandbox.
    """
    import jsonschema

    if not re.fullmatch(_STRATEGY_ID_RE_STR, strategy_id):
        raise StrategyViolationError(f"非法策略编号: {strategy_id}（需为小写字母数字与 ._-，长度 3..64）")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise StrategyViolationError(f"策略版本号必须符合 SemVer: {version}")
    if hub.registry.plugin_status(strategy_id)["status"] == "ready":
        raise StrategyViolationError(f"策略编号与内置策略冲突，禁止覆盖内置策略: {strategy_id}")

    required_proposal_keys = ("problem", "hypothesis", "tunable_hooks", "expected_change", "failure_risk", "test_scenarios")
    missing_p = [k for k in required_proposal_keys if not proposal.get(k)]
    if missing_p:
        raise StrategyViolationError(f"策略提案缺少必填说明项: {', '.join(missing_p)}")

    if execution_policy not in ("declarative_dsl", "approved_local_sandbox"):
        raise StrategyViolationError(f"不支持的执行权限策略: {execution_policy}")

    if execution_policy != "declarative_dsl" or sandbox_script is not None:
        raise StrategyViolationError("未提供受限脚本执行环境，仅支持声明式策略，禁止通过工具运行脚本")

    # Validate declarative policies against CompositePolicyStrategy settings schema
    try:
        jsonschema.validate(instance=policies, schema=CompositePolicyStrategy.manifest.settings_schema)
    except jsonschema.ValidationError as exc:
        raise StrategyViolationError(f"声明式策略参数不符合契约: {exc.message}") from exc

    engines = list(supported_engines or ["dual_line_shipping", "dual_line"])
    unknown_e = [e for e in engines if e not in ENGINE_HOOK_MATRIX]
    if unknown_e:
        raise StrategyViolationError(f"未知引擎拓扑: {unknown_e}")

    supported_hooks = [
        h
        for h in ALL_HOOKS
        if any(ENGINE_HOOK_MATRIX[e].get(h, False) for e in engines)
    ]
    code_digest = hashlib.sha256(
        json.dumps(
            {
                "strategy_id": strategy_id,
                "version": version,
                "execution_policy": execution_policy,
                "policies": policies,
                "sandbox_script": sandbox_script or "",
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    dep_digest = hashlib.sha256(json.dumps({"runtime": "cad2sim-builtin-policies-1.0.0"}).encode("utf-8")).hexdigest()[:16]

    spec = {
        "strategy_id": strategy_id,
        "name": name,
        "version": version,
        "code_digest": code_digest,
        "dependency_digest": dep_digest,
        "supported_engines": engines,
        "supported_hooks": supported_hooks,
        "parameters_schema": CompositePolicyStrategy.manifest.settings_schema,
        "policies": copy.deepcopy(policies),
        "proposal": copy.deepcopy(proposal),
        "execution_policy": execution_policy,
        "approved_by_user": bool(approved_by_user),
        "deterministic": True,
        "failure_behavior": "fail_attempt_no_fallback",
        "scope": "project_local",
    }

    sdir = hub.ws.experiments_dir / "_strategies"
    with hub.ws.write_lock():
        sdir.mkdir(parents=True, exist_ok=True)
        out_path = sdir / f"{strategy_id}.json"
        if out_path.is_file():
            old = json.loads(out_path.read_text(encoding="utf-8"))
            if old.get("version") == version and old.get("code_digest") != code_digest:
                raise StrategyViolationError(
                    f"策略 {strategy_id}@{version} 已存在且内容不同，请递增版本号而非覆盖旧版本"
                )
            if old != spec:
                old_version = tuple(map(int, old["version"].split(".")))
                if tuple(map(int, version.split("."))) <= old_version:
                    raise StrategyViolationError("策略内容变更必须递增版本号")
                hub.ws.write_json(sdir / "history" / strategy_id / (old["version"] + ".json"), old)
        hub.ws.write_json(out_path, spec)

    return {
        "strategy_id": strategy_id,
        "version": version,
        "code_digest": code_digest,
        "scope": "project_local",
        "execution_policy": execution_policy,
        "path": str(out_path),
        "spec": spec,
    }


def distill_strategy_card(
    hub,
    *,
    experiment_id: str,
    candidate_id: str,
    capability_id: str,
    version: str = "1.0.0",
    title_zh: str,
    applicable_conditions: list[str],
    non_applicable_conditions: list[str],
    parameter_ranges: dict[str, Any],
    maintenance_cost_note: str,
    negative_case_evidence: dict[str, Any],
    second_topology_evidence: dict[str, Any],
    legacy_regression_verified: bool,
    synthetic_examples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Distill a verified experimental strategy into a sanitized capability-card proposal.

    NEVER mutates global catalog.json or default strategies!
    Strictly blocks customer data leakage (project name, source filenames, customer strings, paths).
    """
    import re
    from cad2sim.core import experiments as exp_mod
    from cad2sim.recipes.runner import scan_for_customer_leakage

    if not re.fullmatch(r"^[a-z0-9][a-z0-9._-]{2,63}$", capability_id):
        raise StrategyViolationError(f"非法能力卡编号: {capability_id}")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise StrategyViolationError(f"非法能力卡版本: {version}")
    if not legacy_regression_verified:
        raise StrategyViolationError("提炼通用策略必须先完成历史默认策略回归验证（legacy_regression_verified=True）")
    if not negative_case_evidence or not str(negative_case_evidence.get("description") or "").strip():
        raise StrategyViolationError("必须提供至少一个策略失效或反向排序反例证据（negative_case_evidence）")
    if not second_topology_evidence or not str(second_topology_evidence.get("topology") or "").strip():
        raise StrategyViolationError("必须提供第二个非目标项目拓扑的验证证据（second_topology_evidence）")

    ws = hub.ws
    spec = exp_mod.load_experiment_spec(ws, experiment_id)
    state = exp_mod.load_experiment_state(ws, experiment_id)
    if candidate_id not in state["candidates"]:
        raise StrategyViolationError(f"实验中不存在候选: {candidate_id}")
    cand = state["candidates"][candidate_id]
    if cand.get("status") != "completed":
        raise StrategyViolationError(f"候选 {candidate_id} 尚未通过完整审查（status={cand.get('status')}），不可提炼")

    # Verify positive evidence: genuine hook decision diff (not merely a renamed default!)
    cand_atts = [a for a in state["attempts"].values() if a["candidate_id"] == candidate_id and a["status"] == "ok"]
    if not cand_atts or any(a.get("physically_valid") != "pass" for a in cand_atts):
        raise StrategyViolationError(f"候选 {candidate_id} 缺少物理有效审查记录")
    total_changed = sum(int((a.get("hook_stats") or {}).get("total_changed", 0)) for a in cand_atts)
    if total_changed <= 0:
        raise StrategyViolationError(
            f"候选 {candidate_id} 的决策钩子实际改变次数为 0（仅改名未改变真实决策），拒绝提炼为新算法"
        )

    snapshot = exp_mod.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    for attempt in cand_atts:
        exp_mod.verify_attempt_files(ws, exp_mod.experiment_dir(ws, experiment_id), attempt)
    card = {
        "capability_id": capability_id,
        "version": version,
        "kind": "strategy",
        "state": "candidate",
        "title_zh": title_zh,
        "strategy_id": cand["strategy"],
        "strategy_version": cand.get("strategy_version", "1.0.0"),
        "strategy_digest": cand.get("strategy_digest", ""),
        "strategy_params": copy.deepcopy(cand.get("strategy_params") or {}),
        "rule_overrides": copy.deepcopy(cand.get("rule_overrides") or {}),
        "policies": snapshot.get("strategies", {}).get(cand["strategy"], {}).get("policies", {}),
        "applicable_conditions": list(applicable_conditions),
        "non_applicable_conditions": list(non_applicable_conditions),
        "parameter_ranges": copy.deepcopy(parameter_ranges),
        "maintenance_cost_note": maintenance_cost_note,
        "verification": {
            "positive": True,
            "positive_summary": {
                "hook_changed_decisions": total_changed,
                "physically_valid": "pass",
            },
            "negative": True,
            "negative_summary": copy.deepcopy(negative_case_evidence),
            "second_topology": copy.deepcopy(second_topology_evidence),
            "legacy_regression": True,
            "missing_evidence": False,
            "recovery": False,
            "dependencies": snapshot.get("dependencies") == exp_mod.tool_runtime_version().get("dependencies"),
        },
        "synthetic_examples": list(synthetic_examples or []),
        "promotion_note": "本能力卡仅作为待人工评审的候选项保存于实验产物目录，未自动写入全局 catalog.json 或修改默认策略。",
    }

    # Strict customer-data leakage scan (built-in patterns + project-specific identifiers!)
    leaks = list(scan_for_customer_leakage(card))
    card_text = json.dumps(card, ensure_ascii=False)
    manifest = ws.load_manifest()
    private_tokens = [ws.root.name, manifest.get("name", "")]
    for src in manifest.get("sources") or []:
        p = Path(src.get("path", ""))
        if p.name:
            private_tokens.extend([p.name, p.stem])
    for tok in private_tokens:
        tok = tok.strip().casefold()
        if len(tok) >= 3 and tok in card_text.casefold():
            leaks.append(f"project_private_token:{tok}")
    if leaks:
        raise StrategyViolationError(f"能力卡包含客户/项目私有信息，已拦截提炼：{sorted(set(leaks))}")

    out_path = exp_mod.experiment_dir(ws, experiment_id) / "artifacts" / f"distilled_{capability_id}_{version}.json"
    with ws.write_lock():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        ws.write_json(out_path, card)

    return {
        "capability_id": capability_id,
        "version": version,
        "state": "candidate",
        "saved_path": str(out_path),
        "global_catalog_modified": False,
        "card": card,
    }
