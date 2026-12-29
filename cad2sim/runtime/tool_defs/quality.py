"""Tool definitions and handlers for quality audits, event traces, and root-cause analysis."""

from __future__ import annotations

from typing import Any

from cad2sim.runtime.tool_defs._common import error_response, ok_response, register_mcp_bridge_tools


class QualityHandlersMixin:
    def _load_run_events(self, hub, run_id: str | None, *, exact_times=False) -> tuple[str | None, list[dict[str, Any]], dict[str, Any] | None]:
        from cad2sim.quality.events import extract_events_from_native_trace, extract_events_from_openflow3d

        trace = hub.ws.load_run_trace(run_id) if run_id else hub.last_run()
        if not run_id:
            from cad2sim.core import model
            for record in reversed(hub.ws.list_runs()):
                if record.get("overrides"):
                    continue
                if trace and record["run_id"] == trace["run_id"]:
                    break
                if record["engine"] == "engine-openflow3d":
                    saved = hub.ws.load_run_trace(record["run_id"])
                    if saved and saved.get("build_key") == hub.signature() and saved.get("ledger_key") == model.digest(hub.ledger()):
                        trace = saved
                        break
        if trace is None:
            return run_id, [], None
        rid = trace.get("run_id") or run_id
        if trace.get("engine") == "engine-openflow3d":
            evs = trace.get("events")
            if evs is None:
                evs = extract_events_from_openflow3d(trace.get("openflow3d_result", {}), id_map=trace.get("id_map"), run_id=rid)["events"]
            return rid, evs, trace
        return rid, extract_events_from_native_trace(trace, exact_times=exact_times)["events"], trace

    def _handle_get_events(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.events import get_events_page

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        data = get_events_page(
            events,
            object_id=args.get("object_id"),
            resource_id=args.get("resource_id"),
            order_id=args.get("order_id"),
            action=args.get("action"),
            t_min=args.get("t_min"),
            t_max=args.get("t_max"),
            limit=args.get("limit", 500),
            offset=args.get("offset", 0),
        )
        data["run_id"] = rid
        return ok_response(f"返回 {len(data['events'])} 条事件", data, run_id=rid)

    def _handle_trace_load(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.events import trace_load

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        info = trace_load(events, args["object_id"])
        if not info["found"]:
            return error_response("failed", "运行中没有该物件", "unknown_object", data=info)
        return ok_response(f"物件 {args['object_id']} 共 {info['event_count']} 条事件", info, run_id=rid)

    def _handle_list_checks(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.checks import list_checks

        items = list_checks()
        return ok_response(f"共 {len(items)} 条独立质量检查规则", {"checks": items})

    def _handle_run_checks(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.checks import run_checks

        spec = dict(args)
        trace = None
        rid = args.get("run_id")
        if "events" in args and rid:
            raise ValueError("独立事件与已登记运行不能混用")
        if "events" not in args and (ctx.get("hub") is not None or args.get("project_id") or ctx.get("project_id")):
            hub = self._resolve_hub(args, ctx)
            rid, events, trace = self._load_run_events(hub, rid, exact_times=True)
            if trace and trace.get("snapshot_key") and "snapshot" not in trace:
                saved = hub.ws.load_run_trace(rid)
                if not saved or {k: v for k, v in saved.items() if k != "snapshot"} != trace:
                    raise ValueError("缓存轨迹与已登记运行不一致")
                trace = saved
            if args.get("run_id") and trace is None:
                return error_response("failed", "指定运行不存在", "missing_run")
            if trace is not None:
                # Frames and shared resources cover the whole run, even for an order-level query.
                for key in ("replay_consistency", "time_and_resource"):
                    if key in spec:
                        spec[key] = dict(spec[key], events=events)
                if args.get("order_id"):
                    events = [e for e in events if e.get("order_id") == args["order_id"]]
                spec["events"] = events
                if "order_boxes" in spec.get("order_tail_closure", {}):
                    from cad2sim.quality.checks import tail_evidence
                    expected = spec["order_tail_closure"]
                    observed = tail_evidence(events, expected)
                    spec["order_tail_closure"] = observed
                    if any(k in expected and observed[k] is not None and expected[k] != observed[k]
                           for k in ("delivered_pallets", "stranded_cases")):
                        raise ValueError("提交交接统计与运行证据不一致")
            if "replay_consistency" in spec and trace is not None:
                spec["replay_consistency"] = dict(spec["replay_consistency"], frames=trace.get("frames"),
                                                  target_boxes=trace.get("kpis", {}).get("target_boxes"))
        elif rid:
            return error_response("failed", "指定运行需要工程上下文", "missing_project")
        if "events" in args and args.get("order_id"):
            spec["events"] = [e for e in args["events"] if e.get("order_id") == args["order_id"]]
        report = run_checks(spec)
        if trace is not None:
            from cad2sim.quality.geometry import check_run
            report["geometry_check"] = check_run(trace) if args.get("run_id") else trace["geometry_check"]
            ledger = (trace.get("snapshot") or {}).get("ledger") or {}
            bindings = ledger.get("audit_bindings") or {}
            if bindings and trace.get("engine") != "engine-openflow3d":
                from cad2sim.quality.audit import audit_trace
                from cad2sim.quality.checks import summarize_checks

                audit = audit_trace(trace)
                required = set(bindings.get("required_checks", []))
                for row in audit["checks"]:
                    if row["check_id"] in required or "audit_run" in bindings.get("extra_auditors", []):
                        report["checks"].append(row)
                report["summary"] = summarize_checks(report["checks"])
                missing = sorted(required - {row["check_id"] for row in report["checks"]})
                if missing:
                    report["summary"]["blocking_failures"].extend(missing)
                    report["summary"]["overall_status"] = "fail"
                    report["missing_template_checks"] = missing
                report["audit_bindings"] = bindings
        return ok_response(
            f"独立质量审查完成（结论：{report['summary']['overall_status']}）",
            report,
            run_id=rid,
        )

    def _handle_explain_wait(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.events import explain_wait

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        res = explain_wait(
            events,
            args["target_id"],
            t_s=args.get("t_s"),
            window_s=float(args.get("window_s", 30.0)),
        )
        return ok_response("等待原因分析完成", res, run_id=rid)

    def _handle_inspect_issue(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.events import inspect_issue

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        res = inspect_issue(
            events,
            args["checks_report"],
            window_s=float(args.get("window_s", 15.0)),
        )
        return ok_response("异常上下文定位完成", res, run_id=rid)

    def _handle_diagnose_run(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.experiments import diagnose_trace

        hub = self._resolve_hub(args, ctx)
        rid = args.get("run_id")
        trace = hub.ws.load_run_trace(rid) if rid else hub.last_run()
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        if trace.get("engine") == "engine-openflow3d":
            return error_response("unsupported", "diagnose_run 当前仅支持原生离散事件运行快照", "unsupported_engine")
        if not rid and trace.get("run_id"):
            saved = hub.ws.load_run_trace(trace["run_id"])
            if saved:
                trace = saved
        diag = diagnose_trace(trace, snapshot=trace.get("snapshot"))
        return ok_response(
            f"独立诊断完成（{len(diag['findings'])} 项可证伪发现）",
            diag,
            run_id=trace.get("run_id"),
            effective_revision=trace.get("model_revision"),
        )

def register(catalog) -> None:
    register_mcp_bridge_tools(catalog, allowed_names={"verify_project"})
    catalog.register(
        {
            "tool_id": "list_checks",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "列出独立质量检查规则",
            "description_zh": "返回所有已注册的独立业务与物理质量检查规则清单。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_schema": {"type": "object", "required": ["checks"]},
        },
        catalog._handle_list_checks,
    )

    catalog.register(
        {
            "tool_id": "run_checks",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "check",
            "title_zh": "执行独立质量审查",
            "description_zh": "独立于引擎自报结论，按证据核查必经工序、返工上限、尾托闭合、变更范围与回放一致性。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "requirements": {"type": "array", "items": {"type": "object"}},
                    "events": {"type": "array", "items": {"type": "object"}},
                    "layout": {"type": "object"},
                    "spatial_clearance": {"type": "object"},
                    "topology_connectivity": {"type": "object"},
                    "required_sequence": {"type": "array", "items": {"type": "string"}},
                    "rework": {"type": "object"},
                    "time_and_resource": {"type": "object"},
                    "order_tail_closure": {"type": "object"},
                    "order_id": {"type": "string", "minLength": 1},
                    "expected_loads": {"type": "integer", "minimum": 1},
                    "change_scope": {"type": "object"},
                    "replay_consistency": {"type": "object"},
                    "capability_coverage": {"type": "object"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["checks", "summary"]},
        },
        catalog._handle_run_checks,
    )

    catalog.register(
        {
            "tool_id": "get_events",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询统一运行事件",
            "description_zh": "按运行编号、物件、资源、订单、动作与时间窗口只读查询归一化事件流。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "object_id": {"type": "string"},
                    "resource_id": {"type": "string"},
                    "order_id": {"type": "string"},
                    "action": {"type": "string"},
                    "t_min": {"type": "number"},
                    "t_max": {"type": "number"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5000},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["run_id", "events", "total_matched", "truncated", "next_offset"]},
        },
        catalog._handle_get_events,
    )

    catalog.register(
        {
            "tool_id": "trace_load",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "追踪单个箱托轨迹",
            "description_zh": "返回单个箱件或托盘的完整事件时间线、经过工位序列与箱托父子关系。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["object_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "object_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["object_id", "found", "event_count", "parents", "children"]},
        },
        catalog._handle_trace_load,
    )

    catalog.register(
        {
            "tool_id": "explain_wait",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "解释物件或资源等待原因",
            "description_zh": "基于运行事件流分析阻塞、缺料、故障、等空托或互斥段等待，严格区分事件实证与推测线索。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["target_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "target_id": {"type": "string"},
                    "t_s": {"type": "number"},
                    "window_s": {"type": "number", "minimum": 0},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["evidence_backed", "primary_cause", "nearby_events"]},
        },
        catalog._handle_explain_wait,
    )

    catalog.register(
        {
            "tool_id": "inspect_issue",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "定位运行首个异常与上下文事件",
            "description_zh": "按运行事件与检查结论定位首个异常对象、发生时刻与前后上下文事件。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["checks_report"],
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "checks_report": {"type": "object"},
                    "window_s": {"type": "number", "minimum": 0},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["has_issue", "first_issue", "check_id", "status", "reason", "first_violation", "nearby_events"]},
        },
        catalog._handle_inspect_issue,
    )

    catalog.register(
        {
            "tool_id": "diagnose_run",
            "version": "1.0.0",
            "provider": "cad2sim.quality",
            "kind": "check",
            "title_zh": "独立仿真诊断与瓶颈证据分析",
            "description_zh": "只读重算指定 run_id 的事件、运输链、装车线占线与实际作业、并行等待并集、产能必要下限与可证伪假设，不触发新运行。",
            "scope": "run",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["findings"]},
        },
        catalog._handle_diagnose_run,
    )
