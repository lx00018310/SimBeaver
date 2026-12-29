"""Regression coverage for the per-workspace offline document."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cad2sim.core import offline
from cad2sim.core.workspace import DeliveryConflictError, ProjectWorkspace
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog


class SingleOffline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = ProjectWorkspace(Path(temp.name) / "多页 仿真")
        self.ws.ensure_dirs()
        self.root = self.ws.root
        self.path = self.root / offline.FILENAME

    def publish(self, kind, value, **ids):
        staged = self.ws.out_dir / "staged.tmp"
        staged.write_bytes(value)
        return self.ws.publish_html(staged, kind, **ids)

    def pages(self):
        ledger = self.ws.load_deliveries()
        self.assertEqual(list(ledger), [offline.FILENAME])
        return offline.unpack(self.path.read_bytes(), ledger[offline.FILENAME])

    def legacy_pair(self):
        self.publish("html-bundle", b"main")
        other = self.root / "cad2sim_compare.html"
        other.write_bytes(b"compare")
        records = self.ws.load_deliveries()
        records[other.name] = dict(filename=other.name, kind="experiment-compare",
                                   experiment_id="exp-1", audit_status="pass",
                                   sha256=hashlib.sha256(other.read_bytes()).hexdigest())
        self.ws.write_json(self.ws.deliveries_ledger_path, records)
        return other

    def test_multiple_legacy_exchange_layouts_and_changed_staging(self):
        self.publish("html-bundle", b"main")
        records = self.ws.load_deliveries()
        for value in ("a", "b"):
            name = "exchange-1-" + value * 12 + ".html"
            (self.root / name).write_bytes(value.encode())
            records[name] = dict(filename=name, kind="exchange", run_id="exchange-1", audit_status="pass",
                                 sha256=hashlib.sha256(value.encode()).hexdigest())
        self.ws.write_json(self.ws.deliveries_ledger_path, records)
        self.ws.consolidate_deliveries()
        self.publish("exchange", b"live", run_id="exchange-1", layout_digest="c"*12)
        self.assertEqual({e[1] for e in self.pages().values()}, {b"main", b"a", b"b", b"live"})
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.publish("html-bundle", b"changed", expected_sha256="0"*64)
        self.assertEqual(self.path.read_bytes(), original)

    def test_all_outputs_preserved_update_in_place(self):
        self.publish("report-html", b"kpi")
        self.publish("html-bundle", b"MAIN")
        self.publish("openflow3d-html", b"3D", run_id="run-1")
        self.publish("exchange", b"AGV", run_id="exchange-1", layout_digest="a"*12)
        self.publish("experiment-compare", b"compare", experiment_id="exp-1")
        for cid in ("cand-123456789012A", "cand-123456789012B"):
            self.publish("experiment-candidate", cid.encode(), experiment_id="exp-1", candidate_id=cid)
        self.publish("html-bundle", b"new")
        self.publish("experiment-compare", b"other", experiment_id="exp-2")
        self.assertEqual(list(self.root.rglob("*.html")), [self.path])
        pages = self.pages()
        self.assertEqual(len(pages), 8)
        self.assertEqual(pages["html-bundle"][1], b"new")
        self.assertEqual(pages["experiment-compare:exp-1"][1], b"compare")
        self.assertEqual(pages["exchange:exchange-1"][1], b"AGV")
        self.assertEqual(pages["report-html"][1], b"kpi")
        self.assertEqual(pages["openflow3d-html:run-1"][1], b"3D")

    def test_migrate_managed_only_and_repeat(self):
        other = self.legacy_pair()
        notes = self.root / "notes.html"
        notes.write_bytes(b"private")
        duplicate = self.ws.out_dir / self.path.name
        duplicate.write_bytes(self.path.read_bytes())
        hub = Cad2SimHub(self.root)
        cat = ToolCatalog(hub.registry)
        for first in (True, False):
            result = cat.call_tool("migrate_deliverables", {"consolidate_root": True}, {"hub": hub})
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(result["data"]["migrated"], first)
            self.assertEqual(self.pages()["html-bundle"][1], b"main")
        self.assertFalse(duplicate.exists())
        self.assertFalse(other.exists())
        self.assertEqual(notes.read_bytes(), b"private")

    def test_changed_legacy_or_failed_ledger_keeps_all_files(self):
        other = self.legacy_pair()
        ledger = self.ws.deliveries_ledger_path.read_bytes()
        other.write_bytes(b"user")
        with self.assertRaises(DeliveryConflictError):
            self.ws.consolidate_deliveries()
        self.assertEqual(other.read_bytes(), b"user")
        other.write_bytes(b"compare")
        with patch.object(self.ws, "write_json", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.ws.consolidate_deliveries()
        self.assertEqual(self.path.read_bytes(), b"main")
        self.assertEqual(other.read_bytes(), b"compare")
        self.assertEqual(ledger, self.ws.deliveries_ledger_path.read_bytes())
        self.publish("report-html", b"kpi")
        self.assertEqual(len(self.pages()), 3)
        self.assertFalse(other.exists())

    def test_modified_single_page_cannot_disappear_on_other_export(self):
        self.publish("html-bundle", b"main")
        self.path.write_bytes(b"changed")
        for policy in ("overwrite", "backup_and_replace"):
            with self.assertRaises(DeliveryConflictError):
                self.publish("report-html", b"kpi", conflict_policy=policy)
            self.assertEqual(self.path.read_bytes(), b"changed")
        with self.assertRaises(ValueError):
            offline.unpack(b"bad", {"sha256": hashlib.sha256(b"bad").hexdigest(), "pages": {"x": {}}})

    def test_missing_registered_root_refuses_new_publish(self):
        self.publish("html-bundle", b"main")
        self.publish("report-html", b"report")
        ledger = self.ws.deliveries_ledger_path.read_bytes()
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "主交付文件缺失"):
            self.publish("report-html", b"new")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.ws.deliveries_ledger_path.read_bytes(), ledger)

    def test_edited_wrapper_and_damaged_page(self):
        self.publish("html-bundle", b"main")
        self.publish("report-html", b"report")
        self.path.write_bytes(self.path.read_bytes() + b"<!--edited-->")
        with self.assertRaises(DeliveryConflictError):
            self.publish("report-html", b"report2")
        res = self.publish("report-html", b"report2", conflict_policy="backup_and_replace")
        self.assertTrue(Path(res["backup_path"]).read_bytes().endswith(b"<!--edited-->"))
        self.assertEqual(self.pages()["html-bundle"][1], b"main")
        corrupt = self.path.read_bytes().replace(b'"id":"html-bundle"', b'"id":"invalid"')
        self.path.write_bytes(corrupt)
        with self.assertRaises(ValueError):
            self.publish("report-html", b"report3", conflict_policy="overwrite")
        self.assertEqual(self.path.read_bytes(), corrupt)
