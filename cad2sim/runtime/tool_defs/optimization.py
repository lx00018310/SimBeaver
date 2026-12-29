"""Tool definitions and handlers for the `optimization` domain."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import jsonschema

from cad2sim.core import changes, model
from cad2sim.core.experiments import ExperimentError
from cad2sim.core.validator import validate_document
from cad2sim.core.workspace import DeliveryConflictError
from cad2sim.runtime.contracts import CAD2SIM_API_VERSION, PluginError
from cad2sim.runtime.registry import PluginRegistry, create_default_registry


from cad2sim.runtime.tool_defs._common import (
    LEGACY_TOOL_ZH_METADATA,
    error_response,
    ok_response,
    probe_environment,
)

class OptimizationHandlersMixin:
    def _handle_list_strategies(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.strategies.policies import (
            ALL_HOOKS,
            ENGINE_HOOK_MATRIX,
            list_all_strategies,
        )

        hub = None
        if ctx.get("hub") is not None or (ctx.get("pm") is not None and (args.get("project_id") or ctx.get("project_id"))):
            hub = self._resolve_hub(args, ctx)

        class _StubHub:
            def __init__(self, reg):
                self.registry = reg

        items = list_all_strategies(hub if hub is not None else _StubHub(self.registry))
        em = args.get("engine_mode")
        hk = args.get("hook")
        if em:
            items = [it for it in items if em in (it.get("supported_engines") or [])]
        if hk:
            items = [it for it in items if hk in (it.get("supported_hooks") or [])]
        return ok_response(
            f"共 {len(items)} 个可用调度策略",
            {
                "strategies": items,
                "hooks": list(ALL_HOOKS),
                "engine_hook_matrix": ENGINE_HOOK_MATRIX,
            },
        )

    def _handle_validate_strategy(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.strategies.policies import (
            ENGINE_HOOK_MATRIX,
            StrategyViolationError,
            check_rule_hook_support,
            infer_engine_mode,
            resolve_strategy_instance,
            strategy_code_digest,
        )

        hub = None
        if ctx.get("hub") is not None or (ctx.get("pm") is not None and (args.get("project_id") or ctx.get("project_id"))):
            hub = self._resolve_hub(args, ctx)

        class _StubHub:
            def __init__(self, reg):
                self.registry = reg

        eff_hub = hub if hub is not None else _StubHub(self.registry)
        strategy_id = args["strategy"]
        strategy_params = dict(args.get("strategy_params") or {})
        rule_overrides = dict(args.get("rule_overrides") or {})

        # Resolve topology process/layout
        if hub is not None and hub.ws.read_ir("process"):
            layout = hub.ws.read_ir("layout") or {}
            process = dict(hub.ws.read_ir("process") or {})
            params = hub.ws.resolve_params()
            mode = args.get("engine_mode") or infer_engine_mode(process)
        else:
            mode = args.get("engine_mode") or "dual_line_shipping"
            if mode not in ENGINE_HOOK_MATRIX:
                return error_response("failed", f"未知引擎模式: {mode}", "invalid_engine_mode")
            layout = {}
            params = {}
            if mode == "dual_line_shipping":
                process = {"rules": {"scheduler": "dual_line", "loading_fleet": 2}}
            elif mode == "dual_line":
                process = {"rules": {"scheduler": "dual_line"}}
            else:
                process = {"mode": mode, "rules": {}}
        if rule_overrides:
            process = dict(process)
            process["rules"] = dict(process.get("rules") or {}, **rule_overrides)

        # Schema check if registered builtin plugin
        st = self.registry.plugin_status(strategy_id)
        if st["status"] == "ready":
            cls = self.registry._plugins[strategy_id]
            if cls.manifest.kind != "strategy":
                return error_response("failed", f"插件 {strategy_id} 不是策略插件", "not_a_strategy")
            if strategy_params and cls.manifest.settings_schema:
                try:
                    jsonschema.validate(instance=strategy_params, schema=cls.manifest.settings_schema)
                except jsonschema.ValidationError as exc:
                    return error_response(
                        "failed",
                        f"策略参数不合法: {exc.message}",
                        "invalid_strategy_params",
                        data={"valid": False, "strategy": strategy_id, "engine_mode": mode},
                    )
        try:
            inst = resolve_strategy_instance(eff_hub, strategy_id, strategy_params, process=process)
        except StrategyViolationError as exc:
            return error_response(
                "failed",
                str(exc),
                "strategy_not_found",
                data={"valid": False, "strategy": strategy_id, "engine_mode": mode},
            )

        rule_ok, rule_reason = check_rule_hook_support(process)
        if not rule_ok:
            return error_response(
                "unsupported",
                rule_reason,
                "unsupported_hook",
                data={"valid": False, "supported": False, "strategy": strategy_id, "engine_mode": mode, "reason": rule_reason},
            )
        if hasattr(inst, "check_support"):
            ok_s, s_reason = inst.check_support(layout, process, params)
            if not ok_s:
                return error_response(
                    "unsupported",
                    s_reason,
                    "unsupported_strategy_hook",
                    data={"valid": False, "supported": False, "strategy": strategy_id, "engine_mode": mode, "reason": s_reason},
                )
        return ok_response(
            f"策略 {strategy_id} 在拓扑 {mode} 下校验通过",
            {
                "valid": True,
                "supported": True,
                "strategy": strategy_id,
                "version": inst.manifest.version,
                "code_digest": strategy_code_digest(inst),
                "engine_mode": mode,
                "hook_support": ENGINE_HOOK_MATRIX.get(mode, {}),
                "effective_hook_policies": inst.get_hook_policies() if hasattr(inst, "get_hook_policies") else {},
            },
        )

    def _handle_create_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.create_experiment(
            hub,
            name=args.get("name", ""),
            base_revision=args.get("base_revision"),
            scenarios=args.get("scenarios"),
            seeds=args.get("seeds"),
            verification_seeds=args.get("verification_seeds"),
            baseline_strategy=args.get("baseline_strategy"),
            baseline_profile=args.get("baseline_profile"),
            goal_constraints=args.get("goal_constraints"),
            objectives=args.get("objectives"),
            allowed_changes=args.get("allowed_changes"),
            budget=args.get("budget"),
            experiment_id=args.get("experiment_id"),
        )
        return ok_response(
            f"已创建冻结实验 {res['experiment_id']}",
            res,
            effective_revision=res["base_revision"],
        )

    def _handle_propose_candidates(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.propose_candidates(
            hub,
            args["experiment_id"],
            args["proposals"],
            expected_version=args.get("expected_version"),
            request_id=args.get("request_id"),
        )
        return ok_response(
            f"已受理 {len(res['accepted'])} 项、去重 {len(res['deduplicated'])} 项、拒绝 {len(res['rejected'])} 项候选",
            res,
            request_id=args.get("request_id"),
        )

    def _handle_run_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.run_experiment_queue(
            hub,
            args["experiment_id"],
            candidate_ids=args.get("candidate_ids"),
            max_workers=args.get("max_workers"),
            max_wall_seconds=args.get("max_wall_seconds"),
        )
        return ok_response(f"实验 {args['experiment_id']} 执行状态：{res['status']}", res)

    def _handle_experiment_status(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        eid = args.get("experiment_id")
        if not eid:
            exps = experiments.list_experiments(hub.ws)
            return ok_response(f"工程共有 {len(exps)} 个实验", {"experiments": exps})
        res = experiments.get_experiment_status(hub, eid)
        return ok_response(f"实验 {eid} 当前状态：{res['status']}", res)

    def _handle_pause_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.pause_experiment(
            hub,
            args["experiment_id"],
            expected_version=args.get("expected_version"),
            reason=args.get("reason", "user_paused"),
        )
        return ok_response(f"实验 {args['experiment_id']} 已暂停", res)

    def _handle_resume_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.resume_experiment(
            hub,
            args["experiment_id"],
            expected_version=args.get("expected_version"),
        )
        return ok_response(f"实验 {args['experiment_id']} 已核验并恢复", res)

def register(catalog) -> None:
    catalog.register(
        {
            "tool_id": "list_strategies",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "standard",
            "title_zh": "列出可用调度策略与决策钩子能力矩阵",
            "description_zh": "只读列出内置策略与当前工程私有扩展策略的版本、支持引擎、支持决策钩子、参数契约与代码摘要。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "engine_mode": {"type": "string"},
                    "hook": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_strategies,
    )

    catalog.register(
        {
            "tool_id": "validate_strategy",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "check",
            "title_zh": "校验调度策略声明与拓扑适用性",
            "description_zh": "按工程当前确认拓扑或指定 engine_mode 只读校验策略 ID、参数契约与决策钩子支持矩阵，不注册且不执行任意代码。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["strategy"],
                "properties": {
                    "project_id": {"type": "string"},
                    "strategy": {"type": "string", "minLength": 1},
                    "strategy_params": {"type": "object"},
                    "rule_overrides": {"type": "object"},
                    "engine_mode": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_validate_strategy,
    )

    catalog.register(
        {
            "tool_id": "create_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "创建冻结对照实验",
            "description_zh": "冻结当前已确认工程版本、工况、需求台账与输入快照，创建隔离的私有实验台账，不修改正式设计或主交付物。",
            "scope": "revision",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string"},
                    "name": {"type": "string"},
                    "base_revision": {"type": "string"},
                    "scenarios": {"type": "array", "items": {"type": "object"}},
                    "seeds": {"type": "array", "items": {"type": "integer"}},
                    "verification_seeds": {"type": "array", "items": {"type": "integer"}},
                    "baseline_strategy": {"type": "string"},
                    "baseline_profile": {"type": "string"},
                    "goal_constraints": {"type": "array", "items": {"type": "object"}},
                    "objectives": {"type": "array", "items": {"type": "object"}},
                    "allowed_changes": {"type": "object"},
                    "budget": {"type": "object"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_create_experiment,
    )

    catalog.register(
        {
            "tool_id": "propose_candidates",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "提案并校验实验候选方案",
            "description_zh": "按固定资源层（A）与获准资源层（B）校验候选方案、按规范配置去重并记录拒绝理由，不执行仿真且不修改确认设计。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id", "proposals"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "expected_version": {"type": "integer", "minimum": 1},
                    "request_id": {"type": "string", "minLength": 1},
                    "proposals": {"type": "array", "minItems": 1, "items": {"type": "object"}},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_propose_candidates,
    )

    catalog.register(
        {
            "tool_id": "run_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "在预算内隔离执行实验候选",
            "description_zh": "以冻结快照和有界预算执行实验基准与待算候选（支持顺序或有界进程并行），逐项运行独立审查与诊断，绝不覆盖正式运行与主页面。",
            "scope": "project",
            "side_effect": "simulate",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "candidate_ids": {"type": "array", "items": {"type": "string"}},
                    "max_workers": {"type": "integer", "minimum": 1, "maximum": 16},
                    "max_wall_seconds": {"type": "number", "exclusiveMinimum": 0},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_run_experiment,
    )

    catalog.register(
        {
            "tool_id": "experiment_status",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询实验状态与剩余预算",
            "description_zh": "只读查询实验排队、完成、失败、跳过计数、剩余预算、过期状态及候选列表。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_experiment_status,
    )

    catalog.register(
        {
            "tool_id": "pause_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "暂停实验执行",
            "description_zh": "在任务边界标记实验为暂停状态，保留已提交的原子尝试记录与检查点。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "expected_version": {"type": "integer", "minimum": 1},
                    "reason": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_pause_experiment,
    )

    catalog.register(
        {
            "tool_id": "resume_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "核验快照并恢复实验",
            "description_zh": "恢复前校验冻结快照与已完成尝试摘要，自动隔离损坏产物并仅重排未完成项。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "expected_version": {"type": "integer", "minimum": 1},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_resume_experiment,
    )

