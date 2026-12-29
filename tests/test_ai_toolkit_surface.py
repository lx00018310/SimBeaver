"""AI Agent Toolkit surface contract tests: tool preservation and grouped index,
CLI tool list/find/describe/call & CAD2SIM_WORKSPACE_DIR isolation, zero FastAPI/Uvicorn
imports in production code, and single-file all-in-one offline HTML verification.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core.validator import validate_document
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import TOOL_CATEGORIES, ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {
    "project_init", "project_status", "project_commit", "project_history",
    "project_diff", "project_tag", "project_restore",
    # 1. 环境诊断与工具发现 (6)
    "check_environment",
    "find_tools",
    "describe_tool",
    "list_plugins",
    "engine_capabilities",
    "list_checks",
    # 2. 工作区与工程生命周期 (4)
    "list_projects",
    "create_project",
    "get_context",
    "list_runs",
    # 3. 资料导入与文档解析 (4)
    "import_source",
    "register_source",
    "parse_sources",
    "read_document",
    # 4. 图纸核图、空间测量与差异对比 (7)
    "inspect_drawing",
    "inspect_entities",
    "locate_labels",
    "query_region",
    "measure_geometry",
    "diff_layouts",
    "diff_cad",
    # 5. 业务台账、角色与规则核验 (6)
    "upsert_requirement",
    "list_requirements",
    "add_question",
    "resolve_question",
    "resolve_roles",
    "validate_rework_rule",
    # 6. 工艺编译、路由建模与设计确认 (8)
    "list_process_templates",
    "describe_process_template",
    "apply_process_template",
    "plan_routes",
    "compile_process",
    "propose_design",
    "confirm_design",
    "compile_scenario",
    # 7. 受约束局部修改与版本回退 (3)
    "change_propose",
    "confirm_change",
    "restore_revision",
    # 8. 仿真执行、工况对比与单车换盘 (3)
    "run_simulation",
    "compare_profiles",
    "simulate_exchange",
    # 9. 独立质量审查、事件追踪与根因分析 (9)
    "verify_project",
    "run_checks",
    "audit_run",
    "audit_exchange",
    "diagnose_run",
    "get_events",
    "trace_load",
    "explain_wait",
    "inspect_issue",
    # 10. 冻结实验管理与多方案自动寻优 (17)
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
    # 10. 结果交付与可复用能力/配方 (12)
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
    "compose_report_html",
    "check_html_ui",
}


class TestAiToolkitSurface(unittest.TestCase):
    def test_01_all_tools_registered_categorized_and_schema_valid(self) -> None:
        cat = ToolCatalog()
        registered = {d["tool_id"] for d in cat.list_tools()}
        self.assertGreaterEqual(len(EXPECTED_TOOLS), 64)
        self.assertEqual(registered, EXPECTED_TOOLS)

        # Every tool descriptor strictly passes tool.schema.json (additionalProperties: false)
        for tid, entry in cat._tools.items():
            errs = validate_document("tool", entry.descriptor)
            self.assertEqual(errs, [], f"Tool {tid} failed tool.schema.json: {errs}")
            # Legacy bridged tools have Chinese titles
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in entry.descriptor["title_zh"]), tid)

        # TOOL_CATEGORIES covers 100% of registered tools with zero duplicates
        cat_ids = [tid for c in TOOL_CATEGORIES for tid in c["tools"]]
        self.assertEqual(len(cat_ids), len(set(cat_ids)), "Duplicate tool_id in TOOL_CATEGORIES")
        self.assertEqual(set(cat_ids), registered)

        grouped = cat.list_tools_grouped()
        self.assertEqual(grouped["total"], len(EXPECTED_TOOLS))
        self.assertEqual(len(grouped["categories"]), len(TOOL_CATEGORIES))
        self.assertEqual(sum(c["count"] for c in grouped["categories"]), len(EXPECTED_TOOLS))

        # Removed 'project' option must not appear in deliver_run / export_project enums
        deliver_enum = cat.describe_tool("deliver_run")["input_schema"]["properties"]["output_format"]["enum"]
        export_enum = cat.describe_tool("export_project")["input_schema"]["properties"]["target"]["enum"]
        self.assertNotIn("project", deliver_enum)
        self.assertNotIn("project", export_enum)

        # MCP tools/list exposes Chinese descriptions for all registered tools
        from cad2sim.plugins.outputs.mcp_server import all_mcp_tools

        mcp_by_name = {t["name"]: t for t in all_mcp_tools()}
        self.assertTrue(EXPECTED_TOOLS <= set(mcp_by_name))
        for tid in EXPECTED_TOOLS:
            self.assertTrue(
                any("\u4e00" <= ch <= "\u9fff" for ch in mcp_by_name[tid]["description"]),
                f"MCP tool {tid} missing Chinese description",
            )

    def test_02_docs_tools_md_in_sync_with_catalog(self) -> None:
        cat = ToolCatalog()
        expected_md = cat.generate_tools_markdown()
        actual_md = (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8")
        self.assertEqual(actual_md, expected_md)

    def test_readme_tool_groups_match_catalog(self) -> None:
        expected = {str(i): set(g["tools"]) for i, g in enumerate(TOOL_CATEGORIES, 1)}
        for name in ("README.md", "README.zh-CN.md"):
            content = (ROOT / name).read_text(encoding="utf8")
            rows = re.findall(r"^\| \*\*(\d+)\*\* \|[^|]+\|([^|]+)\|", content, re.M)
            self.assertEqual(len(rows), len(expected), name)
            self.assertEqual({index: set(re.findall(r"`(.*?)`", tools)) for index, tools in rows}, expected, name)

    def test_03_cli_tool_discovery_and_workspace_env_isolation(self) -> None:
        with TemporaryDirectory() as tmp:
            ghost_ws = Path(tmp) / "not-created-yet"
            env = dict(os.environ)
            env["CAD2SIM_WORKSPACE_DIR"] = str(ghost_ws)
            venv_sp = str(ROOT / ".venv" / "Lib" / "site-packages")
            env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{venv_sp}" + (
                f"{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else ""
            )

            # Read-only metadata commands (including tool call check_environment) MUST NOT create workspace dir
            for argv in (
                ["tool", "list"],
                ["tool", "find", "核图"],
                ["tool", "describe", "deliver_run"],
                ["tool", "call", "check_environment", "--args", "{}"],
            ):
                proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", *argv],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=True,
                )
                payload = json.loads(proc.stdout)
                self.assertTrue(payload)
            self.assertFalse(ghost_ws.exists(), "Read-only tool metadata commands should not create workspace dir")

            # Calling list_projects respects CAD2SIM_WORKSPACE_DIR and returns empty list
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", "tool", "call", "list_projects"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=True,
            )
            res = json.loads(proc.stdout)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["data"]["projects"], [])

    def test_04_zero_fastapi_uvicorn_imports_in_production_package(self) -> None:
        forbidden = {"fastapi", "uvicorn"}
        for py_file in (ROOT / "cad2sim").rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, forbidden, f"Forbidden import '{top}' in {py_file}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, forbidden, f"Forbidden import '{top}' in {py_file}")

    def test_05_single_file_offline_html_contains_all_results_and_no_workbench_remnants(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "offline-check")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog(hub.registry)
            cat.call_tool(
                "upsert_requirement",
                {
                    "req_id": "req-scan-weigh",
                    "original_text": "先扫码再称重",
                    "status": "implemented",
                    "target_field": "rules.operations",
                    "expected": ["扫码", "称重"],
                    "check_method": "Q04.required_sequence",
                },
                {"hub": hub},
            )
            trace = hub.simulate("baseline", "fifo-default")
            out = hub.deliver("html-bundle", run_id=trace["run_id"])
            html_path = Path(out["html_path"])
            self.assertTrue(html_path.is_file())
            html_text = html_path.read_text(encoding="utf-8")

            # Must include all result sections and embedded ledger/audits/orders
            for marker in (
                'id="simCanvas"',
                'id="planView"',
                'id="stats"',
                'id="seek"',
                'id="play"',
                "KPI 总览与设备利用率",
                "独立质量审查、几何核验与需求台账",
                "工艺路径、工序配置与输送段容量",
                "订单执行明细",
                "生效参数、源资料清单与假设说明",
                "window.__CAD2SIM_DATA__",
            ):
                self.assertIn(marker, html_text)

            # Must NOT contain online workbench or /api/ remnants or wrong field names
            for forbidden in ("/api/", "<!--__DATA_BOOTSTRAP__-->", "<!--__RENDERER_25D__-->", "id=\"upload\"", "id=\"drop\"", "zero_length_edges"):
                self.assertNotIn(forbidden, html_text)
            self.assertIn("coincident_transfers", html_text)
            self.assertIn("c?.result?.status", html_text)

            # Embedded JSON contains ledger, audits, business_checks, sources
            m = re.search(r"window\.__CAD2SIM_DATA__ = (\{.*?\});</script>", html_text, re.S)
            self.assertIsNotNone(m)
            embedded = json.loads(m.group(1))
            self.assertTrue(embedded["standalone"])
            self.assertEqual(embedded["ledger"]["requirements"][0]["req_id"], "req-scan-weigh")
            self.assertTrue(embedded["trace"]["audits"])
            self.assertTrue(embedded["trace"]["business_checks"])
            self.assertTrue(embedded["sources"])


if __name__ == "__main__":
    unittest.main()
