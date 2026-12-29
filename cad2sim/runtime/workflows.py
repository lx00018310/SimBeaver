"""Project tools available through the same CLI, HTTP and MCP catalog."""


def register_workflows(catalog):
    from cad2sim.quality.audit import audit_trace
    from cad2sim.runtime.tools import ok_response

    def register(
        name,
        title,
        description,
        properties,
        required,
        handler,
        *,
        effect="read_only",
        kind="standard",
        scope="project",
    ):
        schema = {
            "type": "object",
            "required": required,
            "additionalProperties": False,
            "properties": dict(project_id={"type": "string"}, **properties),
        }
        catalog.register(
            {
                "tool_id": name,
                "provider": "cad2sim.core",
                "version": "1.0.0",
                "kind": kind,
                "title_zh": title,
                "description_zh": description,
                "scope": scope,
                "side_effect": effect,
                "input_schema": schema,
                "output_schema": {"type": "object"},
            },
            lambda args, ctx: handler(
                catalog._resolve_hub(args, ctx), {k: v for k, v in args.items() if k != "project_id"}
            ),
        )

    string = {"type": "string", "minLength": 1}

    def audit(hub, args):
        trace = hub.ws.load_run_trace(args["run_id"])
        if trace is None:
            raise ValueError("未找到该工程的运行")
        if trace.get("engine") == "engine-openflow3d":
            from cad2sim.runtime.tools import error_response
            return error_response("unsupported", "此审查需要原生封存模型，3D 轨迹请使用 run_checks 指定规则", "unsupported_engine")
        report = audit_trace(trace)
        return ok_response(
            "运行独立审查 " + report["summary"]["overall_status"],
            report,
            run_id=trace["run_id"],
            effective_revision=trace.get("model_revision"),
        )

    register(
        "audit_run",
        "复核运行快照",
        "从历史模型独立核对数量、逐箱路径、加工时序、并行能力与全部回放帧。",
        {"run_id": string},
        ["run_id"],
        audit,
        scope="run",
        kind="check",
    )

    from cad2sim.recipes import project

    project.tools(catalog, register)

    route_inputs = {
        "decisions": {"type": "object", "additionalProperties": {"enum": ["join", "separate"]}},
        "independent_lines": {"type": "boolean"},
        "bindings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["skus"],
                "anyOf": [{"required": ["route_id"]}, {"required": ["via"]}],
                "properties": {
                    "route_id": string,
                    "via": {"type": "array", "items": string, "minItems": 1, "uniqueItems": True},
                    "skus": {"type": "array", "items": string, "uniqueItems": True},
                },
            },
        },
    }

    def routes(hub, args):
        from cad2sim.core.network import plan_routes

        result = plan_routes(hub, args)
        return ok_response("路径已生成" if result["ready"] else "路径需核图", result)

    register(
        "plan_routes",
        "构建物流输送拓扑",
        "按图纸中心线识别分合流、断口与环路，显式确认交点并绑定 SKU 后返回可提交路径。",
        route_inputs,
        [],
        routes,
    )

    def compile_intent(hub, args):
        from cad2sim.core.process_compiler import compile_process

        result = compile_process(hub, args)
        return ok_response("工艺草稿待确认" if result["ready"] else "工艺需补充", result)

    from cad2sim.kernel.operations import Operation

    answer = {
        "type": "object",
        "additionalProperties": False,
        "oneOf": [{"required": [k]} for k in ("operation", "equivalent", "exclude_reason")],
        "properties": {
            "operation": Operation.model_json_schema(),
            "equivalent": string,
            "exclude_reason": string,
        },
    }
    register(
        "compile_process",
        "编译输送需求",
        "按条款编译中文需求，resolutions 以待解原文为键补充工序、等价条款或排除理由。只生成草稿，需另行确认。",
        dict(
            route_inputs,
            text={"type": "string", "maxLength": 16000},
            base_revision=string,
            resolutions={"type": "object", "additionalProperties": answer},
        ),
        [],
        compile_intent,
        effect="write_draft",
    )

    from cad2sim.core import model
    from cad2sim.core.validator import load_schema

    def labels(hub, args):
        draft = hub.ws.read_ir("draft") or {}
        cad = model.inspection_cad(hub.ws)
        if not cad.get("unit_mm") or (
            draft.get("source") != model.source_key(hub.ws) and not hub.current()
        ):
            raise ValueError("请解析当前图纸并确认单位")

        def compact(s):
            return "".join(s.split()).casefold()

        terms = [compact(term) for term in args["terms"]]
        if not all(terms):
            raise ValueError("查询词不能为空")
        matches = []
        for entity in cad["entities"]:
            if not entity.get("points"):
                continue
            anchor = entity.get("insert") or entity["points"][0]
            entries = [(n["text"], n.get("point", anchor)) for n in entity.get("nested_texts", [])]
            nested = {text for text, _ in entries}
            entries.extend((t, anchor) for t in [entity.get("text", ""), *entity.get("attributes", [])] if t not in nested)
            for text, point in entries:
                if any(term in compact(text) for term in terms):
                    matches.append(dict(id=entity["id"], layer=entity["layer"], label=text, anchor_mm=point))
        return ok_response(
            "文字锚点只供核图，不能直接用作停靠坐标", {"drawing": cad["sha256"], "matches": matches}
        )

    register(
        "locate_labels",
        "定位图纸标注",
        "按关键词跨行匹配文字，返回图元 ID、文字和毫米锚点供人工核图。",
        {"terms": {"type": "array", "minItems": 1, "items": string}},
        ["terms"],
        labels,
    )

    def study(hub, args):
        result = hub.exchange_study(args["scenario"])
        return ok_response("单车换盘离线测算已审查，按托统计", result, run_id=result["run_id"])

    register(
        "simulate_exchange",
        "单车多线换盘与充电仿真",
        "按双工位交替生产模拟单车取满、送满、取空、补空、返回五段作业。四次移载、可打断浅充，时钟按秒，电量按百分数。",
        {"scenario": load_schema("exchange")},
        ["scenario"],
        study,
        effect="simulate",
    )

    def export_exchange(hub, args):
        result = hub.export_exchange(
            args["run_id"],
            args["layout"],
            conflict_policy=args.get("conflict_policy", "reject"),
        )
        check = result["geometry_check"]
        mode = "CAD 2.5D" if check["elevation_groups"] else "CAD 俯视核图（缺少标高）"
        return ok_response(f"{mode}，推算路段 {check['estimated_segments']} 条", result, run_id=args["run_id"],
                           artifacts=[{"kind": "exchange", "path": result["path"]}])

    register(
        "export_exchange",
        "导出可重算的换盘回放",
        "按 CAD 原尺寸和位置导出单文件 HTML 到工程根目录。绑定图纸指纹、毫米节点和双向路段，校验原图线段覆盖。home 等待、dock 充电、drop 放满、empty 取空，slots 绑定双工位。elevations 按原图 ID 和来源生成 2.5D，缺少标高时仅供俯视核图。",
        {
            "run_id": string,
            "layout": load_schema("exchange_map"),
            "conflict_policy": {"type": "string", "enum": ["reject", "overwrite", "backup_and_replace"]},
        },
        ["run_id", "layout"],
        export_exchange,
        effect="export",
    )

    def review(hub, args):
        result = hub.review_exchange(args["run_id"], args.get("details", False))
        return ok_response("已核查换盘任务、时间与电量收支", result, run_id=args["run_id"])

    register(
        "audit_exchange",
        "复核换盘仿真",
        "按工程运行编号读取换盘快照，复核电量、工位、时长和任务数量。details=true 返回逐段轨迹。",
        {"run_id": string, "details": {"type": "boolean"}},
        ["run_id"],
        review,
        scope="run",
        kind="check",
    )
