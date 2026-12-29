"""PLAN-5 P1 tests: root-level formal HTML publishing, conflict protection, legacy migration, cache safety, and Git/LFS compatibility."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cad2sim.core.project_git import git
from cad2sim.core.project_manager import ProjectManager
from cad2sim.core.workspace import DeliveryConflictError
from cad2sim.gui.light_ui import validate_light_ui_html
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class TestPlan5P1RootDelivery(unittest.TestCase):
    def _make_project(self, base: Path, name: str = "中文 工程 测试") -> tuple[ProjectManager, Cad2SimHub, ToolCatalog]:
        pm = ProjectManager(base)
        proj_dir = build_two_segment_project(base / name)
        hub = Cad2SimHub(proj_dir)
        cat = ToolCatalog(hub.registry)
        return pm, hub, cat

    def test_root_html_delivery_chinese_space_path_and_internal_json_stay_private(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, hub, cat = self._make_project(Path(td), "中文 工程 交付")
            trace = hub.simulate("baseline", "fifo-default")
            rid = trace["run_id"]

            # html-bundle -> <root>/cad2sim_offline.html
            res_html = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(res_html["status"], "ok", res_html)
            html_path = Path(res_html["data"]["delivery"]["html_path"])
            self.assertEqual(html_path, hub.ws.root / "cad2sim_offline.html")
            self.assertTrue(html_path.is_file())
            self.assertGreater(html_path.stat().st_size, 1024)
            self.assertFalse((hub.ws.out_dir / "cad2sim_offline.html").exists())

            # report-html joins the shared file
            res_rep = cat.call_tool(
                "deliver_run",
                {"output_format": "report-html", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(res_rep["status"], "ok", res_rep)
            rep_path = Path(res_rep["data"]["delivery"]["report_path"])
            self.assertEqual(rep_path, html_path)
            self.assertTrue(rep_path.is_file())
            report = validate_light_ui_html(rep_path.read_text(encoding="utf8"))
            self.assertTrue(report["ok"], report)

            # web-25d stays internal JSON under .cad2sim/out/
            res_web = cat.call_tool(
                "deliver_run",
                {"output_format": "web-25d", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(res_web["status"], "ok", res_web)
            web_path = Path(res_web["data"]["delivery"]["payload_path"])
            self.assertEqual(web_path.parent, hub.ws.out_dir)
            self.assertEqual(web_path.suffix, ".json")

            # Repeat delivery of unmodified tool deliverable succeeds cleanly
            res_repeat = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(res_repeat["status"], "ok", res_repeat)
            self.assertEqual(
                res_repeat["data"]["delivery"]["delivery_sha256"],
                res_rep["data"]["delivery"]["delivery_sha256"],
            )

            # No temp staging files left behind in root
            self.assertEqual(list(hub.ws.root.glob(".cad2sim_pub_*.tmp")), [])

    def test_conflict_on_stranger_and_hand_edited_file_with_explicit_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, hub, cat = self._make_project(Path(td), "conflict-proj")
            trace = hub.simulate("baseline", "fifo-default")
            rid = trace["run_id"]

            # 1. Stranger file with same name -> conflict, original preserved
            target = hub.ws.root / "cad2sim_offline.html"
            stranger_bytes = b"<html><body>user hand-crafted page</body></html>"
            target.write_bytes(stranger_bytes)

            r_conflict = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(r_conflict["status"], "conflict", r_conflict)
            self.assertEqual(r_conflict["issues"][0]["code"], "delivery_conflict")
            self.assertEqual(target.read_bytes(), stranger_bytes)

            # Explicit backup_and_replace saves original and publishes cleanly
            r_backup = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid, "conflict_policy": "backup_and_replace"},
                {"hub": hub},
            )
            self.assertEqual(r_backup["status"], "ok", r_backup)
            bak = Path(r_backup["data"]["delivery"]["backup_path"])
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_bytes(), stranger_bytes)
            self.assertIn("window.__CAD2SIM_DATA__", target.read_text(encoding="utf-8"))

            # 2. Hand-editing tracked deliverable -> conflict, edits preserved
            edited_bytes = target.read_bytes() + b"\n<!-- manual note -->"
            target.write_bytes(edited_bytes)
            r_edited = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid},
                {"hub": hub},
            )
            self.assertEqual(r_edited["status"], "conflict", r_edited)
            self.assertEqual(r_edited["data"]["reason"], "modified_by_user")
            self.assertEqual(target.read_bytes(), edited_bytes)

            # Explicit overwrite succeeds
            r_overwrite = cat.call_tool(
                "deliver_run",
                {"output_format": "html-bundle", "run_id": rid, "conflict_policy": "overwrite"},
                {"hub": hub},
            )
            self.assertEqual(r_overwrite["status"], "ok", r_overwrite)
            self.assertNotEqual(target.read_bytes(), edited_bytes)

    def test_traversal_empty_audit_failure_and_atomic_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, hub, _ = self._make_project(Path(td), "safety-proj")
            ws = hub.ws

            # Unsafe IDs and filenames rejected
            for bad_id in ("../escape", "a/b", "a\\b", "a:b", ".hidden", ""):
                with self.assertRaises(ValueError):
                    ws.delivery_filename("openflow3d-html", run_id=bad_id)
                with self.assertRaises(ValueError):
                    ws.delivery_target(f"{bad_id}.html")

            # Empty staged file rejected
            empty_file = ws.out_dir / "empty.html"
            empty_file.parent.mkdir(parents=True, exist_ok=True)
            empty_file.write_bytes(b"")
            with self.assertRaises(ValueError):
                ws.publish_html(empty_file, "html-bundle", run_id="run-1")

            # Failed audit rejected
            ok_file = ws.out_dir / "ok.html"
            ok_file.write_text("<html>ok</html>", encoding="utf-8")
            with self.assertRaises(ValueError):
                ws.publish_html(ok_file, "html-bundle", run_id="run-1", audit_status="fail")

            # First publish valid file, then simulate os.replace PermissionError (file locked)
            first = ws.publish_html(ok_file, "html-bundle", run_id="run-1")
            target = Path(first["path"])
            ok_file2 = ws.out_dir / "ok2.html"
            ok_file2.write_text("<html>v2</html>", encoding="utf-8")
            with patch("cad2sim.core.workspace.os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    ws.publish_html(ok_file2, "html-bundle", run_id="run-2")
            self.assertEqual(target.read_text(encoding="utf-8"), "<html>ok</html>")
            self.assertEqual(list(ws.root.glob(".cad2sim_pub_*.tmp")), [])

    def test_report_and_payload_provenance(self):
        from cad2sim.core.legacy import _original_kpi_page
        from cad2sim.core.workspace import DeliveryConflictError

        with tempfile.TemporaryDirectory() as td:
            _, hub, cat = self._make_project(Path(td), "reports")
            trace = hub.simulate("baseline", "fifo-default")
            rid = trace["run_id"]
            ws = hub.ws
            path = ws.out_dir / "kpi_report.html"
            for fake in ["<title>CAD2Sim KPI Report</title>fake", "<html>报告</html>"]:
                path.write_text(fake, encoding="utf8")
                self.assertFalse(ws.migrate_legacy_deliverable(path.name, cleanup_legacy=True)["migrated"])
                self.assertTrue(path.exists())
            saved = ws.load_run_trace(rid)
            path.write_text(_original_kpi_page(saved["snapshot"], saved), encoding="utf8")
            self.assertEqual(ws.migrate_legacy_deliverable(path.name)["run_id"], rid)
            plugin = hub.registry.get("report-html")
            plugin.deliver(saved["snapshot"], saved, ws.out_dir)
            current = path.read_text(encoding="utf8")
            self.assertTrue(validate_light_ui_html(current)["ok"])
            self.assertIn("width:0.0%", current)
            old = current.replace(plugin._bars(saved["kpis"]), plugin._bars(saved["kpis"], legacy=True))
            self.assertIn("background:#374151", old)
            path.write_text(old, encoding="utf8")
            self.assertEqual(ws.migrate_legacy_deliverable(path.name)["run_id"], rid)
            path.write_text(current, encoding="utf8")
            self.assertTrue(ws.migrate_legacy_deliverable(path.name)["migrated"])
            path.write_bytes(path.read_bytes() + b"<script>1</script>")
            self.assertFalse(ws.migrate_legacy_deliverable(path.name)["migrated"])
            result = cat.call_tool("deliver_run", {"output_format": "report-html"}, {"hub": hub})
            self.assertEqual(result["run_id"], rid)
            self.assertEqual(result["artifacts"][0]["path"], result["data"]["output_path"])
            payload = Path(hub.deliver("web-25d", run_id=rid)["payload_path"])
            payload.write_bytes(b"manual")
            with self.assertRaises(DeliveryConflictError):
                hub.deliver("web-25d", run_id=rid)
            output = hub.deliver("web-25d", run_id=rid, conflict_policy="backup_and_replace")
            self.assertEqual(Path(output["backup_path"]).read_bytes(), b"manual")

    def test_legacy_migration_verification_idempotency_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pm, hub, cat = self._make_project(Path(td), "legacy-proj")
            trace = hub.simulate("baseline", "fifo-default")
            rid = trace["run_id"]

            # Simulate an old project having deliverable in .cad2sim/out/cad2sim_offline.html
            out = hub.deliver("html-bundle", run_id=rid)
            root_html = Path(out["html_path"])
            legacy_html = hub.ws.out_dir / "cad2sim_offline.html"
            orig_bytes = root_html.read_bytes()
            orig_sha = hashlib.sha256(orig_bytes).hexdigest()
            legacy_html.write_bytes(orig_bytes)
            root_html.unlink()
            hub.ws.deliveries_ledger_path.unlink(missing_ok=True)

            # Read-only operations MUST NOT auto-migrate
            self.assertEqual(cat.call_tool("list_projects", {}, {"pm": pm})["status"], "ok")
            self.assertEqual(cat.call_tool("get_context", {"project_id": "legacy-proj"}, {"pm": pm})["status"], "ok")
            self.assertFalse(root_html.exists())
            self.assertTrue(legacy_html.exists())

            # Explicit migration verifies provenance, copies bytes identically, keeps legacy by default
            r1 = cat.call_tool("migrate_deliverables", {"filename": "cad2sim_offline.html"}, {"hub": hub})
            self.assertEqual(r1["status"], "ok", r1)
            self.assertTrue(r1["data"]["migrated"])
            self.assertEqual(r1["data"]["sha256"], orig_sha)
            self.assertEqual(hashlib.sha256(root_html.read_bytes()).hexdigest(), orig_sha)
            self.assertTrue(legacy_html.exists())
            self.assertFalse(r1["data"]["legacy_cleaned"])

            # Repeating migration is idempotent no-op
            r2 = cat.call_tool("migrate_deliverables", {"filename": "cad2sim_offline.html"}, {"hub": hub})
            self.assertEqual(r2["status"], "ok", r2)
            self.assertFalse(r2["data"]["migrated"])
            self.assertTrue(r2["data"]["already_current"])

            # Explicit cleanup removes legacy only after byte verification
            r3 = cat.call_tool(
                "migrate_deliverables",
                {"filename": "cad2sim_offline.html", "cleanup_legacy": True},
                {"hub": hub},
            )
            self.assertEqual(r3["status"], "ok", r3)
            self.assertTrue(r3["data"]["legacy_cleaned"])
            self.assertFalse(legacy_html.exists())
            self.assertEqual(hashlib.sha256(root_html.read_bytes()).hexdigest(), orig_sha)

            # Arbitrary HTML name is rejected
            (hub.ws.out_dir / "custom_notes.html").write_text("<html>manual</html>", encoding="utf-8")
            r_arb = cat.call_tool("migrate_deliverables", {"filename": "custom_notes.html"}, {"hub": hub})
            self.assertNotEqual(r_arb["status"], "ok")
            self.assertTrue((hub.ws.out_dir / "custom_notes.html").exists())

            # Unverifiable legacy HTML is kept untouched with clear reason
            root_html.unlink()
            hub.ws.deliveries_ledger_path.unlink(missing_ok=True)
            legacy_html.write_text("<html>corrupted</html>", encoding="utf-8")
            r_bad = cat.call_tool("migrate_deliverables", {"filename": "cad2sim_offline.html"}, {"hub": hub})
            self.assertEqual(r_bad["status"], "needs_input", r_bad)
            self.assertFalse(root_html.exists())
            self.assertTrue(legacy_html.exists())

    def test_reset_project_and_cache_clear_preserve_root_html_user_files_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pm, hub, _ = self._make_project(Path(td), "cache-safe")
            trace = hub.simulate("baseline", "fifo-default")
            out = hub.deliver("html-bundle", run_id=trace["run_id"])
            root_html = Path(out["html_path"])
            user_file = hub.ws.root / "my_notes.md"
            user_file.write_text("# user notes", encoding="utf-8")
            exp_file = hub.ws.experiments_dir / "exp-01" / "spec.json"
            exp_file.parent.mkdir(parents=True, exist_ok=True)
            exp_file.write_text('{"id":"exp-01"}', encoding="utf-8")

            hub.ws.invalidate()
            pm.reset_project("cache-safe", clear_sources=False)

            self.assertTrue(root_html.is_file())
            self.assertTrue(user_file.is_file())
            self.assertTrue(exp_file.is_file())
            self.assertTrue(hub.ws.deliveries_ledger_path.is_file())
            self.assertEqual(len(hub.ws.list_runs()), 1)
            self.assertTrue(hub.ws.list_revisions())

    @unittest.skipUnless(shutil.which("git") and shutil.which("git-lfs"), "Git and LFS required")
    def test_project_git_tracks_root_html_with_lfs_and_restores_old_tag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pm, hub, cat = self._make_project(Path(td), "git-root-html")
            ctx = {"pm": pm}
            self.assertEqual(cat.call_tool("project_init", {"project_id": "git-root-html"}, ctx)["status"], "ok")
            for k, v in [("name", "Test"), ("email", "test@example.invalid")]:
                git(hub.ws.root, "config", "user." + k, v)

            # Commit v1 with legacy .cad2sim/out/cad2sim_offline.html
            (hub.ws.out_dir / "cad2sim_offline.html").write_text("<html>legacy-v1</html>", encoding="utf-8")
            c1 = cat.call_tool("project_commit", {"project_id": "git-root-html", "base_head": "", "message": "v1"}, ctx)
            self.assertEqual(c1["status"], "ok", c1)
            head1 = c1["data"]["head"]
            self.assertEqual(
                cat.call_tool("project_tag", {"project_id": "git-root-html", "base_head": head1, "tag": "v1"}, ctx)["status"],
                "ok",
            )

            # Deliver v2 to project root and commit
            trace = hub.simulate("baseline", "fifo-default")
            hub.deliver("html-bundle", run_id=trace["run_id"])
            st = cat.call_tool("project_status", {"project_id": "git-root-html"}, ctx)
            self.assertTrue(any("cad2sim_offline.html" in line for line in st["data"]["changes"]))
            c2 = cat.call_tool("project_commit", {"project_id": "git-root-html", "base_head": head1, "message": "v2"}, ctx)
            self.assertEqual(c2["status"], "ok", c2)
            head2 = c2["data"]["head"]

            # Verify root HTML is stored via Git LFS
            self.assertIn("oid sha256", git(hub.ws.root, "show", "HEAD:cad2sim_offline.html"))

            # Diff shows root deliverable change
            diff = cat.call_tool("project_diff", {"project_id": "git-root-html", "before": "v1", "after": head2}, ctx)
            self.assertTrue(any("cad2sim_offline.html" in line for line in diff["data"]["files"]))

            # Restore old v1 tag preserves legacy layout without auto-rewriting
            rest = cat.call_tool("project_restore", {"project_id": "git-root-html", "ref": "v1", "new_project_id": "git-restored"}, ctx)
            self.assertEqual(rest["status"], "ok", rest)
            restored = Path(td) / "git-restored"
            self.assertEqual((restored / ".cad2sim" / "out" / "cad2sim_offline.html").read_text(encoding="utf-8"), "<html>legacy-v1</html>")
            self.assertFalse((restored / "cad2sim_offline.html").exists())

    def test_openflow3d_html_delivered_to_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, hub, cat = self._make_project(Path(td), "of3d-root")
            if cat.registry.plugin_status("engine-openflow3d")["status"] != "ready":
                self.skipTest("OpenFlow3D unavailable")
            sim = cat.call_tool("run_simulation", {"engine_id": "engine-openflow3d"}, {"hub": hub})
            self.assertEqual(sim["status"], "ok", sim)
            rid = sim["data"]["run_id"]
            deliv = cat.call_tool("deliver_run", {"output_format": "openflow3d-html", "run_id": rid}, {"hub": hub})
            self.assertEqual(deliv["status"], "ok", deliv)
            out_path = Path(deliv["data"]["output_path"])
            self.assertEqual(out_path, hub.ws.root / "cad2sim_offline.html")
            self.assertTrue(out_path.is_file())
            self.assertEqual(deliv["artifacts"][0]["path"], str(out_path))


if __name__ == "__main__":
    unittest.main()
