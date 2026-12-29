"""Unified Tool Catalog: discovery, description, validation, and invocation for MCP and CLI."""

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


@dataclass
class ToolEntry:
    descriptor: dict[str, Any]
    handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    aliases: list[str] = field(default_factory=list)


def ok_response(
    summary: str,
    data: dict[str, Any],
    *,
    issues: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    effective_revision: str | None = None,
    run_id: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "status": "ok",
        "summary": summary,
        "data": data,
        "issues": issues or [],
        "artifacts": artifacts or [],
        "effective_revision": effective_revision,
        "run_id": run_id,
        "request_id": request_id,
    }


def error_response(
    status: str,
    summary: str,
    code: str,
    *,
    target: str = "",
    data: dict[str, Any] | None = None,
    effective_revision: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "summary": summary,
        "data": data or {},
        "issues": [{"code": code, "severity": "error", "message": summary, "target": target}],
        "artifacts": [],
        "effective_revision": effective_revision,
        "run_id": None,
        "request_id": request_id,
    }


def probe_environment() -> dict[str, Any]:
    """Check Python, Node.js, OpenFlow3D, and DWG decoder availability without modifying state."""
    from cad2sim.plugins.engines.openflow3d import read_openflow3d_package_info

    node_path = shutil.which("node")
    node_ver = None
    if node_path:
        try:
            proc = subprocess.run([node_path, "--version"], capture_output=True, text=True, timeout=5)
            if proc.returncode == 0:
                node_ver = proc.stdout.strip()
        except Exception:
            node_ver = None

    repo_root = Path(__file__).resolve().parents[2]
    of3d_info = read_openflow3d_package_info()
    dwg_pkg = repo_root / "node_modules" / "@mlightcad" / "libredwg-web" / "package.json"

    missing_capabilities: list[dict[str, str]] = []
    if not node_ver:
        missing_capabilities.append(
            {
                "capability": "DWG 解析与 OpenFlow3D 仿真",
                "missing": "node (Node.js >= 20.16)",
                "remediation": "请安装 Node.js >= 20.16 并将其加入 PATH",
            }
        )
    if not of3d_info["installed"]:
        missing_capabilities.append(
            {
                "capability": "OpenFlow3D 1.0.0 引擎与离线 3D HTML",
                "missing": "openflow3d@1.0.0",
                "remediation": "请在仓库根目录执行 npm install 以安装锁定版本的 openflow3d@1.0.0",
            }
        )
    if not dwg_pkg.is_file():
        missing_capabilities.append(
            {
                "capability": "DWG 二进制图纸解析",
                "missing": "@mlightcad/libredwg-web",
                "remediation": "请在仓库根目录执行 npm install 以安装 DWG 解码器",
            }
        )

    return {
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "os": platform.platform(),
        "api_version": CAD2SIM_API_VERSION,
        "node_available": bool(node_ver),
        "node_version": node_ver,
        "node_path": node_path,
        "dwg_decoder_installed": dwg_pkg.is_file(),
        "openflow3d_installed": of3d_info["installed"],
        "openflow3d_version": of3d_info["version"],
        "openflow3d_license": of3d_info["license"],
        "missing_capabilities": missing_capabilities,
    }


LEGACY_TOOL_ZH_METADATA: dict[str, dict[str, Any]] = {
    "compare_profiles": {
        "title_zh": "多工况 KPI 对比",
        "description_zh": "对比已确认工程中所有工况方案的核心 KPI（完成箱数、小时产能、完成率与利用率）。",
        "aliases": ["工况对比", "多工况"],
    },
    "confirm_design": {
        "title_zh": "确认当前设计草稿",
        "description_zh": "在用户明确核对草稿版本后，确认指定 revision 的设计草稿并生成正式模型版本。",
        "aliases": ["确认设计", "确认草稿"],
    },
    "diff_cad": {
        "title_zh": "对比两版已登记 CAD 图纸",
        "description_zh": "按清单路径对比工程中两版已登记 CAD 图纸的布局与输送段容量差异。",
        "aliases": ["图纸对比", "CAD对比"],
    },
    "export_project": {
        "title_zh": "导出当前有效运行交付物",
        "description_zh": "为当前有效运行导出单文件全结果离线 HTML（推荐 html-bundle）或 2.5D 结构化回放数据。",
        "aliases": ["导出工程", "导出HTML"],
    },
    "inspect_entities": {
        "title_zh": "分页查看图纸图元坐标",
        "description_zh": "按图层或图块分页查看已解析图纸的原始图元及毫米坐标，用于核对映射与方向。",
        "aliases": ["查看图元", "图元坐标"],
    },
    "parse_sources": {
        "title_zh": "解析项目源资料生成草稿",
        "description_zh": "读取已登记图纸、图层/块统计、工艺说明与当前假设，生成可审阅的设计草稿（不自动确认）。",
        "aliases": ["解析资料", "生成草稿"],
    },
    "propose_design": {
        "title_zh": "提交设计参数与映射草稿",
        "description_zh": "暂存工艺需求、CAD 映射、工艺规则与仿真参数草稿；输送工序用 rules.operations，分流用 rules.paths。",
        "aliases": ["提交设计", "设计草稿"],
    },
    "register_source": {
        "title_zh": "登记 sources 目录已有资料",
        "description_zh": "将已放入工程 sources 目录的文件登记到项目清单（仅传文件名）。",
        "aliases": ["登记资料"],
    },
    "verify_project": {
        "title_zh": "校验已确认模型与参数",
        "description_zh": "对已确认工程运行物理校验、守恒检查与可视化核验门禁，返回是否可正式仿真。",
        "aliases": ["校验工程", "模型校验"],
    },
}


