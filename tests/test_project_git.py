import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cad2sim.core.project_git import git
from cad2sim.core.project_manager import ProjectManager
from cad2sim.plugins.outputs.mcp_server import call as mcp_call
from cad2sim.runtime.tools import ToolCatalog


@unittest.skipUnless(
    shutil.which("git") and shutil.which("git-lfs"), "Git and LFS required"
)
class ProjectGit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pm = ProjectManager(tmp.name)
        self.root = Path(tmp.name) / "样例"
        self.cat = ToolCatalog()
        git(tmp.name, "init", "-q")
        self.call("init", name="示例")
        for k, v in [("name", "Test"), ("email", "test@example.invalid")]:
            self.git("config", "user." + k, v)

    def git(self, *args):
        return git(self.root, *args)

    def call(self, action, fail=False, **args):
        payload = {"project_id": "样例", **args}
        if action in ("init", "restore"):
            result = mcp_call(self.pm, "project_" + action, payload)
        else:
            result = self.cat.call_tool("project_" + action, payload, {"pm": self.pm})
        self.assertEqual(result["status"] == "ok", not fail, result)
        return result.get("data")

    def test_local_versions(self):
        self.assertEqual(self.call("status")["head"], "")
        for name in [".env", ".cad2sim/cache/test", "a.key", "debug.log"]:
            (self.root / name).write_text("private")
        (self.root / "sources/test.dwg").write_bytes(b"binary\r\n\x00")
        (self.root / "design.json").write_text('{"n":1}')
        (self.root / ".cad2sim/out/a.html").write_text("report")
        (self.root / ".cad2sim/history/a.json").write_text("{}")
        head = self.call("commit", base_head="", message="初版")["head"]
        self.assertIn("oid sha256", self.git("show", "HEAD:sources/test.dwg"))
        self.assertIn(
            "package_sha256", json.loads((self.root / "cad2sim.lock.json").read_text())
        )
        self.assertEqual(self.call("status")["changes"], [])
        self.call("tag", base_head=head, tag="v1")
        (self.root / "design.json").write_text('{"n":2}')
        self.call("commit", fail=True, base_head="", message="stale")
        head2 = self.call("commit", base_head=head, message="修改")["head"]
        self.assertIn('+{"n":2}', self.call("diff", before="v1", after=head2)["config"])
        self.assertEqual(len(self.call("history")["history"]), 2)
        self.call("restore", ref="v1", new_project_id="副本")
        copy = self.root.parent / "副本"
        self.assertEqual(git(copy, "rev-parse", "HEAD"), head)
        self.assertEqual(git(copy, "rev-parse", "v1"), head)
        self.assertEqual(git(copy, "remote"), "")
        self.assertEqual(self.git("rev-parse", "HEAD"), head2)
        self.assertEqual((copy / "sources/test.dwg").read_bytes(), b"binary\r\n\x00")
        self.assertEqual((copy / "design.json").read_text(), '{"n":1}')
        self.assertEqual((self.root / "design.json").read_text(), '{"n":2}')
        for name in [".env", ".cad2sim/cache/test", "a.key", "debug.log"]:
            self.assertFalse((copy / name).exists())
        self.assertTrue((copy / ".cad2sim/out/a.html").exists())
        self.assertTrue((copy / ".cad2sim/history/a.json").exists())
        self.call("restore", fail=True, ref="v1", new_project_id="副本")
        self.call("restore", fail=True, ref="v1", new_project_id="../escape")
        self.call("restore", fail=True, ref="--help", new_project_id="new")

        oid = self.git("show", "HEAD:sources/test.dwg").split("sha256:")[1].split()[0]
        obj = self.root / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid
        obj.write_bytes(b"corrupted")
        self.call("restore", fail=True, ref=head, new_project_id="损坏副本")
        self.assertFalse((self.root.parent / "损坏副本").exists())
        self.assertFalse(list(self.root.parent.glob(".restore-*")))
        self.assertEqual((copy / "sources/test.dwg").read_bytes(), b"binary\r\n\x00")

    def test_parent_and_index_isolation(self):
        self.pm.create_project("other")
        with patch.object(
            os, "environ", dict(os.environ, GIT_DIR=str(self.root.parent / ".git"))
        ):
            self.assertEqual(self.call("status")["head"], "")
            res = self.cat.call_tool(
                "project_commit",
                {"project_id": "other", "message": "no", "base_head": ""},
                {"pm": self.pm},
            )
            self.assertEqual(res["status"], "failed")
        self.git("add", "cad2sim.yml")
        self.call("commit", fail=True, base_head="", message="no")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "cad2sim.yml")
