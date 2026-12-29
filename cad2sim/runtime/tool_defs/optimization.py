"""Tool definitions and handlers for the `optimization` domain."""

from __future__ import annotations

from typing import Any
import jsonschema

from cad2sim.runtime.tool_defs._common import (
    error_response,
    ok_response,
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

        if mode not in getattr(inst, "supported_engines", (mode,)):
            return error_response("unsupported", f"{strategy_id} 不支持 {mode}", "unsupported_strategy_hook",
                                  data={"valid": False, "supported": False, "engine_mode": mode})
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
        candidate_ids = args.get("candidate_ids")
        if args.get("retry_candidate_ids"):
            rq = experiments.requeue_failed_candidates(
                hub,
                args["experiment_id"],
                list(args["retry_candidate_ids"]),
                reason=args.get("retry_reason", ""),
            )
            if rq["refused"] and not rq["requeued"]:
                return error_response("conflict", "没有可重排的失败候选", "nothing_to_requeue", data=rq)
            candidate_ids = (list(candidate_ids) if candidate_ids else []) + rq["requeued"]
        res = experiments.run_experiment_queue(
            hub,
            args["experiment_id"],
            candidate_ids=candidate_ids,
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

    def _handle_create_strategy_extension(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.strategies.policies import create_strategy_extension

        hub = self._resolve_hub(args, ctx)
        res = create_strategy_extension(
            hub,
            strategy_id=args["strategy_id"],
            name=args["name"],
            version=args.get("version", "1.0.0"),
            proposal=args["proposal"],
            policies=args["policies"],
            supported_engines=args.get("supported_engines"),
            execution_policy=args.get("execution_policy", "declarative_dsl"),
            approved_by_user=bool(args.get("approved_by_user", False)),
            sandbox_script=args.get("sandbox_script"),
            sandbox_timeout_s=float(args.get("sandbox_timeout_s", 5.0)),
        )
        return ok_response(f"已创建实验私有策略扩展 {res['strategy_id']}@{res['version']}", res)

    def _handle_optimize_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.kernel.optimization import optimize_experiment

        hub = self._resolve_hub(args, ctx)
        res = optimize_experiment(
            hub,
            args["experiment_id"],
            max_rounds=int(args.get("max_rounds", 4)),
            max_workers=args.get("max_workers"),
            include_layer_b=args.get("include_layer_b"),
            stop_on_first_feasible=args.get("stop_on_first_feasible"),
        )
        return ok_response(
            f"自动寻优结束（停止原因：{res['stop_reason']}）",
            res,
        )

    def _handle_compare_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.kernel.optimization import compare_experiment

        hub = self._resolve_hub(args, ctx)
        res = compare_experiment(
            hub,
            args["experiment_id"],
            persist=bool(args.get("persist", False)),
        )
        return ok_response(
            f"实验比较完成：有效 {res['coverage']['valid_candidates']} 项，达标 {res['coverage']['feasible_candidates']} 项",
            res,
        )

    def _handle_deliver_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.outputs.compare_html import deliver_experiment_compare

        hub = self._resolve_hub(args, ctx)
        res = deliver_experiment_compare(
            hub,
            args["experiment_id"],
            max_embed_mb=float(args.get("max_embed_mb", 40.0)),
            conflict_policy=args.get("conflict_policy", "reject"),
            embed_candidate_ids=args.get("embed_candidate_ids"),
        )
        return ok_response(
            f"已将实验对比页发布至工程根目录 {res['filename']}（嵌入 {len(res['embedded_candidates'])} 套回放，{res['size_mb']} MB）",
            res,
            artifacts=[{"kind": "html", "path": res["html_path"], "sha256": res["sha256"]}],
        )

    def _handle_deliver_candidate(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.outputs.compare_html import deliver_single_candidate

        hub = self._resolve_hub(args, ctx)
        res = deliver_single_candidate(
            hub,
            args["experiment_id"],
            args["candidate_id"],
            scenario_id=args.get("scenario_id"),
            seed=args.get("seed"),
            conflict_policy=args.get("conflict_policy", "reject"),
        )
        return ok_response(
            f"已将候选 {args['candidate_id']} 独立导出至工程根目录 {res['filename']}",
            res,
            run_id=res.get("run_id"),
            artifacts=[{"kind": "html", "path": res["html_path"], "sha256": res["sha256"]}],
        )

    def _handle_propose_adoption(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.propose_adoption(
            hub,
            args["experiment_id"],
            args["candidate_id"],
            reason=args.get("reason", ""),
            request_id=args.get("request_id"),
        )
        return ok_response(
            f"已生成采纳变更草稿 {res.get('draft_id')}（待人工确认，尚未修改正式设计）",
            res,
            effective_revision=res.get("base_revision"),
        )

    def _handle_verify_adopted_run(self, args, ctx):
        from cad2sim.core.experiments import verify_adopted_run

        result = verify_adopted_run(self._resolve_hub(args, ctx), args["experiment_id"], args["candidate_id"],
                                    args["formal_run_id"])
        return ok_response("采纳结果核对完成", {"validation": result}, run_id=args["formal_run_id"])

    def _handle_reproduce_candidate(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.reproduce_candidate(
            hub,
            args["experiment_id"],
            args["candidate_id"],
            execute=bool(args.get("execute", False)),
            scenario_id=args.get("scenario_id"),
            seed=args.get("seed"),
        )
        return ok_response(
            f"复现等级：{res['reproducibility_level']}（{'已完成预算内复算' if args.get('execute') else '已生成只读复现清单'}）",
            res,
        )

    def _handle_archive_experiment(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core import experiments

        hub = self._resolve_hub(args, ctx)
        res = experiments.archive_experiment(
            hub,
            args["experiment_id"],
            expected_version=args.get("expected_version"),
            reason=args.get("reason", ""),
        )
        return ok_response(f"实验 {args['experiment_id']} 已受保护归档", res)

    def _handle_distill_strategy(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.plugins.strategies.policies import distill_strategy_card

        hub = self._resolve_hub(args, ctx)
        res = distill_strategy_card(
            hub,
            experiment_id=args["experiment_id"],
            candidate_id=args["candidate_id"],
            capability_id=args["capability_id"],
            version=args.get("version", "1.0.0"),
            title_zh=args["title_zh"],
            applicable_conditions=args["applicable_conditions"],
            non_applicable_conditions=args["non_applicable_conditions"],
            parameter_ranges=args["parameter_ranges"],
            maintenance_cost_note=args["maintenance_cost_note"],
            negative_case_evidence=args["negative_case_evidence"],
            second_topology_evidence=args["second_topology_evidence"],
            legacy_regression_verified=bool(args["legacy_regression_verified"]),
            synthetic_examples=args.get("synthetic_examples"),
        )
        return ok_response(f"已生成待评审通用策略能力卡草稿 {res['capability_id']}@{res['version']}", res)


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
    from cad2sim.plugins.strategies.policies import ALL_HOOKS, ENGINE_HOOK_MATRIX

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
                    "engine_mode": {"enum": list(ENGINE_HOOK_MATRIX)},
                    "hook": {"enum": list(ALL_HOOKS)},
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
                    "retry_candidate_ids": {"type": "array", "items": {"type": "string"}},
                    "retry_reason": {"type": "string"},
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

    catalog.register(
        {
            "tool_id": "create_strategy_extension",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "standard",
            "title_zh": "受控创建实验私有调度策略扩展",
            "description_zh": "基于结构化提案在工程私有实验目录创建冻结的声明式策略扩展（不执行本地脚本），不修改全局默认策略。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["strategy_id", "name", "proposal", "policies"],
                "properties": {
                    "project_id": {"type": "string"},
                    "strategy_id": {"type": "string", "minLength": 3},
                    "name": {"type": "string", "minLength": 1},
                    "version": {"type": "string"},
                    "proposal": {"type": "object"},
                    "policies": {"type": "object"},
                    "supported_engines": {"type": "array", "items": {"type": "string"}},
                    "execution_policy": {"type": "string", "enum": ["declarative_dsl"]},
                    "approved_by_user": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_create_strategy_extension,
    )

    catalog.register(
        {
            "tool_id": "optimize_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.kernel",
            "kind": "standard",
            "title_zh": "执行确定性分层自动寻优",
            "description_zh": "在冻结快照与预算内运行多轮确定性寻优（基准→Layer A 单因素→依赖结果的组合与细化→获准 Layer B 资源探测与边界回测→独立复核种子），记录停止原因与未覆盖空间。",
            "scope": "project",
            "side_effect": "simulate",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "max_rounds": {"type": "integer", "minimum": 1, "maximum": 10},
                    "max_workers": {"type": "integer", "minimum": 1, "maximum": 16},
                    "include_layer_b": {"type": "boolean"},
                    "stop_on_first_feasible": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_optimize_experiment,
    )

    catalog.register(
        {
            "tool_id": "compare_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.kernel",
            "kind": "standard",
            "title_zh": "分层多目标比较与 Pareto 选集",
            "description_zh": "基于已审查候选按 A/B 层输出指标对比、非支配 Pareto 集、最快/最省资源/最低成本/最低能耗/综合推荐及排除项，缺失指标不按零值参与比较。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "persist": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_compare_experiment,
    )

    catalog.register(
        {
            "tool_id": "deliver_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "standard",
            "title_zh": "更新离线 HTML 的方案对比页",
            "description_zh": "核验所有嵌入轨迹与独立审查摘要后，更新根目录 cad2sim_offline.html 中的方案对比页，保留主仿真和其他页面。",
            "scope": "project",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "max_embed_mb": {"type": "number", "exclusiveMinimum": 0},
                    "embed_candidate_ids": {"type": "array", "items": {"type": "string"}},
                    "conflict_policy": {"type": "string", "enum": ["reject", "overwrite", "backup_and_replace"]},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_deliver_experiment,
    )

    catalog.register(
        {
            "tool_id": "deliver_candidate",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "standard",
            "title_zh": "更新离线 HTML 的候选回放页",
            "description_zh": "将已验证候选作为单独页面写入 cad2sim_offline.html，保留其他页面，不修改确认设计。",
            "scope": "project",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id", "candidate_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "candidate_id": {"type": "string", "minLength": 1},
                    "scenario_id": {"type": "string"},
                    "seed": {"type": "integer"},
                    "conflict_policy": {"type": "string", "enum": ["reject", "overwrite", "backup_and_replace"]},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_deliver_candidate,
    )

    catalog.register(
        {
            "tool_id": "propose_adoption",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "基于已验证候选生成正式采纳变更草稿",
            "description_zh": "核对实验未过期、候选已过审且策略可用后，通过既有 changes 草稿机制生成最小差异与验证清单，不直接改写确认设计或主页面。",
            "scope": "revision",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id", "candidate_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "candidate_id": {"type": "string", "minLength": 1},
                    "reason": {"type": "string"},
                    "request_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_propose_adoption,
    )
    catalog.register(
        dict(tool_id="verify_adopted_run", version="1.0.0", provider="cad2sim.core", kind="check",
             title_zh="核对正式运行与已采纳候选", description_zh="核验首工况首种子的审查证据并比较正式运行 KPI。",
             scope="project", side_effect="read_only", output_schema={"type": "object"},
             input_schema={"type": "object", "additionalProperties": False,
                           "required": ["experiment_id", "candidate_id", "formal_run_id"],
                           "properties": {key: {"type": "string", "minLength": 1} for key in
                                          ("project_id", "experiment_id", "candidate_id", "formal_run_id")}}),
        catalog._handle_verify_adopted_run,
    )

    catalog.register(
        {
            "tool_id": "reproduce_candidate",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "生成候选复现清单或执行预算内复算",
            "description_zh": "评估复现等级（同版本精确复算 / 跨版本可比较 / 仅历史只读）并持久化 reproduction.json；默认只读不耗预算，传 execute=true 时在预算内重跑并核对摘要与 KPI。",
            "scope": "project",
            "side_effect": "simulate",
            "input_schema": {
                "type": "object",
                "required": ["experiment_id", "candidate_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "candidate_id": {"type": "string", "minLength": 1},
                    "execute": {"type": "boolean"},
                    "scenario_id": {"type": "string"},
                    "seed": {"type": "integer"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_reproduce_candidate,
    )

    catalog.register(
        {
            "tool_id": "archive_experiment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "受保护归档实验记录",
            "description_zh": "显式将非运行态实验标记为归档状态，完整保护冻结快照、审计证据及被根目录交付物引用的数据。",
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
        catalog._handle_archive_experiment,
    )

    catalog.register(
        {
            "tool_id": "distill_strategy",
            "version": "1.0.0",
            "provider": "cad2sim.plugins",
            "kind": "standard",
            "title_zh": "脱敏提炼策略通用能力卡提案",
            "description_zh": "核验正例决策差异、反例/反向场景、第二拓扑验证、旧策略回归与客户信息泄漏扫描后，生成待评审能力卡草稿（绝不自动改写全局目录或默认策略）。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": [
                    "experiment_id",
                    "candidate_id",
                    "capability_id",
                    "title_zh",
                    "applicable_conditions",
                    "non_applicable_conditions",
                    "parameter_ranges",
                    "maintenance_cost_note",
                    "negative_case_evidence",
                    "second_topology_evidence",
                    "legacy_regression_verified",
                ],
                "properties": {
                    "project_id": {"type": "string"},
                    "experiment_id": {"type": "string", "minLength": 1},
                    "candidate_id": {"type": "string", "minLength": 1},
                    "capability_id": {"type": "string", "minLength": 3},
                    "version": {"type": "string"},
                    "title_zh": {"type": "string", "minLength": 1},
                    "applicable_conditions": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "non_applicable_conditions": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "parameter_ranges": {"type": "object"},
                    "maintenance_cost_note": {"type": "string", "minLength": 1},
                    "negative_case_evidence": {"type": "object"},
                    "second_topology_evidence": {"type": "object"},
                    "legacy_regression_verified": {"type": "boolean"},
                    "synthetic_examples": {"type": "array", "items": {"type": "object"}},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_distill_strategy,
    )
