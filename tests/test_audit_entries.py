import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cad2sim.core.project_manager import ProjectManager
from cad2sim.plugins.outputs.mcp_server import handle, call
from cad2sim.runtime.contracts import PluginError
from cad2sim.runtime.tools import ToolCatalog
from cad2sim.quality.events import inspect_issue


class AuditEntries(unittest.TestCase):
    def test_project_discovery_never_imports_and_isolates_bad_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            pm = ProjectManager(Path(td) / "projects")
            self.assertEqual(pm.list_projects(), [])
            self.assertFalse(pm.root.exists())
            for name in ["../x", "v1.2", ""]:
                with self.assertRaises(ValueError):
                    pm.create_project("test", name)
            pm.create_project("good")
            pm.create_project("broken")
            (pm.root / "broken/cad2sim.yml").write_text("[", encoding="utf8")
            yml = pm.root / "good/plugins.yml"
            yml.write_text("trusted_by_user: true", encoding="utf8")
            with patch("cad2sim.core.project_manager.Cad2SimHub") as hub:
                self.assertEqual([x["status"] for x in pm.list_projects()], ["error", "empty"])
                hub.assert_not_called()
            with self.assertRaises(PluginError):
                ToolCatalog().registry.load_external_manifest(yml)

    def test_mcp_arguments_and_health(self):
        self.assertIn("result", handle(None, dict(id=1, method="initialize", params=None)))
        self.assertIn("error", handle(None, dict(id=1, method="initialize", params=[])))
        cat = ToolCatalog()
        self.assertEqual(cat.call_tool("check_environment", [])["issues"][0]["code"], "invalid_args")
        self.assertEqual(cat.call_tool("get_context", {"project_id": ""})["issues"][0]["code"], "invalid_args")
        with tempfile.TemporaryDirectory() as td:
            pm = ProjectManager(td)
            pm.create_project("test")
            single = call(pm.get_hub("test"), "inspect_entities", {})
            self.assertEqual(single, call(pm, "inspect_entities", {"project_id": "test"}))
            self.assertIn("data", single)

    def test_envelopes_prioritize_failed_checks_and_require_evidence(self):
        cat = ToolCatalog()
        self.assertEqual(cat.call_tool("run_checks", {"requirements": []})["status"], "ok")
        self.assertEqual(cat.call_tool("run_checks", {"requirements": {}})["status"], "failed")
        report = cat.call_tool("run_checks", {"order_tail_closure": {}})
        self.assertEqual(report["data"]["checks"][0]["status"], "unverified")
        report["data"]["checks"].append({"check_id": "x", "status": "fail",
                                        "first_violation": {"order_id": "o", "time_s": 5}})
        result = inspect_issue([{"order_id": "o", "time_s": t} for t in (5, 50)], report)
        self.assertEqual(result["check_id"], "x")
        self.assertEqual(len(result["nearby_events"]), 1)
        with self.assertRaises(ValueError):
            inspect_issue([], {"data": {}})
