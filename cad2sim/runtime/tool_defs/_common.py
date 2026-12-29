"""Shared response helpers, environment probe, and category metadata for ToolCatalog."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


from cad2sim.runtime.contracts import CAD2SIM_API_VERSION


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

    repo_root = Path(__file__).resolve().parents[3]
    of3d_info = read_openflow3d_package_info()
    dwg_pkg = repo_root / "node_modules" / "@mlightcad" / "libredwg-web" / "package.json"

    missing_capabilities: list[dict[str, str]] = []
    for name in ("git", "git-lfs"):
        if not shutil.which(name):
            missing_capabilities.append({"capability": "工程版本管理", "missing": name, "remediation": f"请安装 {name}"})
    if not node_ver or tuple(map(int, node_ver.lstrip("v").split(".")[:2])) < (20, 16):
        missing_capabilities.append(
            {
                "capability": "DWG 解析与 OpenFlow3D 仿真",
                "missing": "node (Node.js >= 20.16)",
                "remediation": "请安装 Node.js >= 20.16 并将其加入 PATH",
            }
        )
    if of3d_info["version"] != "1.0.0":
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
        "guidance_zh": "新工程冷启动可先用 list_process_templates / describe_process_template / apply_process_template 挂载工艺模板并生成必问清单，再按 plan_routes → compile_process（或 propose_design）→ confirm_design 推进；compile_scenario 用于核验引擎编译映射。",
        "tools": (
            "list_process_templates",
            "describe_process_template",
            "apply_process_template",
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
            "verify_adopted_run",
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
        "guidance_zh": "最终交付统一推荐工程根目录单文件全结果离线 HTML：原生仿真调 deliver_run(output_format='html-bundle')，定制/重构高可读浅色离线报告调 compose_report_html（并自动执行视觉规范硬校验），独立复核 HTML 视觉规范调 check_html_ui，单车换盘调 export_exchange，存量旧工程迁移调 migrate_deliverables。",
        "tools": (
            "deliver_run",
            "compose_report_html",
            "check_html_ui",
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



def register_mcp_bridge_tools(catalog, allowed_names: set[str] | None = None, excluded_names: set[str] | None = None) -> None:
    """Register legacy MCP_TOOLS entries matching allowed_names / excluded_names."""
    from cad2sim.plugins.outputs.mcp_server import MCP_TOOLS, legacy_call

    def bridge(name, args, ctx):
        hub = catalog._resolve_hub(args, ctx)
        if name == "confirm_design":
            draft = hub.ws.read_ir("draft")
            if draft and draft["revision"] == args["revision"] and not draft["ready"]:
                return error_response("needs_input", "请先处理待确认问题", "pending_questions",
                                      data={"questions": draft["questions"] + draft["ai_questions"]})
        result = legacy_call(hub, name, args)
        if name == "compare_profiles":
            return ok_response("工况对比完成", {"profiles": result})
        return ok_response(name, result)

    for entry in MCP_TOOLS:
        name = entry["name"]
        if allowed_names is not None and name not in allowed_names:
            continue
        if excluded_names is not None and name in excluded_names:
            continue
        if name in catalog._tools:
            continue
        schema = entry["inputSchema"]
        effect = {
            "propose_design": "write_draft",
            "parse_sources": "write_draft",
            "register_source": "write_draft",
            "confirm_design": "confirm_revision",
            "compare_profiles": "simulate",
            "export_project": "export",
        }.get(name, "read_only")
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
        catalog.register(descriptor, lambda args, ctx, name=name: bridge(name, args, ctx))
