"""Tool definitions and handlers for workspace discovery, lifecycle, and source ingestion."""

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


from cad2sim.runtime.tool_defs._common import error_response, ok_response, probe_environment, register_mcp_bridge_tools


class ProjectHandlersMixin:
    def _resolve_hub(self, args: dict[str, Any], ctx: dict[str, Any]):
        if ctx.get("hub") is not None:
            return ctx["hub"]
        pm = ctx.get("pm")
        pid = args.get("project_id") or ctx.get("project_id")
        if pm is not None and pid:
            return pm.get_hub(pid)
        raise ValueError("缺少有效工程上下文，请先新建或指定 project_id")

    def _handle_list_projects(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        pm = ctx.get("pm")
        if pm is None:
            hub = ctx.get("hub")
            if hub is not None:
                m = hub.ws.load_manifest()
                return ok_response("单工程模式", {"projects": [{"id": hub.ws.root.name, "name": m.get("name", hub.ws.root.name)}]})
            return ok_response("当前工作区为空", {"projects": []})
        items = pm.list_projects()
        return ok_response(f"共 {len(items)} 个工程", {"projects": items})

    def _handle_create_project(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        pm = ctx.get("pm")
        if pm is None:
            return error_response("unsupported", "当前处于单工程隔离模式，禁止新建其他工程", "single_project_mode")
        proj = pm.create_project(
            args["name"],
            project_id=args.get("project_id"),
            preset=args.get("preset", ""),
        )
        return ok_response(f"已创建空白工程 {proj['id']}", {"project": proj})

    def _handle_get_context(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        ws = hub.ws
        m = ws.load_manifest()
        conf = model.saved_design(ws)
        rev = conf.get("revision")
        runs = ws.list_runs()
        draft = ws.read_ir("draft") or {}
        if draft and draft.get("source") != model.source_key(ws):
            draft = {}
        return ok_response(
            f"工程 {ws.root.name} 上下文",
            {
                "project_id": ws.root.name,
                "name": m.get("name", ws.root.name),
                "sources": m.get("sources", []),
                "confirmed_revision": rev,
                "design_draft": dict(revision=draft["revision"], ready=draft["ready"],
                                     questions=draft["questions"] + draft["ai_questions"],
                                     intent=draft["design"].get("intent", [])) if draft else None,
                "change_drafts": changes.pending_drafts(ws),
                "revisions": ws.list_revisions(),
                "requirements": changes.list_requirements(ws),
                "open_questions": changes.list_questions(ws, only_open=True),
                "exchange_runs": sorted(p.name.removesuffix(".exchange.json")
                                        for p in ws.runs_dir.glob("exchange-*.exchange.json")),
                "runs_count": len(runs),
                "latest_run": runs[-1] if runs else None,
            },
            effective_revision=rev,
            run_id=runs[-1]["run_id"] if runs else None,
        )

    def _handle_list_runs(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        runs = hub.ws.list_runs()
        return ok_response(f"共 {len(runs)} 条运行记录", {"runs": runs})

    def _handle_read_document(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        import json
        from pathlib import Path

        raw_path = Path(args["path"])
        role = None
        if ctx.get("hub") or ctx.get("pm"):
            ws = self._resolve_hub(args, ctx).ws
            raw_path = (ws.root / raw_path).resolve()
            entry = next((e for e in ws.load_manifest()["sources"]
                          if raw_path == (ws.root / e["path"]).resolve()), None)
            if not raw_path.is_relative_to(ws.sources_dir) or not entry:
                raise ValueError("只能读取当前项目已登记的资料")
            role = entry.get("role")
        if not raw_path.exists():
            return error_response("failed", f"文件不存在：{raw_path}", "file_not_found", target=str(raw_path))
        suf = raw_path.suffix.lower()
        if suf == ".pptx":
            out = self.registry.safe_call("doc-pptx", "ingest", raw_path)
            doc = out.get("document", out)
            return ok_response(f"已解析 PPTX（{doc['slide_count']} 页）", doc)
        if suf in {".md", ".txt"}:
            text = raw_path.read_text(encoding="utf-8", errors="replace")
            return ok_response(f"已读取文本文档 {raw_path.name}", {"source": raw_path.name, "format": suf.lstrip("."), "text": text, "lines": len(text.splitlines())})
        if suf == ".json":
            data = json.loads(raw_path.read_text(encoding="utf-8"))
            return ok_response(f"已读取 JSON 文档 {raw_path.name}", {"source": raw_path.name, "format": "json", "content": data})
        if suf in {".xlsx", ".xls"}:
            out = self.registry.safe_call("doc-excel", "ingest", raw_path, {"role": role})
            return ok_response(f"已解析表格 {raw_path.name}", out)
        return error_response("unsupported", f"不支持的文档格式：{suf}", "unsupported_format", target=str(raw_path))

    def _import_source(self, args, ctx):
        import base64
        from cad2sim.core.project_manager import ProjectManager
        hub = self._resolve_hub(args, ctx)
        pm = ctx.get("pm") or ProjectManager(hub.ws.root.parent)
        content = base64.b64decode(args["content_b64"], validate=True)
        return ok_response("资料已导入", pm.upload_source(hub.ws.root.name, args["filename"], content, role=args.get("role","primary")))

def register(catalog) -> None:
    catalog.register(dict(tool_id="import_source", provider="cad2sim.core", version="1.0.0", kind="standard",
        title_zh="上传项目资料", description_zh="上传文件并保存来源版本，非订单 Excel 可显式指定 role=reference。",
        scope="project", side_effect="write_draft", output_schema={"type": "object"},
        input_schema={"type": "object", "required": ["filename", "content_b64"],
            "additionalProperties": False, "properties": {
                "role": {"enum": ["primary", "reference"]},
                **{k: {"type": "string"} for k in ("project_id", "filename", "content_b64")}}}),
        catalog._import_source)
    catalog.register(
        {
            "tool_id": "find_tools",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "检索可用工具",
            "description_zh": "按中文关键词、类型或作用域搜索已注册工具及可用状态。",
            "aliases": ["search_tools"],
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {"type": "string"},
                    "scope": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        lambda args, ctx: ok_response(
            f"找到 {len(items := catalog.find_tools(args.get('query', ''), kind=args.get('kind'), scope=args.get('scope')))} 个工具",
            {"tools": items},
        ),
    )

    catalog.register(
        {
            "tool_id": "describe_tool",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查看工具契约",
            "description_zh": "返回指定工具的输入输出 Schema、副作用、别名与依赖状态。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["tool_id"],
                "properties": {"tool_id": {"type": "string"}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        lambda args, ctx: (
            ok_response(f"工具 {args['tool_id']} 契约", {"tool": d})
            if (d := catalog.describe_tool(args["tool_id"]))
            else error_response("unsupported", f"未找到工具：{args['tool_id']}", "unknown_tool", target=args["tool_id"])
        ),
    )

    catalog.register(
        {
            "tool_id": "list_plugins",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "列举已安装插件",
            "description_zh": "列出所有内建及外部插件清单、启用状态、依赖检查结果与提供能力。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_schema": {"type": "object"},
        },
        lambda args, ctx: ok_response(
            f"共 {len(ms := catalog.registry.list_manifests())} 个插件",
            {"plugins": ms},
        ),
    )

    catalog.register(
        {
            "tool_id": "check_environment",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "诊断运行环境",
            "description_zh": "检查 Python、Node.js、DWG 解码器与 OpenFlow3D 依赖就绪情况。",
            "aliases": ["doctor"],
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_schema": {"type": "object"},
        },
        lambda args, ctx: ok_response("环境诊断完成", {"environment": probe_environment()}),
    )

    catalog.register(
        {
            "tool_id": "list_projects",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "列出工作区工程",
            "description_zh": "返回当前工作区根目录下的所有工程列表，空目录返回空数组。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_projects,
    )

    catalog.register(
        {
            "tool_id": "create_project",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "新建空白工程",
            "description_zh": "在当前工作区创建一个空白工程，不预装默认产线或演示数据。",
            "scope": "workspace",
            "side_effect": "write_draft",
            "input_schema": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "project_id": {"type": "string"},
                    "preset": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_create_project,
    )

    catalog.register(
        {
            "tool_id": "get_context",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "读取工程上下文",
            "description_zh": "汇总当前工程的资料清单、确认版本、待答问题、需求台账与最近有效运行。",
            "aliases": ["open_project"],
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_get_context,
    )

    catalog.register(
        {
            "tool_id": "list_runs",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询历史运行记录",
            "description_zh": "按时间列出工程已保存的仿真运行编号、对应版本、引擎与核心指标。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_runs,
    )

    catalog.register(
        {
            "tool_id": "read_document",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "读取业务资料文档",
            "description_zh": "读取 PPTX、MD、TXT、JSON 或 XLSX 资料，提取正文、表格与页码，并对图片型参数生成待核问题。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["path"],
                "properties": {
                    "project_id": {"type": "string"},
                    "path": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_read_document,
    )
    register_mcp_bridge_tools(catalog)
