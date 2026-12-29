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
