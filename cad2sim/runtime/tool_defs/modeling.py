"""Tool definitions and handlers for modeling, requirements ledger, and constrained changes."""

from __future__ import annotations

from typing import Any

from cad2sim.core import changes
from cad2sim.core.validator import load_schema
from cad2sim.runtime.tool_defs._common import error_response, ok_response, register_mcp_bridge_tools


class ModelingHandlersMixin:
    def _ledger(self, name, args, ctx):
        ws = self._resolve_hub(args, ctx).ws
        fields = {k:v for k,v in args.items() if k != "project_id"}
        if name == "add_question":
            return ok_response("已记录问题", changes.add_question(ws, **fields))
        return ok_response("已更新需求", changes.upsert_requirement(ws, fields))

    def _handle_change_propose(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        payload = dict(args)
        payload["tool_id"] = "change_propose"
        return changes.propose_change(hub, payload)

    def _handle_confirm_change(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        return changes.confirm_change_draft(hub, args["draft_id"])

    def _handle_restore_revision(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        return changes.restore_revision(hub, args["target_revision"], request_id=args.get("request_id"))

    def _handle_list_requirements(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        items = changes.list_requirements(hub.ws)
        return ok_response(f"共 {len(items)} 条需求记录", {"requirements": items})

    def _handle_resolve_question(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        rec = changes.resolve_question(
            hub.ws,
            question_id=args["question_id"],
            answer=args["answer"],
            rationale=args.get("rationale", ""),
        )
        return ok_response(f"已写回问题 {args['question_id']} 的确认答复", {"question": rec})

    def _handle_validate_rework_rule(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.kernel.operations import validate_rework_spec

        supplied = args["spec"]
        spec = dict(supplied.get("rules", {}).get("rework_spec") or supplied.get("rework_spec") or supplied)
        params = supplied.get("params", {}).get("rework", {})
        spec.setdefault("max_rework", spec.get("max_retries", params.get("max_rework_cycles")))
        if "defect_rate" in params:
            rate = params["defect_rate"]
            if type(rate) not in (int, float) or not 0 <= rate <= 1:
                raise ValueError("不良率应在 0 到 1 之间")
            spec.setdefault("fail_rule", {"defect_rate": rate})
        res = validate_rework_spec(spec)
        res["native_execution"] = False
        if not res["ready"]:
            return error_response("needs_input", res["reason"], "incomplete_rework_rule", data=res)
        return ok_response("返工规则字段齐全，原生主流程尚不执行返工", res)

    def _handle_resolve_roles(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.roles import resolve_dual_line_roles

        layout = self._resolve_layout_arg(args, ctx)
        res = resolve_dual_line_roles(
            layout,
            role_aliases=args.get("role_aliases"),
        )
        if not res["valid"]:
            return error_response("failed", "；".join(res["errors"]), "missing_required_roles", data=res)
        return ok_response("设备角色解析完成", res)

    def _handle_list_process_templates(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.process_templates import list_process_templates

        items = list_process_templates(kind=args.get("kind"), mode=args.get("mode"))
        return ok_response(f"共找到 {len(items)} 个工艺模板", {"templates": items})

    def _handle_describe_process_template(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.process_templates import load_process_template

        try:
            tpl = load_process_template(args["template_id"])
        except ValueError as exc:
            return error_response("unsupported", str(exc), "unknown_template", target=args["template_id"])
        return ok_response(f"工艺模板 {tpl['template_id']}（{tpl['title_zh']}）", {"template": tpl})

    def _handle_apply_process_template(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.process_compiler import compile_process

        hub = self._resolve_hub(args, ctx)
        compile_args = {k: v for k, v in args.items() if k != "project_id"}
        try:
            res = compile_process(hub, compile_args)
        except ValueError as exc:
            return error_response("conflict", str(exc), "template_compile_error", target=args.get("template_id", ""))
        blocking_cnt = len(res.get("blocking_questions", []))
        summary = (
            f"已挂载工艺模板 {res['template_id']}（叠加 {len(res.get('mixins', []))} 个积木），"
            f"生成 {len(res.get('unanswered_questions', []))} 条待确认台账（其中 {blocking_cnt} 条阻断项）"
        )
        return ok_response(summary, res, effective_revision=res.get("revision"))

def register(catalog) -> None:
    for name, title, required, fields in [
        ("add_question", "记录待确认问题", ["target_id", "prompt"], ["target_id", "prompt", "question_id", "consequence"]),
        ("upsert_requirement", "登记或更新业务要求", ["original_text", "status"], ["req_id", "original_text", "status", "scope", "target_field", "expected", "check_method", "reason"]),
    ]:
        catalog.register(dict(tool_id=name, provider="cad2sim.core", version="1.0.0", kind="standard",
            title_zh=title, description_zh=title + "，待确认或未支持的要求会阻止正式计算。",
            scope="project", side_effect="write_draft", output_schema={"type": "object"},
            input_schema={"type": "object", "required": required, "additionalProperties": False,
                "properties": {k: {} if k == "expected" else {"enum": list(changes.VALID_REQ_STATES)}
                               if k == "status" else {"type": "string", "minLength": int(k != "consequence")}
                               for k in ["project_id", *fields]}}),
            lambda args, ctx, name=name: catalog._ledger(name, args, ctx))
    register_mcp_bridge_tools(catalog, allowed_names={"propose_design", "confirm_design"})
    catalog.register(
        {
            "tool_id": "change_propose",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "提出受约束局部变更",
            "description_zh": "按稳定对象 ID、单位、旧值与 allowed_changes 提出局部变更草稿并预览影响。",
            "scope": "revision",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["project_id", "base_revision", "request_id", "changes"],
                "properties": {
                    "tool_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "base_revision": {"type": "string"},
                    "parent_draft_id": {"type": "string"},
                    "request_id": {"type": "string"},
                    "reason": {"type": "string"},
                    "allowed_changes": {"type": "array", "items": {"type": "string"}},
                    "changes": load_schema("change")["properties"]["changes"],
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_change_propose,
    )

    catalog.register(
        {
            "tool_id": "confirm_change",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "确认局部变更草稿",
            "description_zh": "核对父版本与资料摘要后原子确认已审核的变更草稿，生成新版本快照。",
            "scope": "revision",
            "side_effect": "confirm_revision",
            "input_schema": {
                "type": "object",
                "required": ["draft_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "draft_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_confirm_change,
    )

    catalog.register(
        {
            "tool_id": "restore_revision",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "撤回至历史版本",
            "description_zh": "从持久历史快照恢复指定确认版本，生成可追溯的新版本且保留全部历史。",
            "scope": "revision",
            "side_effect": "confirm_revision",
            "input_schema": {
                "type": "object",
                "required": ["target_revision"],
                "properties": {
                    "project_id": {"type": "string"},
                    "target_revision": {"type": "string"},
                    "request_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_restore_revision,
    )

    catalog.register(
        {
            "tool_id": "list_requirements",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询需求台账",
            "description_zh": "列出工程中所有需求项的原文、落实状态、作用范围与检查方法。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_requirements,
    )

    catalog.register(
        {
            "tool_id": "resolve_question",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "答复待确认问题",
            "description_zh": "将用户在对话或界面中确认的业务答复与理由持久化写回工程。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["question_id", "answer"],
                "properties": {
                    "project_id": {"type": "string"},
                    "question_id": {"type": "string"},
                    "answer": {},
                    "rationale": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_resolve_question,
    )

    catalog.register(
        {
            "tool_id": "validate_rework_rule",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "核验返工循环规则",
            "description_zh": "检查返工规则是否具备触发工位、回流路线、返工上限、异常出口与判定条件，缺失时进入待确认。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["spec"],
                "properties": {"project_id": {"type": "string"}, "spec": {"type": "object"}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_validate_rework_rule,
    )

    catalog.register(
        {
            "tool_id": "resolve_roles",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "解析通用设备角色映射",
            "description_zh": "将外部自定义设备名称映射为标准工艺角色与端口，检查必需支线完整性。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "layout": {"type": "object"},
                    "role_aliases": {"type": "object"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_resolve_roles,
    )

    catalog.register(
        {
            "tool_id": "list_process_templates",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "列举工艺规则模板",
            "description_zh": "列出内置脱敏基础工艺场景模板与可叠加横切规则积木，支持按 kind 或 mode 过滤。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["base", "mixin"]},
                    "mode": {"type": "string", "enum": ["conveyor", "palletizing", "dual_line", "exchange"]},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_process_templates,
    )

    catalog.register(
        {
            "tool_id": "describe_process_template",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查看工艺模板详情",
            "description_zh": "返回指定工艺模板或横切积木的完整四件套（行业默认值、必问清单、布局角色要求与默认审查绑定）。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["template_id"],
                "properties": {
                    "template_id": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_describe_process_template,
    )

    catalog.register(
        {
            "tool_id": "apply_process_template",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "挂载工艺模板并编译草案",
            "description_zh": "按 1 个基础模板 + N 个横切积木 + 结构化 clauses_patch 编译工艺草案，自动写入未答必问需求台账并输出布局缺项诊断。",
            "scope": "project",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["template_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "template_id": {"type": "string", "minLength": 1},
                    "mixins": {"type": "array", "items": {"type": "string"}},
                    "clauses_patch": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["target_path", "value"],
                            "properties": {
                                "target_path": {"type": "string"},
                                "value": {},
                                "unit": {"type": "string"},
                                "source_quote": {"type": "string"},
                                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                            },
                            "additionalProperties": False,
                        },
                    },
                    "question_answers": {"type": "object"},
                    "text": {"type": "string"},
                    "bindings": {"type": "array"},
                    "decisions": {"type": "object"},
                    "base_revision": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_apply_process_template,
    )
