"""A2 comprehensive tests: plugin lifecycle, ToolCatalog, cross-entry consistency,
project isolation, constrained edits + restore, requirements ledger, persistent questions,
and zero-project clean startup.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import changes, model
from cad2sim.core.project_manager import ProjectManager
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.outputs.mcp_server import call as mcp_call
from cad2sim.runtime.contracts import BasePlugin, PluginError, PluginManifest
from cad2sim.runtime.registry import PluginRegistry, create_default_registry
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_dxf, build_two_segment_project

ROOT = Path(__file__).resolve().parents[1]


class _GoodExternalPlugin(BasePlugin):
    manifest = PluginManifest(
        id="ext-demo-ok",
        name="External Demo OK",
        kind="check",
        version="1.0.0",
        entrypoint="tests.test_a2_runtime_and_state:_GoodExternalPlugin",
        api_range=">=0.1.0,<2.0.0",
        provides=["check.demo"],
        tools=["demo_ping"],
        builtin=False,
    )

    @classmethod
    def get_tools(cls):
        return [
            {
                "tool_id": "demo_ping",
                "version": "1.0.0",
                "provider": "ext-demo-ok",
                "kind": "plugin",
                "title_zh": "外部插件探针",
                "description_zh": "测试外部插件注册与可用性隔离。",
                "scope": "workspace",
                "side_effect": "read_only",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                "output_schema": {"type": "object"},
            }
        ]

    def invoke_tool(self, tool_id, args, ctx):
        return {
            "status": "ok",
            "summary": "pong",
            "data": {"plugin": "ext-demo-ok"},
            "issues": [],
            "artifacts": [],
            "effective_revision": None,
            "run_id": None,
            "request_id": None,
        }


class _MissingDepPlugin(BasePlugin):
    manifest = PluginManifest(
        id="ext-missing-dep",
        name="Missing Dep Plugin",
        kind="check",
        version="1.0.0",
        entrypoint="tests.test_a2_runtime_and_state:_MissingDepPlugin",
        builtin=False,
    )

    @classmethod
    def check_dependencies(cls):
        return False, ["fake_binary_xyz"]


class _IncompatibleApiPlugin(BasePlugin):
    manifest = PluginManifest(
        id="ext-bad-api",
        name="Incompatible API Plugin",
        kind="check",
        version="1.0.0",
        entrypoint="tests.test_a2_runtime_and_state:_IncompatibleApiPlugin",
        api_range=">=9.0.0",
        builtin=False,
    )


class TestA2RuntimeAndState(unittest.TestCase):
    def test_a2_1_plugin_lifecycle_duplicate_missing_dep_and_isolation(self) -> None:
        reg = create_default_registry()
        reg.register(_GoodExternalPlugin)
        reg.register(_MissingDepPlugin)
        reg.register(_IncompatibleApiPlugin)

        # Duplicate id without replace=True must be rejected
        with self.assertRaises(PluginError):
            reg.register(_GoodExternalPlugin)

        # States accurately tracked
        self.assertEqual(reg.plugin_status("ext-demo-ok")["status"], "ready")
        self.assertEqual(reg.plugin_status("ext-missing-dep")["status"], "missing_dependency")
        self.assertEqual(reg.plugin_status("ext-bad-api")["status"], "incompatible")

        # Disable plugin -> unavailable, other tools unaffected
        catalog = ToolCatalog(reg)
        self.assertEqual(catalog.call_tool("demo_ping", {})["status"], "ok")
        reg.set_enabled("ext-demo-ok", False)
        self.assertEqual(reg.plugin_status("ext-demo-ok")["status"], "disabled")
        self.assertEqual(catalog.call_tool("demo_ping", {})["status"], "unsupported")
        self.assertEqual(catalog.call_tool("check_environment", {})["status"], "ok")

        # Chinese keyword search finds tools
        found = catalog.find_tools("变更")
        self.assertIn("change_propose", [t["tool_id"] for t in found])

    def test_a2_1_untrusted_external_plugins_yml_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            yml = Path(tmp) / "plugins.yml"
            yml.write_text(
                "plugins:\n  - entrypoint: tests.test_a2_runtime_and_state:_GoodExternalPlugin\n",
                encoding="utf-8",
            )
            reg = PluginRegistry()
            with self.assertRaises(PluginError):
                reg.load_external_manifest(yml)
            loaded = reg.load_external_manifest(yml, allow_external=True)
            self.assertEqual(loaded, 1)

    def test_a2_2_cross_entry_consistency_mcp_cli_catalog(self) -> None:
        import os

        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "line-a")
            hub = Cad2SimHub(proj)

            # MCP entry
            mcp_res = mcp_call(hub, "get_context", {})
            self.assertEqual(mcp_res["status"], "ok")
            self.assertEqual(mcp_res["data"]["project_id"], "line-a")

            # ToolCatalog entry
            cat_res = ToolCatalog(hub.registry).call_tool("get_context", {}, {"hub": hub})
            self.assertEqual(cat_res["status"], "ok")
            self.assertEqual(cat_res["data"]["project_id"], "line-a")

            # CLI entry (explicit --dir, tool list, and CAD2SIM_WORKSPACE_DIR isolation)
            env = dict(os.environ)
            venv_sp = str(ROOT / ".venv" / "Lib" / "site-packages")
            env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{venv_sp}" + (f"{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else "")
            env["CAD2SIM_WORKSPACE_DIR"] = str(tmp)
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", "tool", "call", "get_context", "--dir", str(proj)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=True,
            )
            cli_res = json.loads(proc.stdout)
            self.assertEqual(cli_res["status"], "ok")
            self.assertEqual(cli_res["data"]["project_id"], "line-a")

            proc_list = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", "tool", "list"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=True,
            )
            grouped = json.loads(proc_list.stdout)
            self.assertEqual(grouped["total"], len(ToolCatalog(hub.registry).list_tools()))
            self.assertGreaterEqual(grouped["total"], 64)
            self.assertGreaterEqual(len(grouped["categories"]), 10)

            proc_ws = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", "tool", "call", "list_projects"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=True,
            )
            ws_res = json.loads(proc_ws.stdout)
            self.assertEqual(ws_res["status"], "ok")
            self.assertEqual([p["id"] for p in ws_res["data"]["projects"]], ["line-a"])

    def test_a2_3_project_isolation_chinese_paths_and_duplicate_upload_backup(self) -> None:
        with TemporaryDirectory() as tmp:
            ws_root = Path(tmp) / "中文 工作区"
            pm = ProjectManager(ws_root)
            pm.create_project("甲工程", project_id="proj-a")
            pm.create_project("乙工程", project_id="proj-b")

            dxf1 = build_two_segment_dxf(Path(tmp) / "v1.dxf", reversed_second=False)
            dxf2 = build_two_segment_dxf(Path(tmp) / "v2.dxf", reversed_second=True)

            pm.upload_source("proj-a", "layout.dxf", dxf1.read_bytes())
            pm.upload_source("proj-a", "layout.dxf", dxf2.read_bytes())

            # Original snapshot preserved under sources/.originals/
            originals = list((ws_root / "proj-a" / "sources" / ".originals").glob("layout.*.dxf"))
            self.assertEqual(len(originals), 1)
            # Path traversal rejected
            with self.assertRaises(ValueError):
                pm.upload_source("proj-a", "../evil.dxf", dxf1.read_bytes())
            # Project B unaffected
            self.assertEqual(pm.get_hub("proj-b").ws.load_manifest()["sources"], [])

    def test_a2_4_constrained_edit_idempotency_out_of_scope_and_restore(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "t02-edit")
            hub = Cad2SimHub(proj)
            t0 = hub.simulate("baseline", "fifo-default")
            self.assertAlmostEqual(t0["duration_s"], 42.5, places=2)
            rev0 = model.saved_design(hub.ws)["revision"]

            # Out-of-scope edit rejected
            bad_scope = changes.propose_change(
                hub,
                {
                    "tool_id": "change_propose",
                    "project_id": "t02-edit",
                    "base_revision": rev0,
                    "request_id": "req-bad-scope",
                    "changes": [{"op": "remove", "target": "op:称重"}],
                    "allowed_changes": ["op:扫码.seconds"],
                },
            )
            self.assertEqual(bad_scope["status"], "conflict")

            # Valid constrained edit: change ONLY 扫码 2s -> 4s, keep 称重 intact!
            edit_req = {
                "tool_id": "change_propose",
                "project_id": "t02-edit",
                "base_revision": rev0,
                "request_id": "req-scan-4s",
                "changes": [
                    {"op": "set", "target": "op:扫码", "field": "seconds", "old": 2.0, "value": 4.0, "unit": "s"}
                ],
                "allowed_changes": ["op:扫码.seconds"],
            }
            prop = changes.propose_change(hub, edit_req)
            self.assertEqual(prop["status"], "ok")
            draft_id = prop["data"]["draft_id"]

            # Idempotent retry with same request_id + same payload -> exact replay
            replay = changes.propose_change(hub, edit_req)
            self.assertTrue(replay["data"].get("idempotent_replay"))

            # Conflicting retry with same request_id + different payload -> conflict
            conflict_req = dict(edit_req, changes=[{"op": "set", "target": "op:扫码", "field": "seconds", "old": 2.0, "value": 5.0, "unit": "s"}])
            self.assertEqual(changes.propose_change(hub, conflict_req)["status"], "conflict")

            # Confirm draft -> new revision, weigher preserved, duration becomes 44.5s!
            conf = changes.confirm_change_draft(hub, draft_id)
            self.assertEqual(conf["status"], "ok")
            ops_after = hub.ws.read_ir("process")["rules"]["operations"]
            self.assertEqual([o["name"] for o in ops_after], ["扫码", "称重"])
            self.assertEqual(ops_after[0]["seconds"], 4.0)
            t1 = hub.simulate("baseline", "fifo-default")
            self.assertAlmostEqual(t1["duration_s"], 44.5, places=2)

            # Stale confirm of old draft rejected
            self.assertEqual(changes.confirm_change_draft(hub, draft_id)["status"], "conflict")

            # Restore to rev0 -> creates traceable new revision, duration returns to 42.5s!
            rest = changes.restore_revision(hub, rev0, request_id="req-restore-1")
            self.assertEqual(rest["status"], "ok")
            self.assertEqual(rest["data"]["restored_from"], rev0)
            t2 = hub.simulate("baseline", "fifo-default")
            self.assertAlmostEqual(t2["duration_s"], 42.5, places=2)

    def test_a2_5_and_6_requirements_ledger_and_persistent_questions_across_rename(self) -> None:
        with TemporaryDirectory() as tmp:
            pm = ProjectManager(Path(tmp))
            pm.create_project("初始名", project_id="proj-q")
            hub = pm.get_hub("proj-q")

            changes.upsert_requirement(
                hub.ws,
                {
                    "req_id": "req-01",
                    "original_text": "称重失败退回扫码，最多返工两次",
                    "status": "pending_confirmation",
                    "scope": "op:称重",
                    "target_field": "rules.rework",
                    "expected": "max_rework=2",
                    "check_method": "Q04.rework_limit",
                },
            )
            q = changes.add_question(
                hub.ws,
                question_id="q-rework-exit",
                target_id="op:称重",
                prompt="第三次称重失败后应送往哪个异常出口？",
                consequence="未确认出口前无法开启返工仿真",
            )
            # Rename project -> questions & requirements persist!
            pm.rename_project("proj-q", "改名后的工程")
            hub_reopened = pm.get_hub("proj-q")
            self.assertEqual(len(changes.list_requirements(hub_reopened.ws)), 1)
            self.assertEqual(len(changes.list_questions(hub_reopened.ws, only_open=True)), 1)

            # Resolve question via second client
            resolved = changes.resolve_question(
                hub_reopened.ws,
                question_id=q["question_id"],
                answer="reject_chute_01",
                rationale="现场工程师确认异常剔除口",
            )
            self.assertEqual(resolved["status"], "resolved")
            self.assertEqual(len(changes.list_questions(hub_reopened.ws, only_open=True)), 0)

    def test_a2_7_clean_zero_project_startup(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "blank-root"
            root.mkdir()
            pm = ProjectManager(root)
            cat = ToolCatalog()
            ctx = {"pm": pm}

            r_proj = cat.call_tool("list_projects", {}, ctx)
            self.assertEqual(r_proj["status"], "ok")
            self.assertEqual(r_proj["data"]["projects"], [])

            # Can check tools & environment on empty workspace
            r_env = cat.call_tool("check_environment", {}, ctx)
            self.assertEqual(r_env["status"], "ok")

            # Cannot run simulation on empty workspace without a project
            r_sim = cat.call_tool("run_simulation", {}, ctx)
            self.assertEqual(r_sim["status"], "failed")


if __name__ == "__main__":
    unittest.main()
