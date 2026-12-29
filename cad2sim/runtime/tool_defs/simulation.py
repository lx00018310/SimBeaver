"""Tool definitions and handlers for the `simulation` domain."""

from __future__ import annotations

from typing import Any

from cad2sim.core import model
from cad2sim.runtime.tool_defs._common import (
    error_response,
    ok_response,
)

class SimulationHandlersMixin:
    def _handle_engine_capabilities(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        eid = args.get("engine_id")
        engines = []
        for pid, cls in self.registry._plugins.items():
            if cls.manifest.kind != "engine":
                continue
            if eid and pid != eid:
                continue
            if self.registry.plugin_status(pid)["status"] != "ready":
                continue
            engines.append(self.registry.safe_call(pid, "capabilities"))
        if eid and not engines:
            return error_response("unsupported", f"未知仿真引擎：{eid}", "unknown_engine", target=eid)
        return ok_response(f"共 {len(engines)} 个仿真引擎", {"engines": engines})

    def _compile_checked(self, hub, eid, bundle):
        eng = self.registry.get(eid)
        from cad2sim.quality.geometry import check_openflow

        binding = hub.geometry_check(bundle["layout"])
        compiled = eng.compile_scenario(bundle)
        geometry = dict(binding)
        if eid == "engine-openflow3d":
            geometry.update(check_openflow(bundle["layout"], compiled["scenario"], bundle["process"]))
        return compiled, geometry

    def _handle_compile_scenario(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        if not hub.current():
            return error_response("needs_input", "请先确认当前版本再编译仿真场景", "unconfirmed_model")
        eid = args.get("engine_id", "engine-native")
        prof = args.get("profile") or hub.ws.load_manifest().get("active_profile", "baseline")
        checked = hub.verify(prof)
        if not checked["ok"]:
            return error_response("needs_input", checked["error"], "model_not_verified", data=checked)
        bundle = {
            "project": {"id": hub.ws.root.name, "name": hub.ws.load_manifest().get("name", hub.ws.root.name)},
            "layout": hub.ws.read_ir("layout"),
            "process": hub.ws.read_ir("process"),
            "params": hub.ws.resolve_params(prof),
        }
        compiled, geometry = self._compile_checked(hub, eid, bundle)
        return ok_response(f"已使用 {eid} 编译场景", {"compiled": compiled, "geometry_check": geometry})

    def _handle_run_simulation(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from datetime import datetime, timezone

        from cad2sim.core.workspace import deep_merge
        from cad2sim.quality.events import extract_events_from_native_trace, extract_events_from_openflow3d

        hub = self._resolve_hub(args, ctx)
        if not hub.current():
            return error_response("needs_input", "模型尚未确认，请先 confirm 再运行仿真", "unconfirmed_model")
        eid = args.get("engine_id", "engine-native")
        prof = args.get("profile") or hub.ws.load_manifest().get("active_profile", "baseline")
        strat = args.get("strategy") or hub.ws.load_manifest().get("strategy", "fifo-default")
        overrides = args.get("overrides") or {}
        trial = bool(args.get("trial", False))

        if eid == "engine-native" and args.get("duration_s") is not None:
            return error_response("unsupported", "原生引擎请通过 shift_hours 指定时长", "unsupported_duration")
        if args.get("seed") is not None:
            overrides = dict(overrides, seed=int(args["seed"]))
        for plugin in ("physics-validator", "conservation-guard", "verification-gate"):
            if self.registry.plugin_status(plugin)["status"] != "ready":
                return error_response("unsupported", "必要审查不可用 " + plugin, "plugin_unavailable", target=plugin)
        if self.registry.plugin_status(eid)["status"] != "ready":
            return error_response("unsupported", "引擎不可用", "plugin_unavailable", target=eid)
        if eid == "engine-native" and not trial:
            trace = hub.simulate(prof, strat, overrides=overrides)
            ev_bundle = extract_events_from_native_trace(trace)
            return ok_response(
                f"原生引擎仿真完成（run_id={trace['run_id']}）",
                {"run_id": trace["run_id"], "engine_id": eid, "geometry_check": trace["geometry_check"], "kpis": trace["kpis"], "duration_s": trace["duration_s"], "event_count": ev_bundle["event_count"]},
                effective_revision=trace.get("model_revision"),
                run_id=trace["run_id"],
            )

        verified = hub.verify(prof, overrides)
        if not verified["ok"]:
            return error_response("needs_input", verified["error"], "model_not_verified")
        signature = hub.signature()
        ledger = hub.ledger()
        params = deep_merge(hub.ws.resolve_params(prof), overrides)
        bundle = {
            "project": {"id": hub.ws.root.name, "name": hub.ws.load_manifest().get("name", hub.ws.root.name)},
            "layout": hub.ws.read_ir("layout"),
            "process": hub.ws.read_ir("process"),
            "params": params,
        }
        from cad2sim.quality.geometry import check_openflow

        eng = self.registry.get(eid)
        compiled, geometry = self._compile_checked(hub, eid, bundle)
        if eid == "engine-native":
            trace, _ = hub.evaluate_bundle(
                layout=bundle["layout"], process=bundle["process"], params=params,
                geometry_check=geometry, ledger=ledger, strategy_id=strat, profile_name=prof,
                overrides=overrides, build_key=signature)
            if hub.signature() != signature or hub.ledger() != ledger:
                return error_response("conflict", "试算期间工程已变化", "stale_model")
            ev_bundle = extract_events_from_native_trace(trace)
            model_rev = model.saved_design(hub.ws).get("revision") or "reviewed"
            run_id = "trial-" + model.digest([model_rev, params, strat, prof])[:10]
            return ok_response(
                f"单次试算完成（不污染当前确认版，run_id={run_id}）",
                {"run_id": run_id, "trial": True, "engine_id": eid, "geometry_check": trace["geometry_check"], "kpis": trace["kpis"], "duration_s": trace["duration_s"], "event_count": ev_bundle["event_count"]},
                effective_revision=model_rev,
                run_id=run_id,
            )

        # OpenFlow3D run
        seed = int(args.get("seed", params.get("seed", 1)))
        if compiled.get("compile_losses"):
            return error_response("unsupported", "、".join(compiled["compile_losses"]), "compile_loss")
        if args.get("duration_s") is not None:
            compiled["scenario"]["duration"] = args["duration_s"]
        res = eng.simulate(compiled, {"seed": seed, "duration_s": compiled["scenario"]["duration"]})
        if res.get("status") != "ok" or res.get("openflow_check", {}).get("status") == "fail":
            return error_response("failed", str(res.get("error") or res.get("stderr") or res.get("openflow_check")
                                                or res.get("status")), "openflow_run_failed")
        if hub.signature() != signature or ledger != hub.ledger():
            return error_response("conflict", "计算中资料已变化", "stale_model")
        model_rev = model.saved_design(hub.ws).get("revision") or "reviewed"
        geometry.update(check_openflow(bundle["layout"], compiled["scenario"], bundle["process"]))
        snapshot = dict(layout=bundle["layout"], process=bundle["process"], params=params, geometry_check=hub.geometry_check(bundle["layout"]))
        prefix = "trial-of3d-" if trial else "run-of3d-"
        run_id = prefix + model.digest([model_rev, compiled["scenario"], seed, ledger, prof, strat, overrides])[:10]
        ev_bundle = extract_events_from_openflow3d(res, id_map=compiled.get("id_map"), run_id=run_id)
        if not ev_bundle["events"]:
            return error_response("failed", "运行没有返回可核查事件", "missing_history")
        target = compiled["scenario"]["nodes"][0]["limit"]
        delivered = sum(e["action"] == "handover" for e in ev_bundle["events"])
        duration = res["duration_s"]
        kpis = dict(res.get("kpis", {}), target_boxes=target, delivered_boxes=delivered,
                    total_orders=1, completed_orders=int(delivered == target),
                    throughput_bph=round(3600 * delivered / duration, 2) if duration else 0,
                    agv_utilization=0, palletizer_utilization=0, depalletizer_utilization=0)
        if not trial:
            from cad2sim.quality.checks import audit_requirements
            checks = audit_requirements(ledger["requirements"], ev_bundle["events"])
            hub.ws.record_run(
                {
                    "run_id": run_id,
                    "project_id": hub.ws.root.name,
                    "model_revision": model_rev,
                    "engine": eid,
                    "engine_version": res.get("engine_version", "1.0.0"),
                    "strategy": strat,
                    "profile": prof,
                    "overrides": overrides,
                    "seed": seed,
                    "duration_s": float(res.get("duration_s", 0.0)),
                    "input_digest": model.digest(compiled["scenario"])[:16],
                    "status": "ok",
                    "kpis": kpis,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                trace={
                    "version": "2.0", "profile": prof, "strategy": strat, "duration_s": duration,
                    "model_revision": model_rev, "build_key": signature, "ledger_key": model.digest(ledger),
                    "conveyor_capacities": {}, "frames": [], "seed": seed,
                    "run_id": run_id,
                    "engine": eid,
                    "scenario": compiled["scenario"],
                    "snapshot": snapshot,
                    "snapshot_key": model.digest(snapshot),
                    "geometry_check": geometry,
                    "requirements": ledger["requirements"], "business_checks": checks,
                    "id_map": compiled["id_map"],
                    "openflow3d_result": res,
                    "events": ev_bundle["events"],
                    "kpis": kpis,
                },
            )
        return ok_response(
            f"OpenFlow3D 运行完成（run_id={run_id}）",
            {
                "run_id": run_id,
                "trial": trial,
                "geometry_check": geometry,
                "engine_id": eid,
                "status": res.get("status"),
                "kpis": kpis,
                "conservation": res.get("conservation"),
                "openflow_check": res.get("openflow_check"),
                "event_count": ev_bundle["event_count"],
                "compile_losses": compiled.get("compile_losses", []),
                "semantic_diffs": compiled.get("semantic_diffs", []),
            },
            effective_revision=model_rev,
            run_id=run_id,
        )

def register(catalog) -> None:
    catalog.register(
        {
            "tool_id": "engine_capabilities",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询仿真引擎能力边界",
            "description_zh": "列出已注册仿真引擎的能力矩阵、单位与坐标语义、缺失依赖及未建模约束。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {"engine_id": {"type": "string", "minLength": 1}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_engine_capabilities,
    )

    catalog.register(
        {
            "tool_id": "compile_scenario",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "编译仿真引擎场景",
            "description_zh": "将已确认工程模型编译为指定引擎的场景，输出双向对象映射、单位换算与语义差异。",
            "scope": "revision",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "engine_id": {"type": "string", "enum": ["engine-native", "engine-openflow3d"]},
                    "profile": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_compile_scenario,
    )

    catalog.register(
        {
            "tool_id": "run_simulation",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "执行仿真运行",
            "description_zh": "在原生引擎或 OpenFlow3D 引擎上运行已确认版本或单次试算，保留完整运行元数据与事件。",
            "scope": "revision",
            "side_effect": "simulate",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "engine_id": {"type": "string", "enum": ["engine-native", "engine-openflow3d"]},
                    "profile": {"type": "string"},
                    "strategy": {"type": "string"},
                    "overrides": {"type": "object"},
                    "seed": {"type": "integer"},
                    "duration_s": {"type": "number"},
                    "trial": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_run_simulation,
    )