TOOL_CATEGORIES: tuple[dict[str, Any], ...] = (
    {
        "id": "environment_and_discovery",
        "title_zh": "环境诊断与工具发现",
        "guidance_zh": "开始任务前先用 check_environment 确认 Python/Node/DWG/OpenFlow3D 就绪，再按需用 find_tools/describe_tool 查契约。",
        "tools": (
            "check_environment",
            "find_tools",
            "describe_tool",
            "list_plugins",
            "engine_capabilities",
            "list_checks",
        ),
    },
    {
        "id": "workspace_and_lifecycle",
        "title_zh": "工作区与工程生命周期",
        "guidance_zh": "所有工程均在仓内 workspaces/<project_id>/ 下管理；继续既有工程前先调 get_context 了解版本、待答问题与历史运行。",
        "tools": (
            "list_projects",
            "create_project",
            "project_init", "project_status", "project_commit", "project_history",
            "project_diff", "project_tag", "project_restore",
            "get_context",
            "list_runs",
        ),
    },
    {
        "id": "source_ingestion",
        "title_zh": "资料导入与文档解析",
        "guidance_zh": "优先用 import_source（传 base64 内容）或先复制文件到 sources/ 再调 register_source；需要提取 PPTX/MD/XLSX 正文时用 read_document。",
        "tools": (
            "import_source",
            "register_source",
            "parse_sources",
            "read_document",
        ),
    },
    {
        "id": "drawing_and_geometry",
        "title_zh": "图纸核图、空间测量与差异对比",
        "guidance_zh": "涉及 CAD 图纸时先用 inspect_drawing / locate_labels 核图与定位，按需用 inspect_entities / query_region / measure_geometry 查坐标和距离。",
        "tools": (
            "inspect_drawing",
            "inspect_entities",
            "locate_labels",
            "query_region",
            "measure_geometry",
            "diff_layouts",
            "diff_cad",
        ),
    },
    {
        "id": "ledger_and_rules",
        "title_zh": "业务台账、角色与规则核验",
        "guidance_zh": "用 upsert_requirement / add_question / resolve_question 持久化需求与用户答复；未解决的待答问题会阻断正式仿真。",
        "tools": (
            "upsert_requirement",
            "list_requirements",
            "add_question",
            "resolve_question",
            "resolve_roles",
            "validate_rework_rule",
        ),
    },
    {
        "id": "process_and_design",
        "title_zh": "工艺编译、路由建模与设计确认",
        "guidance_zh": "常规建模按 plan_routes → compile_process（或 propose_design）→ confirm_design 推进；compile_scenario 用于核验引擎编译映射。",
        "tools": (
            "plan_routes",
            "compile_process",
            "propose_design",
            "confirm_design",
            "compile_scenario",
        ),
    },
    {
        "id": "constrained_changes",
        "title_zh": "受约束局部修改与版本回退",
        "guidance_zh": "已确认工程的局部调参优先走 change_propose → confirm_change，避免整块覆盖；需要撤回时调 restore_revision。",
        "tools": (
            "change_propose",
            "confirm_change",
            "restore_revision",
        ),
    },
    {
        "id": "simulation_and_exchange",
        "title_zh": "仿真执行、工况对比与单车换盘",
        "guidance_zh": "箱级/输送/拆码垛仿真调 run_simulation 与 compare_profiles；托盘级单车多线换盘与充电续航研究调 simulate_exchange。",
        "tools": (
            "run_simulation",
            "compare_profiles",
            "simulate_exchange",
        ),
    },
    {
        "id": "quality_and_root_cause",
        "title_zh": "独立质量审查、事件追踪与根因分析",
        "guidance_zh": "引擎跑通不等于业务正确：必须调 run_checks / audit_run / audit_exchange 审查，排查异常时只读调用 diagnose_run / get_events / trace_load / explain_wait / inspect_issue。",
        "tools": (
            "verify_project",
            "run_checks",
            "audit_run",
            "audit_exchange",
            "diagnose_run",
            "get_events",
            "trace_load",
            "explain_wait",
            "inspect_issue",
        ),
    },
    {
        "id": "experiments_and_optimization",
        "title_zh": "冻结实验管理与多方案自动寻优",
        "guidance_zh": "冻结已确认版本创建隔离实验（create_experiment），先用 list_strategies / validate_strategy 查策略边界，在 Layer A 固定资源对比策略，获准后再用 optimize_experiment / compare_experiment 评估资源边界与多目标 Pareto 集；查看/导出（deliver_experiment / deliver_candidate）、复现（reproduce_candidate）、采纳提案（propose_adoption）与归档（archive_experiment）权限严格分离。",
        "tools": (
            "list_strategies",
            "validate_strategy",
            "create_strategy_extension",
            "create_experiment",
            "propose_candidates",
            "run_experiment",
            "optimize_experiment",
            "compare_experiment",
            "deliver_experiment",
            "deliver_candidate",
            "propose_adoption",
            "reproduce_candidate",
            "experiment_status",
            "pause_experiment",
            "resume_experiment",
            "archive_experiment",
            "distill_strategy",
        ),
    },
    {
        "id": "delivery_and_reuse",
        "title_zh": "结果交付与可复用能力/配方",
        "guidance_zh": "最终交付统一推荐工程根目录单文件全结果离线 HTML：原生仿真调 deliver_run(output_format='html-bundle')，单车换盘调 export_exchange，存量旧工程迁移调 migrate_deliverables。",
        "tools": (
            "deliver_run",
            "export_project",
            "export_exchange",
            "migrate_deliverables",
            "list_capabilities",
            "list_recipes",
            "run_recipe",
            "extract_recipe",
            "project_recipes",
            "save_recipe",
            "review_recipe",
            "disable_recipe",
        ),
    },
)


