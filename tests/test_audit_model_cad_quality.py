import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cad2sim.core import changes, model
from cad2sim.core.diff import diff_layouts
from cad2sim.core.process_templates import normalize_patch_value
from cad2sim.core.spatial import query_region
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.inputs.cad_dxf import normalize_cad_text
from cad2sim.quality.checks import check_change_scope, check_time_and_resource, check_rework_limit
from cad2sim.quality.events import extract_events_from_native_trace, explain_wait, get_events
from tests.fixtures.baseline_scenarios import build_two_segment_project


class AuditModelCadQuality(unittest.TestCase):
    def test_overlay_preview_limits_and_process_words(self):
        from cad2sim.quality.cad_overlay import _covered
        from cad2sim.core.spatial import inspect_drawing
        from cad2sim.core.design import extract, extract_rules

        self.assertFalse(_covered((0, 0), (0, 0), [((0, 0), (10, 0))]))
        self.assertTrue(_covered((0, 0), (5, 0), [((0, 0), (10, 0))]))
        self.assertNotIn("physical", extract("尾托每托20箱"))
        self.assertEqual(extract("来料每托40箱，尾托每托20箱")["physical"]["source_pallet_boxes"], 40)
        self.assertEqual(extract_rules("第2段末端 QC-Test 耗时 3 秒")["operations"][0]["name"], "QC-Test")
        line = dict(type="LINE", points=[[0, 0], [5, 0]])
        with self.assertRaises(ValueError):
            inspect_drawing({"entities": [line]}, layers=[])
        self.assertIn("<polyline", inspect_drawing({"entities": [line]})["svg"])
        big = inspect_drawing({"entities": [line] * 10001})
        self.assertEqual((big["svg_truncated"], big["svg"], big["count"]), (True, "", 10001))

    def test_event_totals_preserve_filter_and_issue_shape(self):
        from cad2sim.quality.events import get_events_page, inspect_issue

        items = [{"action": str(i % 2), "time_s": i} for i in range(15)]
        page = get_events_page(items, action="1", offset=3, limit=2)
        self.assertEqual(page["total_matched"], 7)
        self.assertEqual(page["next_offset"], 5)
        self.assertEqual(page["events"], [items[7], items[9]])
        self.assertFalse(get_events_page(items, action="1", offset=7)["truncated"])
        with self.assertRaises(ValueError):
            inspect_issue([], {"checks": []}, window_s=-1)
        self.assertEqual(set(inspect_issue([], {"checks": []})),
                         set(inspect_issue([], {"checks": [{"status": "fail"}]})))

    def test_units_regions_and_directions(self):
        def layout(scale):
            return dict(unit_m=1 / scale, stations=[dict(id="s", x=scale, y=0)],
                        conveyors=[dict(id="m", start=[0, 0], end=[2*scale, 0])],
                        zones=[dict(id="z", x_min=0, x_max=scale, y_min=0, y_max=scale)],
                        road_network=dict(edges=[{"from": "a", "to": "b", "bidirectional": True}]))
        a, b = layout(1000), layout(1)
        self.assertFalse(any(diff_layouts(a, b)["summary"].values()))
        b["road_network"]["edges"][0]["bidirectional"] = False
        b["zones"][0]["x_max"] += 1
        report = diff_layouts(a, b)["summary"]
        self.assertEqual((report["zones_changed"], report["road_edges_removed"]), (1, 1))
        region = query_region(b, [0.9, -0.2, 1.1, 0.2])
        self.assertEqual(len(region["zones"]), 1)
        self.assertEqual(len(region["conveyors"]), 1)
        self.assertEqual(normalize_cad_text(r"\pxi-2;输送"), "输送")

    def test_draft_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_two_segment_project(Path(td) / "p"))
            saved = model.saved_design(hub.ws)
            cad = hub.ws.read_ir("cad")
            hub.propose(dict(params={"physical": {"conveyor_speed_mps": 1.5}}))
            draft = hub.propose(dict(params={"physical": {"item_pitch_m": 0.55}}))
            self.assertEqual(draft["design"]["params"]["physical"]["conveyor_speed_mps"], 1.5)
            self.assertEqual(cad, hub.ws.read_ir("cad"))
            original_draft = hub.ws.read_ir("draft")
            with patch.object(hub, "ingest_all", side_effect=ValueError("rebuild")):
                with self.assertRaisesRegex(ValueError, "rebuild"):
                    hub.confirm(draft["revision"])
            self.assertEqual(model.saved_design(hub.ws), saved)
            self.assertEqual(hub.ws.read_ir("draft"), original_draft)
            self.assertIsNone(hub.ws.load_revision_snapshot(draft["revision"]))
            with self.assertRaises(ValueError):
                changes.upsert_requirement(hub.ws, dict(status="implemented", target_field="x",
                                                        expected=True, check_method="undefined"))

    def test_checkpoint_transient_and_permanent_write_lock(self):
        import os
        from cad2sim.core.workspace import ProjectWorkspace

        with tempfile.TemporaryDirectory() as td:
            ws = ProjectWorkspace(Path(td))
            path = ws.root / "checkpoints" / "state.json"
            ws.write_json(path, {"version": 1})
            denied = PermissionError("file in use")
            denied.winerror = 5
            replace = os.replace
            attempts = []

            def transient(src, dst):
                attempts.append(ws.read_json(dst))
                if len(attempts) == 1:
                    raise denied
                replace(src, dst)

            with patch("cad2sim.core.workspace.os.replace", transient):
                ws.write_json(path, {"version": 2})
            self.assertEqual(attempts, [{"version": 1}] * 2)
            with patch("cad2sim.core.workspace.os.replace", side_effect=denied) as locked:
                with self.assertRaises(PermissionError):
                    ws.write_json(path, {"version": 3})
                self.assertEqual(locked.call_count, 4)
            self.assertEqual(ws.read_json(path), {"version": 2})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_old_diff_base_confirmation_and_restore_still_validate_primary_sources(self):
        from cad2sim.plugins.inputs.cad_dxf import source_hash

        for include_name in (False, True):
            with self.subTest(include_name=include_name), tempfile.TemporaryDirectory() as td:
                hub = Cad2SimHub(build_two_segment_project(Path(td) / "old"))
                ws = hub.ws
                saved = model.saved_design(ws)
                manifest = ws.load_manifest()
                manifest["sources"].append(dict(path="sources/comparison.dxf", role="diff_base", plugin="cad-dxf"))
                ws.save_manifest(manifest)
                if not include_name:
                    manifest.pop("name", None)
                manifest.pop("reviewed_source", None)
                primary = list(model.sources(ws))
                old = model.digest([manifest, [(e["path"], source_hash(path)) for e, path in primary]])
                saved.update(source=old, content_key=model.digest([old, saved["design"], saved["revision"]]))
                ws.write_json(ws.root / "design.json", saved)
                ws.write_json(ws.revisions_dir / "legacy.json", dict(saved, revision="legacy"))
                self.assertTrue(model.reviewed(ws))
                self.assertEqual(changes.restore_revision(hub, "legacy")["status"], "ok")
                self.assertTrue(hub.verify()["ok"])
                source = primary[0][1]
                source.write_bytes(source.read_bytes() + b"changed")
                self.assertFalse(model.reviewed(ws))
                self.assertEqual(changes.restore_revision(hub, "legacy")["status"], "conflict")

    def test_profile_restore_and_lock_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_two_segment_project(Path(td) / "p"))
            ws = hub.ws
            revision = model.saved_design(ws)["revision"]
            ws.lock_path.write_text("99999999:0")
            with ws.write_lock():
                with self.assertRaises(TimeoutError):
                    with ws.write_lock(timeout_s=0):
                        self.fail("lock contention ignored")
            ws.save_profile("extra", {"physical": {"item_pitch_m": .5}})
            original = ws.load_manifest()
            ws.save_manifest(dict(original, active_profile="extra", plugins={"settings": {"x": 1}}))
            rows = [{"req_id":"tplq-q", "template_generated":True, "status":"pending_confirmation"},
                    {"req_id":"manual", "status":"excluded"}]
            ws.write_json(ws.history_dir / "requirements.json", rows)
            with patch.object(hub, "ingest_all", side_effect=ValueError("rebuild")):
                with self.assertRaisesRegex(ValueError, "rebuild"):
                    changes.restore_revision(hub, revision)
            self.assertEqual(ws.load_manifest()["active_profile"], "extra")
            self.assertEqual(changes.list_requirements(ws), rows)
            self.assertEqual(changes.restore_revision(hub, revision, "revert")["status"], "ok")
            self.assertEqual(ws.load_manifest(), original)
            self.assertEqual(changes.list_requirements(ws), rows[1:])
            self.assertTrue(changes.restore_revision(hub, revision, "revert")["data"]["idempotent_replay"])
            ws.save_profile("baseline", {"physical": {"conveyor_speed_mps": .75}})
            self.assertEqual(ws.resolve_params("extra")["physical"]["conveyor_speed_mps"], .75)
            self.assertEqual(changes.restore_revision(hub, revision)["status"], "conflict")

    def test_units_and_missing_evidence(self):
        self.assertAlmostEqual(normalize_patch_value("params.rework.defect_rate", .02, "ratio"), .02)
        with self.assertRaises(ValueError):
            normalize_patch_value("params.rework.defect_rate", 2, "ratio")
        self.assertEqual(check_rework_limit([{"action": "exit"}], max_rework=1, reject_exit="x")["status"], "unverified")
        self.assertEqual(check_rework_limit([{"action": "rework", "object_id": "b"}] * 2,
                                           max_rework=1, reject_exit="x")["status"], "fail")
        self.assertEqual(check_time_and_resource([{}])["status"], "fail")
        self.assertEqual(check_change_scope({"nodes": [], "seed": 1}, {"nodes": [], "seed": 2}, [])["status"], "fail")

    def test_wait_and_paging(self):
        trip = dict(start=3, request=1, pickup=5, end=7, mission="supply")
        events = extract_events_from_native_trace(dict(mode="agv", vehicles=[dict(id="v", trips=[trip])]))["events"]
        self.assertTrue(explain_wait(events, "v", t_s=2, window_s=0)["evidence_backed"])
        self.assertFalse(explain_wait(events, "v", t_s=5, window_s=0)["evidence_backed"])
        self.assertEqual(get_events(events, offset=1, limit=2), events[1:3])
        with self.assertRaises(ValueError):
            get_events(events, t_min=4, t_max=1)