class ToolCatalog:
    """Single authoritative tool registry shared by MCP, CLI, and Recipes."""

    def __init__(self, registry: PluginRegistry | None = None) -> None:
        self.registry = registry or create_default_registry()
        self._tools: dict[str, ToolEntry] = {}
        self._alias_map: dict[str, str] = {}
        self._register_standard_tools()
        self._register_project_tools()
        from cad2sim.runtime.workflows import register_workflows
        register_workflows(self)
        self._sync_plugin_tools()

    def register(self, descriptor: dict[str, Any], handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]) -> None:
        issues = validate_document("tool", descriptor)
        if issues:
            raise ValueError(f"Invalid tool descriptor '{descriptor.get('tool_id')}': {issues[0].path} {issues[0].message}")
        tid = descriptor["tool_id"]
        if tid in self._tools:
            raise ValueError(f"Duplicate tool_id: {tid}")
        entry = ToolEntry(descriptor=descriptor, handler=handler, aliases=list(descriptor.get("aliases", [])))
        self._tools[tid] = entry
        for alias in entry.aliases:
            self._alias_map[alias] = tid

    def _register_project_tools(self):
        from cad2sim.plugins.outputs.mcp_server import MCP_TOOLS, legacy_call

        def local_git(action, args, ctx):
            pm = ctx.get("pm")
            target = None
            if action == "restore":
                if not pm or ctx.get("hub") or ctx.get("project_id"):
                    raise ValueError("恢复到新工程需工作区模式")
                target = pm._proj_dir(args["new_project_id"])
            if action == "init" and args.get("name"):
                if not pm or ctx.get("hub") or ctx.get("project_id"):
                    raise ValueError("创建新工程需工作区模式")
                args = dict(args, project_id=pm.create_project(args["name"], args.get("project_id"))["id"])
            hub = self._resolve_hub(args, ctx)
            data = hub.ws.project_git(action, args, target)
            data.setdefault("project_id", hub.ws.root.name)
            return ok_response("工程本地版本操作完成", data)

        for action, title, fields in (
            ("init", "初始化本地独立仓库，指定 name 时新建工程", ()),
            ("status", "查看工程修改、当前提交号与标签", ()),
            ("commit", "提交全部未忽略文件，base_head 取自状态，首次为空字符串", ("base_head", "message")),
            ("history", "查看最近五十次工程提交", ()),
            ("diff", "按提交号或标签对比两个版本的文件和配置", ("before", "after")),
            ("tag", "为已提交且无修改的工程打标签", ("base_head", "tag")),
            ("restore", "从提交号或标签恢复到新的同级工程，保留原工程", ("ref", "new_project_id")),
        ):
            props = {k: {"type": "string", "minLength": int(k != "base_head")} for k in ("project_id", *fields)}
            if action == "init":
                props["name"] = {"type": "string", "minLength": 1}
            if action == "tag":
                props["tag"]["pattern"] = "^[a-zA-Z0-9][a-zA-Z0-9._-]*$"
            self.register(dict(tool_id="project_" + action, provider="cad2sim.core", version="1.0.0",
                kind="standard", title_zh=title, description_zh=title, scope="project",
                side_effect="read_only" if action in ("status", "history", "diff") else "confirm_revision",
                input_schema=dict(type="object", properties=props, required=list(fields), additionalProperties=False),
                output_schema={"type": "object"}),
                lambda args, ctx, action=action: local_git(action, args, ctx))

        def bridge(name, args, ctx):
            hub = self._resolve_hub(args, ctx)
            result = legacy_call(hub, name, args)
            if name == "compare_profiles":
                return ok_response("工况对比完成", {"profiles": result})
            return ok_response(name, result)

        for entry in MCP_TOOLS:
            name = entry["name"]
            if name in self._tools:
                continue
            schema = entry["inputSchema"]
            effect = {"propose_design": "write_draft", "parse_sources": "write_draft",
                      "register_source": "write_draft", "confirm_design": "confirm_revision",
                      "compare_profiles": "simulate", "export_project": "export"}.get(name, "read_only")
            meta = LEGACY_TOOL_ZH_METADATA.get(name, {})
            descriptor = dict(
                tool_id=name,
                provider="cad2sim.core",
                version="1.0.0",
                kind="standard",
                title_zh=meta.get("title_zh", name),
                description_zh=meta.get("description_zh", entry["description"]),
                scope="project",
                side_effect=effect,
                output_schema={"type": "object"},
                input_schema=dict(schema, properties=dict(schema["properties"], project_id={"type": "string"})),
            )
            if meta.get("aliases"):
                descriptor["aliases"] = list(meta["aliases"])
            self.register(descriptor, lambda args, ctx, name=name: bridge(name, args, ctx))

        self.register(dict(tool_id="import_source", provider="cad2sim.core", version="1.0.0", kind="standard",
                           title_zh="上传项目资料", description_zh="上传文件并保存来源版本，非订单 Excel 可显式指定 role=reference。",
                           scope="project", side_effect="write_draft", output_schema={"type":"object"},
                           input_schema={"type":"object", "required":["filename","content_b64"],
                                         "additionalProperties":False, "properties":{
                                             "role":{"enum":["primary","reference"]},
                                             **{k: {"type":"string"} for k in ("project_id","filename","content_b64")}}}),
                      self._import_source)

        for name, title, required, fields in [
            ("add_question", "记录待确认问题", ["target_id", "prompt"],
             ["target_id", "prompt", "question_id", "consequence"]),
            ("upsert_requirement", "登记或更新业务要求", ["original_text", "status"],
             ["req_id", "original_text", "status", "scope", "target_field", "expected", "check_method", "reason"]),
        ]:
            self.register(dict(tool_id=name, provider="cad2sim.core", version="1.0.0", kind="standard",
                               title_zh=title, description_zh=title+"，待确认或未支持的要求会阻止正式计算。",
                               scope="project", side_effect="write_draft", output_schema={"type":"object"},
                               input_schema={"type":"object", "required":required, "additionalProperties":False,
                                             "properties":{k: {} if k=="expected" else {"type":"string","minLength":1}
                                                           for k in ["project_id", *fields]}}),
                          lambda args, ctx, name=name: self._ledger(name, args, ctx))

        strings = {"type":"array", "items":{"type":"string"}}
        self.register(dict(tool_id="inspect_drawing", provider="cad2sim.core", version="1.0.0", kind="standard",
                           title_zh="图纸核图与设备候选", description_zh="按图层、原图区域和重复次数核对块，返回编号 SVG、图元 ID 和反证。可排除例外。",
                           scope="project", side_effect="read_only", output_schema={"type":"object"},
                           input_schema={"type":"object","additionalProperties":False, "properties":{
                               "project_id":{"type":"string"}, "layers":strings, "excluded_ids":strings,
                               "repeat_count":{"type":"integer","minimum":1},
                               "bbox":{"type":"array","minItems":4,"maxItems":4,"items":{"type":"number"}}}}),
                      self._inspect_drawing)

    def _inspect_drawing(self, args, ctx):
        from cad2sim.core.spatial import inspect_drawing
        hub = self._resolve_hub(args, ctx)
        draft = hub.ws.read_ir("draft") or {}
        if not hub.current() and draft.get("source") != model.source_key(hub.ws):
            raise ValueError("请先解析当前图纸")
        result = inspect_drawing(hub.ws.read_ir("cad"), **{k:v for k,v in args.items() if k != "project_id"})
        return ok_response("候选角色待核图", result)

    def _ledger(self, name, args, ctx):
        ws = self._resolve_hub(args, ctx).ws
        fields = {k:v for k,v in args.items() if k != "project_id"}
        if name == "add_question":
            return ok_response("已记录问题", changes.add_question(ws, **fields))
        return ok_response("已更新需求", changes.upsert_requirement(ws, fields))

    def _import_source(self, args, ctx):
        import base64
        from cad2sim.core.project_manager import ProjectManager
        hub = self._resolve_hub(args, ctx)
        pm = ctx.get("pm") or ProjectManager(hub.ws.root.parent)
        content = base64.b64decode(args["content_b64"], validate=True)
        return ok_response("资料已导入", pm.upload_source(hub.ws.root.name, args["filename"], content, role=args.get("role","primary")))

    def _sync_plugin_tools(self) -> None:
        for pid, cls in self.registry._plugins.items():
            for desc in cls.get_tools():
                if desc["tool_id"] not in self._tools:
                    self.register(desc, lambda args, ctx, _pid=pid, _tid=desc["tool_id"]: self._call_plugin_tool(_pid, _tid, args, ctx))

    def _call_plugin_tool(self, plugin_id: str, tool_id: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        st = self.registry.plugin_status(plugin_id)
        if st["status"] != "ready":
            return error_response(
                "unsupported",
                f"工具 {tool_id} 依赖插件 {plugin_id}（当前状态：{st['status']}，原因：{st['reason']}）",
                "plugin_unavailable",
                target=plugin_id,
            )
        try:
            plugin = self.registry.get(plugin_id)
            return plugin.invoke_tool(tool_id, args, ctx)
        except Exception as exc:
            return error_response("failed", f"插件工具执行失败：{exc}", "plugin_tool_error", target=tool_id)

    def resolve_id(self, name: str) -> str | None:
        if name in self._tools:
            return name
        return self._alias_map.get(name)

    def _tool_availability(self, desc: dict[str, Any]) -> tuple[bool, str]:
        provider = desc.get("provider", "")
        if provider in self.registry._plugins:
            st = self.registry.plugin_status(provider)
            if st["status"] != "ready":
                return False, st["reason"] or st["status"]
        return True, ""

    def list_tools(self) -> list[dict[str, Any]]:
        out = []
        for tid in sorted(self._tools):
            desc = dict(self._tools[tid].descriptor)
            avail, reason = self._tool_availability(desc)
            desc["available"] = avail
            if reason:
                desc["unavailable_reason"] = reason
            out.append(desc)
        return out

    def find_tools(self, query: str = "", *, kind: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
        q = query.strip().lower()
        results = []
        for desc in self.list_tools():
            if kind and desc["kind"] != kind:
                continue
            if scope and desc["scope"] != scope:
                continue
            if q:
                haystack = " ".join(
                    [
                        desc["tool_id"],
                        desc["title_zh"],
                        desc["description_zh"],
                        " ".join(desc.get("aliases", [])),
                        " ".join(desc.get("applicable_when", [])),
                    ]
                ).lower()
                if not any(tok in haystack for tok in q.split()):
                    continue
            results.append(desc)
        return results

    def describe_tool(self, tool_id: str) -> dict[str, Any] | None:
        resolved = self.resolve_id(tool_id)
        if not resolved:
            return None
        desc = dict(self._tools[resolved].descriptor)
        avail, reason = self._tool_availability(desc)
        desc["available"] = avail
        if reason:
            desc["unavailable_reason"] = reason
        return desc

    def call_tool(self, tool_id: str, args: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        resolved = self.resolve_id(tool_id)
        if not resolved:
            return error_response("unsupported", f"未知工具：{tool_id}", "unknown_tool", target=tool_id)
        entry = self._tools[resolved]
        avail, reason = self._tool_availability(entry.descriptor)
        if not avail:
            return error_response("unsupported", f"工具 {resolved} 当前不可用：{reason}", "tool_unavailable", target=resolved)

        payload = dict(args or {})
        try:
            jsonschema.validate(payload, entry.descriptor["input_schema"])
        except jsonschema.ValidationError as exc:
            return error_response("failed", f"参数校验失败：{exc.message}", "invalid_args", target=resolved)

        try:
            context = ctx or {}
            if context.get("project_id") and payload.get("project_id", context["project_id"]) != context["project_id"]:
                raise ValueError("项目编号与调用上下文不一致")
            if context.get("hub") and payload.get("project_id", context["hub"].ws.root.name) != context["hub"].ws.root.name:
                raise ValueError("项目编号与当前工程不一致")
            result = entry.handler(payload, context)
            if result.get("status") == "ok":
                jsonschema.validate(result["data"], entry.descriptor["output_schema"])
            return result
        except DeliveryConflictError as exc:
            return error_response("conflict", str(exc), "delivery_conflict", target=exc.filename, data=exc.to_dict())
        except ExperimentError as exc:
            return error_response(exc.status, str(exc), exc.code, target=resolved, data=exc.data)
        except (ValueError, KeyError, OSError, PluginError, jsonschema.ValidationError) as exc:
            return error_response("failed", str(exc), "tool_error", target=resolved)

    def list_tools_grouped(self) -> dict[str, Any]:
        """Return all registered tools grouped by the 10 functional domains."""
        by_id = {d["tool_id"]: d for d in self.list_tools()}
        seen: set[str] = set()
        categories: list[dict[str, Any]] = []

        def _pack(desc: dict[str, Any]) -> dict[str, Any]:
            item = {
                "tool_id": desc["tool_id"],
                "title_zh": desc["title_zh"],
                "description_zh": desc["description_zh"],
                "kind": desc["kind"],
                "scope": desc["scope"],
                "side_effect": desc["side_effect"],
                "required": list(desc.get("input_schema", {}).get("required", [])),
                "available": desc.get("available", True),
            }
            if desc.get("unavailable_reason"):
                item["unavailable_reason"] = desc["unavailable_reason"]
            return item

        for idx, cat in enumerate(TOOL_CATEGORIES, start=1):
            items = []
            for tid in cat["tools"]:
                if tid in by_id:
                    items.append(_pack(by_id[tid]))
                    seen.add(tid)
            categories.append(
                {
                    "index": idx,
                    "id": cat["id"],
                    "title_zh": cat["title_zh"],
                    "guidance_zh": cat["guidance_zh"],
                    "count": len(items),
                    "tools": items,
                }
            )
        extras = [_pack(by_id[tid]) for tid in sorted(by_id) if tid not in seen]
        if extras:
            categories.append(
                {
                    "index": len(categories) + 1,
                    "id": "other",
                    "title_zh": "其他扩展工具",
                    "guidance_zh": "由外部插件动态注册的工具。",
                    "count": len(extras),
                    "tools": extras,
                }
            )
        return {"total": len(by_id), "categories": categories}

    def generate_tools_markdown(self) -> str:
        """Auto-generate docs/TOOLS.md directly from registered tool metadata."""
        grouped = self.list_tools_grouped()
        lines = [
            "# CAD2Sim 工具目录（由已注册元数据自动生成）",
            "",
            f"> 本文件由 `cad2sim/runtime/tools.py` 与 `scripts/gen_tools_doc.py` 自动生成（共 **{grouped['total']}** 个已注册工具，按 **{len(grouped['categories'])}** 大功能域归类），禁止手抄第二套参数定义。",
            "",
            "## 快速导航",
            "",
            "| 编号 | 功能域 | 工具数 | AI 选用指引 |",
            "|---|---|---|---|",
        ]
        for cat in grouped["categories"]:
            lines.append(
                f"| {cat['index']} | **{cat['title_zh']}** | {cat['count']} | {cat['guidance_zh']} |"
            )
        lines.append("")
        for cat in grouped["categories"]:
            lines.append(f"## {cat['index']}. {cat['title_zh']}（{cat['count']}）")
            lines.append("")
            lines.append(f"> **AI 选用指引**：{cat['guidance_zh']}")  
            lines.append("")
            lines.append("| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |")
            lines.append("|---|---|---|---|---|---|---|")
            for item in cat["tools"]:
                st = "可用" if item.get("available", True) else f"不可用({item.get('unavailable_reason', '')})"
                req = ", ".join(f"`{r}`" for r in item["required"]) if item["required"] else "—"
                lines.append(
                    f"| `{item['tool_id']}` | {item['title_zh']} | `{item['scope']}` | `{item['side_effect']}` | {req} | {st} | {item['description_zh']} |"
                )
            lines.append("")
        return "\n".join(lines)

    # --- Standard Tools Registration ---
    def _register_standard_tools(self) -> None:
        self.register(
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
                f"找到 {len(items := self.find_tools(args.get('query', ''), kind=args.get('kind'), scope=args.get('scope')))} 个工具",
                {"tools": items},
            ),
        )

        self.register(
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
                if (d := self.describe_tool(args["tool_id"]))
                else error_response("unsupported", f"未找到工具：{args['tool_id']}", "unknown_tool", target=args["tool_id"])
            ),
        )

        self.register(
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
                f"共 {len(ms := self.registry.list_manifests())} 个插件",
                {"plugins": ms},
            ),
        )

        self.register(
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

        self.register(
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
            self._handle_list_projects,
        )

        self.register(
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
            self._handle_create_project,
        )

        self.register(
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
            self._handle_get_context,
        )

        self.register(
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
                        "changes": {"type": "array", "minItems": 1},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_change_propose,
        )

        self.register(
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
            self._handle_confirm_change,
        )

        self.register(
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
            self._handle_restore_revision,
        )

        self.register(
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
            self._handle_list_requirements,
        )

        self.register(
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
            self._handle_resolve_question,
        )

        self.register(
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
            self._handle_list_runs,
        )

        self.register(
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
                    "properties": {"engine_id": {"type": "string"}},
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_engine_capabilities,
        )

        self.register(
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
            self._handle_compile_scenario,
        )

        self.register(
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
            self._handle_run_simulation,
        )

        self.register(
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
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_get_events,
        )

        self.register(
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
                "output_schema": {"type": "object"},
            },
            self._handle_trace_load,
        )

        self.register(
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
                "output_schema": {"type": "object"},
            },
            self._handle_list_checks,
        )

        self.register(
            {
                "tool_id": "run_checks",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "执行独立质量审查",
                "description_zh": "独立于引擎自报结论，按证据核查必经工序、返工上限、尾托闭合、变更范围与回放一致性。",
                "scope": "run",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string"},
                        "run_id": {"type": "string"},
                        "requirements": {"type": "object"},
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
                "output_schema": {"type": "object"},
            },
            self._handle_run_checks,
        )

        self.register(
            {
                "tool_id": "deliver_run",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "按运行编号导出交付物",
                "description_zh": "基于已存在的 run_id 导出工程根目录单文件离线 HTML（html-bundle/report-html/openflow3d-html）或内部 2.5D 结构化回放（web-25d），无结果时拒绝悄悄重算。",
                "scope": "run",
                "side_effect": "export",
                "input_schema": {
                    "type": "object",
                    "required": ["output_format"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "run_id": {"type": "string"},
                        "output_format": {
                            "type": "string",
                            "enum": ["web-25d", "html-bundle", "report-html", "openflow3d-html"],
                        },
                        "conflict_policy": {
                            "type": "string",
                            "enum": ["reject", "overwrite", "backup_and_replace"],
                        },
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_deliver_run,
        )

        self.register(
            {
                "tool_id": "migrate_deliverables",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "迁移旧工程正式 HTML 至根目录",
                "description_zh": "显式核验旧工程 .cad2sim/out/ 下的正式 HTML 与审查记录，通过后原样发布到工程根目录并核对字节摘要，不扫描或删除任意文件。",
                "scope": "project",
                "side_effect": "export",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string"},
                        "filename": {"type": "string", "minLength": 1},
                        "cleanup_legacy": {"type": "boolean"},
                        "conflict_policy": {
                            "type": "string",
                            "enum": ["reject", "overwrite", "backup_and_replace"],
                        },
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_migrate_deliverables,
        )

        self.register(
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
                    "properties": {"spec": {"type": "object"}},
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_validate_rework_rule,
        )

        self.register(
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
            self._handle_read_document,
        )

        self.register(
            {
                "tool_id": "query_region",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "查询图纸局部区域",
                "description_zh": "按边界框过滤并返回布局中的输送段、工位与路网节点，支持局部核对与反查。",
                "scope": "project",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "required": ["bbox"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                        "layout": {"type": "object"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_query_region,
        )

        self.register(
            {
                "tool_id": "measure_geometry",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "几何测量与连通分析",
                "description_zh": "测量点距、输送段长度与方向、设备候选与反证，或检测拓扑交叉、反向与孤立段。",
                "scope": "project",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "required": ["action"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "action": {"type": "string", "enum": ["distance", "conveyor", "candidates", "connections"]},
                        "p1": {"type": "array", "items": {"type": "number"}},
                        "p2": {"type": "array", "items": {"type": "number"}},
                        "conveyor_id": {"type": "string"},
                        "unit_m": {"type": "number"},
                        "layout": {"type": "object"},
                        "entities": {"type": "array"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_measure_geometry,
        )

        self.register(
            {
                "tool_id": "diff_layouts",
                "version": "1.0.0",
                "provider": "cad2sim.core",
                "kind": "standard",
                "title_zh": "对比两版图纸布局差异",
                "description_zh": "比较两版布局的输送段长度、端点偏移、等长反向、端口及阻断区变化，并标记受影响绑定。",
                "scope": "project",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "required": ["before_layout", "after_layout"],
                    "properties": {
                        "before_layout": {"type": "object"},
                        "after_layout": {"type": "object"},
                        "item_pitch_m": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_diff_layouts,
        )

        self.register(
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
                        "window_s": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_explain_wait,
        )

        self.register(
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
                        "window_s": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_inspect_issue,
        )

        self.register(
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
            self._handle_resolve_roles,
        )

        self.register(
            {
                "tool_id": "list_recipes",
                "version": "1.0.0",
                "provider": "cad2sim.recipes",
                "kind": "composite",
                "title_zh": "列出声明式组合配方",
                "description_zh": "返回已通过契约验证且不含客户数据的声明式组合工具清单。",
                "scope": "workspace",
                "side_effect": "read_only",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                "output_schema": {"type": "object"},
            },
            self._handle_list_recipes,
        )

        self.register(
            {
                "tool_id": "run_recipe",
                "version": "1.0.0",
                "provider": "cad2sim.recipes",
                "kind": "composite",
                "title_zh": "执行声明式组合配方",
                "description_zh": "按声明式步骤与参数上限调用既有工具链，失败时精确归因到子步骤与子工具。",
                "scope": "project",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "required": ["recipe_id"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "recipe_id": {"type": "string"},
                        "version": {"type": "string"},
                        "params": {"type": "object"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_run_recipe,
        )

        self.register(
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
                "output_schema": {"type": "object"},
            },
            self._handle_diagnose_run,
        )

        self.register(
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
            self._handle_list_strategies,
        )

        self.register(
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
            self._handle_validate_strategy,
        )

        self.register(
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
            self._handle_create_experiment,
        )

        self.register(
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
            self._handle_propose_candidates,
        )

        self.register(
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
            self._handle_run_experiment,
        )

        self.register(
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
            self._handle_experiment_status,
        )

        self.register(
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
            self._handle_pause_experiment,
        )

        self.register(
            {
                "tool_id": "create_strategy_extension",
                "version": "1.0.0",
                "provider": "cad2sim.plugins",
                "kind": "standard",
                "title_zh": "受控创建实验私有调度策略扩展",
                "description_zh": "基于结构化提案在工程私有实验目录创建冻结的声明式策略扩展（或经明确授权的受控沙箱校验），不修改全局默认策略。",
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
                        "execution_policy": {"type": "string", "enum": ["declarative_dsl", "approved_local_sandbox"]},
                        "approved_by_user": {"type": "boolean"},
                        "sandbox_script": {"type": "string"},
                        "sandbox_timeout_s": {"type": "number", "exclusiveMinimum": 0},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_create_strategy_extension,
        )

        self.register(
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
            self._handle_optimize_experiment,
        )

        self.register(
            {
                "tool_id": "compare_experiment",
                "version": "1.0.0",
                "provider": "cad2sim.kernel",
                "kind": "standard",
                "title_zh": "分层多目标比较与 Pareto 选集",
                "description_zh": "基于已审查候选按 A/B 层输出指标对比、非支配 Pareto 集、最快/最省资源/最低成本/最低能耗/综合推荐及排除项，缺失指标不按零值参与比较。",
                "scope": "project",
                "side_effect": "read_only",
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
            self._handle_compare_experiment,
        )

        self.register(
            {
                "tool_id": "deliver_experiment",
                "version": "1.0.0",
                "provider": "cad2sim.plugins",
                "kind": "standard",
                "title_zh": "发布实验多方案离线对比 HTML 至根目录",
                "description_zh": "核验所有嵌入轨迹与独立审查摘要后，将多方案分层对比与 2.5D 回放原子发布至工程根目录 cad2sim_compare.html（绝不覆盖主交付 cad2sim_offline.html）。",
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
            self._handle_deliver_experiment,
        )

        self.register(
            {
                "tool_id": "deliver_candidate",
                "version": "1.0.0",
                "provider": "cad2sim.plugins",
                "kind": "standard",
                "title_zh": "导出单个已验证候选 2.5D 离线 HTML 至根目录",
                "description_zh": "将指定已验证候选独立导出至工程根目录 cad2sim_<短实验ID>_<短候选ID>.html，绝不覆盖主页面且不修改确认设计。",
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
            self._handle_deliver_candidate,
        )

        self.register(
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
            self._handle_propose_adoption,
        )

        self.register(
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
            self._handle_reproduce_candidate,
        )

        self.register(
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
            self._handle_archive_experiment,
        )

        self.register(
            {
                "tool_id": "distill_strategy",
                "version": "1.0.0",
                "provider": "cad2sim.recipes",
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
            self._handle_distill_strategy,
        )

        self.register(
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
            self._handle_resume_experiment,
        )

        self.register(
            {
                "tool_id": "list_capabilities",
                "version": "1.0.0",
                "provider": "cad2sim.recipes",
                "kind": "standard",
                "title_zh": "列出已沉淀通用能力卡",
                "description_zh": "查询通用能力目录（含版本、适用范围、校验夹具）以及明确不推广的私有规则边界。",
                "scope": "workspace",
                "side_effect": "read_only",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "state": {"type": "string"},
                        "kind": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                "output_schema": {"type": "object"},
            },
            self._handle_list_capabilities,
        )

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

    def _handle_list_runs(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        runs = hub.ws.list_runs()
        return ok_response(f"共 {len(runs)} 条运行记录", {"runs": runs})

    def _handle_engine_capabilities(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        eid = args.get("engine_id")
        engines = []
        for pid, cls in self.registry._plugins.items():
            if cls.manifest.kind != "engine":
                continue
            if eid and pid != eid:
                continue
            inst = cls()
            engines.append(inst.capabilities())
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
            res = eng.simulate(compiled, {"strategy": self.registry.get(strat), "profile_name": prof})
            trace = res["trace"]
            trace["geometry_check"].update(geometry)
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
        snapshot = dict(layout=bundle["layout"], process=bundle["process"], geometry_check=hub.geometry_check(bundle["layout"]))
        prefix = "trial-of3d-" if trial else "run-of3d-"
        run_id = prefix + model.digest([model_rev, compiled["scenario"], seed, ledger, prof, strat, overrides])[:10]
        ev_bundle = extract_events_from_openflow3d(res, id_map=compiled.get("id_map"), run_id=run_id)
        if not ev_bundle["events"]:
            return error_response("failed", "运行没有返回可核查事件", "missing_history")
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
                    "kpis": res.get("kpis", {}),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                trace={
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
                    "kpis": res.get("kpis", {}),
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
                "kpis": res.get("kpis", {}),
                "conservation": res.get("conservation"),
                "openflow_check": res.get("openflow_check"),
                "event_count": ev_bundle["event_count"],
                "compile_losses": compiled.get("compile_losses", []),
                "semantic_diffs": compiled.get("semantic_diffs", []),
            },
            effective_revision=model_rev,
            run_id=run_id,
        )

    def _load_run_events(self, hub, run_id: str | None, *, exact_times=False) -> tuple[str | None, list[dict[str, Any]], dict[str, Any] | None]:
        from cad2sim.quality.events import extract_events_from_native_trace, extract_events_from_openflow3d

        trace = hub.ws.load_run_trace(run_id) if run_id else hub.last_run()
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
        from cad2sim.quality.events import get_events

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        filtered = get_events(
            events,
            object_id=args.get("object_id"),
            resource_id=args.get("resource_id"),
            order_id=args.get("order_id"),
            action=args.get("action"),
            t_min=args.get("t_min"),
            t_max=args.get("t_max"),
            limit=int(args.get("limit", 500)),
        )
        return ok_response(f"返回 {len(filtered)} 条事件", {"run_id": rid, "events": filtered}, run_id=rid)

    def _handle_trace_load(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.quality.events import trace_load

        hub = self._resolve_hub(args, ctx)
        rid, events, trace = self._load_run_events(hub, args.get("run_id"))
        if trace is None:
            return error_response("failed", "未找到可用运行轨迹，请先执行仿真或提供有效 run_id", "missing_run")
        info = trace_load(events, args["object_id"])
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
        if ctx.get("hub") is not None or args.get("project_id") or ctx.get("project_id"):
            hub = self._resolve_hub(args, ctx)
            rid, events, trace = self._load_run_events(hub, rid, exact_times=True)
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
                if "order_tail_closure" in spec:
                    from cad2sim.quality.checks import tail_evidence
                    spec["order_tail_closure"] = tail_evidence(events, spec["order_tail_closure"])
            if "replay_consistency" in spec and trace is not None:
                spec["replay_consistency"] = dict(spec["replay_consistency"], frames=trace.get("frames"))
        elif rid:
            return error_response("failed", "指定运行需要工程上下文", "missing_project")
        report = run_checks(spec)
        if trace is not None:
            from cad2sim.quality.geometry import check_run
            report["geometry_check"] = check_run(trace) if args.get("run_id") else trace["geometry_check"]
        return ok_response(
            f"独立质量审查完成（结论：{report['summary']['overall_status']}）",
            report,
            run_id=rid,
        )

    def _handle_deliver_run(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        import tempfile

        hub = self._resolve_hub(args, ctx)
        fmt = args["output_format"]
        rid = args.get("run_id")
        conflict_policy = args.get("conflict_policy", "reject")
        if fmt == "openflow3d-html":
            trace = hub.ws.load_run_trace(rid) if rid else None
            if not trace or trace.get("engine") != "engine-openflow3d":
                return error_response("failed", "导出 OpenFlow3D 离线 HTML 需要指定有效的 engine-openflow3d run_id", "missing_of3d_run")
            from cad2sim.quality.geometry import check_run
            geometry = check_run(trace)
            result = trace["openflow3d_result"]
            if (result.get("status") != "ok" or result.get("openflow_check", {}).get("status") not in ("pass", "warn")
                    or trace.get("run_id") != rid or not trace.get("events")):
                return error_response("failed", "指定运行未通过审查", "invalid_run")
            if result.get("seed") != 1:
                return error_response("unsupported", "独立页面无法指定非默认种子", "unsupported_build_seed")
            eng = self.registry.get("engine-openflow3d")
            hub.ws.ensure_dirs()
            with tempfile.TemporaryDirectory(dir=hub.ws.out_dir, prefix=".stage-of3d-") as stage_dir:
                staged_html = Path(stage_dir) / f"{trace['run_id']}_openflow3d.html"
                res = eng.build_offline_html(trace["scenario"], staged_html, title=trace["scenario"].get("name", "CAD2Sim 3D"))
                if res.get("status") != "ok":
                    return error_response("failed", f"OpenFlow3D HTML 构建失败：{res.get('stderr') or res.get('error')}", "of3d_html_failed")
                published = hub.ws.publish_html(
                    staged_html,
                    "openflow3d-html",
                    run_id=trace["run_id"],
                    model_revision=trace.get("model_revision"),
                    source_key=model.source_key(hub.ws),
                    audit_status=result["openflow_check"]["status"],
                    conflict_policy=conflict_policy,
                )
            out_path = Path(published["path"])
            data = {
                "run_id": trace["run_id"],
                "output_path": str(out_path),
                "geometry_check": geometry,
                "bytes": published["size_bytes"],
                "delivery_sha256": published["sha256"],
            }
            if "backup_path" in published:
                data["backup_path"] = published["backup_path"]
            return ok_response(
                f"已导出离线 3D HTML：{out_path.name}",
                data,
                artifacts=[{"kind": "openflow3d_html", "path": str(out_path)}],
                run_id=trace["run_id"],
            )
        result = hub.deliver(fmt, run_id=rid, allow_simulate=False, conflict_policy=conflict_policy)
        return ok_response(f"已导出 {fmt}", {"delivery": result}, run_id=rid)

    def _handle_migrate_deliverables(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        res = hub.ws.migrate_legacy_deliverable(
            filename=args.get("filename", "cad2sim_offline.html"),
            cleanup_legacy=bool(args.get("cleanup_legacy", False)),
            conflict_policy=args.get("conflict_policy", "reject"),
        )
        if not res.get("migrated") and not res.get("already_current"):
            return error_response(
                "needs_input",
                res.get("reason", "旧交付无法自动核验迁移，已保留原件"),
                "migration_unverified",
                target=res.get("filename", ""),
                data=res,
            )
        msg = (
            f"交付物 {res['filename']} 已位于工程根目录且字节一致"
            if res.get("already_current")
            else f"已将核验通过的 {res['filename']} 迁移至工程根目录"
        )
        return ok_response(msg, res, run_id=res.get("run_id"), effective_revision=res.get("model_revision"))

    def _handle_validate_rework_rule(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.kernel.operations import validate_rework_spec

        res = validate_rework_spec(args["spec"])
        if not res["ready"]:
            return error_response("needs_input", res["reason"], "incomplete_rework_rule", data=res)
        return ok_response("返工规则完整可执行", res)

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

    def _resolve_layout_arg(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        if args.get("layout") is not None:
            return args["layout"]
        hub = self._resolve_hub(args, ctx)
        return hub.ws.read_ir("layout")

    def _handle_query_region(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.spatial import query_region

        layout = self._resolve_layout_arg(args, ctx)
        res = query_region(layout, tuple(args["bbox"]))
        return ok_response("区域查询完成", res)

    def _handle_measure_geometry(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.spatial import (
            analyze_connections,
            detect_equipment_candidates,
            measure_conveyor,
            measure_distance,
        )

        action = args["action"]
        if action == "distance":
            if not args.get("p1") or not args.get("p2"):
                return error_response("failed", "distance 模式需要提供 p1 和 p2 坐标", "missing_points")
            res = measure_distance(args["p1"], args["p2"], unit_m=float(args.get("unit_m", 0.001)))
            return ok_response("几何测距完成", res)
        if action == "conveyor":
            layout = self._resolve_layout_arg(args, ctx)
            cid = args.get("conveyor_id")
            if not cid:
                return error_response("failed", "conveyor 模式需要提供 conveyor_id", "missing_conveyor_id")
            res = measure_conveyor(layout, cid)
            return ok_response(f"输送段 {cid} 测量完成", res)
        if action == "candidates":
            entities = args.get("entities") or []
            res = detect_equipment_candidates(entities)
            return ok_response("候选设备识别完成", res)
        if action == "connections":
            layout = self._resolve_layout_arg(args, ctx)
            res = analyze_connections(layout)
            return ok_response("拓扑连接分析完成", res)
        return error_response("unsupported", f"未知测量动作：{action}", "unknown_action")

    def _handle_diff_layouts(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.diff import diff_layouts

        res = diff_layouts(
            args["before_layout"],
            args["after_layout"],
            item_pitch_m=float(args.get("item_pitch_m", 0.5)),
        )
        return ok_response("图纸布局对比完成", res)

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

    def _handle_list_recipes(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import RecipeRunner

        runner = RecipeRunner(self)
        items = runner.list_recipes()
        return ok_response(f"共 {len(items)} 个已发布声明式配方", {"recipes": items})

    def _handle_run_recipe(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import RecipeRunner

        runner = RecipeRunner(self)
        params = dict(args.get("params") or {})
        if args["recipe_id"] not in runner.recipes:
            from cad2sim.recipes import project
            hub = self._resolve_hub(args, ctx)
            recipe = project.select(self, hub, args["recipe_id"], args.get("version"))
            res = project.execute(self, hub, recipe, params)
            if res["status"] != "ok":
                return error_response("failed", "项目配方执行失败", "recipe_failed", data=res)
            return ok_response("项目配方执行完成", res)
        if args.get("version") and args["version"] != runner.recipes[args["recipe_id"]]["version"]:
            raise ValueError("指定内建版本不可用")
        if args.get("project_id") and params.get("project_id", args["project_id"]) != args["project_id"]:
            raise ValueError("配方与目标工程不一致")
        if args.get("project_id") and "project_id" not in params:
            params["project_id"] = args["project_id"]
        res = runner.run(args["recipe_id"], params=params, ctx=ctx)
        if res["status"] == "unsupported":
            return error_response("unsupported", res.get("error", "配方不可用"), "recipe_unsupported", target=args["recipe_id"], data=res)
        if res["status"] == "failed":
            return error_response("failed", res.get("error") or f"配方步骤失败：{res.get('failed_step')}", "recipe_failed", target=args["recipe_id"], data=res)
        if res["status"] == "unverified":
            return error_response("needs_input", "配方缺少充分证据", "recipe_unverified", data=res)
        return ok_response(f"配方 {args['recipe_id']} 执行完成", res)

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
            persist=bool(args.get("persist", True)),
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

    def _handle_list_capabilities(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import CapabilityCatalog

        cap = CapabilityCatalog()
        items = cap.list_capabilities(state=args.get("state"), kind=args.get("kind"))
        return ok_response(
            f"共 {len(items)} 项通用能力卡",
            {
                "catalog_version": cap.catalog_version,
                "capabilities": items,
                "non_promoted_private_rules": cap.non_promoted_private_rules,
            },
        )
