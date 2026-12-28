"""Stage A3 Verification Suite: Dual Engines (Native + OpenFlow3D 1.0.0), Events, Independent Checks, and T01-T06."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cad2sim.core import changes, model
from cad2sim.core.project_manager import ProjectManager
from cad2sim.kernel.operations import simulate_rework_loop
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.engines.openflow3d import (
    OpenFlow3DEnginePlugin,
    cad2sim_xy_to_of3d_xz,
    pitch_to_net_spacing_m,
)
from cad2sim.quality.checks import (
    check_change_scope,
    check_order_tail_closure,
    check_replay_consistency,
    check_required_sequence,
    check_rework_limit,
)
from cad2sim.quality.events import (
    extract_events_from_native_trace,
    extract_events_from_openflow3d,
)
from cad2sim.runtime.tools import ToolCatalog, probe_environment
from tests.fixtures.baseline_scenarios import (
    build_two_segment_dxf,
    build_two_segment_project,
    openflow3d_scan_scenario,
    openflow3d_tail_pallet_scenario,
)


class TestStageA3EnginesAndChecks(unittest.TestCase):
    def test_a3_1_dependency_lock_and_capabilities(self):
        repo_root = Path(__file__).resolve().parents[1]
        pkg = json.loads((repo_root / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg.get("dependencies", {}).get("openflow3d"), "1.0.0")

        env = probe_environment()
        self.assertTrue(env["node_available"])
        self.assertTrue(env["openflow3d_installed"])
        self.assertEqual(env["openflow3d_version"], "1.0.0")
        self.assertEqual(env["openflow3d_license"], "Apache-2.0")

        cat = ToolCatalog()
        caps = cat.call_tool("engine_capabilities", {})
        self.assertEqual(caps["status"], "ok")
        by_id = {e["engine_id"]: e for e in caps["data"]["engines"]}
        self.assertIn("engine-native", by_id)
        self.assertIn("engine-openflow3d", by_id)
        self.assertTrue(by_id["engine-native"]["supports"]["tail_pallet_closure"])
        self.assertFalse(by_id["engine-openflow3d"]["supports"]["tail_pallet_closure"])

    def test_a3_3_unit_coordinate_and_spacing_conversions(self):
        # mm -> m, 2D (3000, 4000) -> 3D [3.0, 0.8, -4.0]
        self.assertEqual(cad2sim_xy_to_of3d_xz([3000, 4000], unit_m=0.001, elevation_m=0.8), [3.0, 0.8, -4.0])
        # pitch 0.5m - load length 0.4m -> net gap 0.1m
        self.assertEqual(pitch_to_net_spacing_m(0.5, 0.4), 0.1)

        with tempfile.TemporaryDirectory(prefix="cad2sim_a3_conv_") as tmp:
            proj = build_two_segment_project(Path(tmp) / "p1")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog()
            comp = cat.call_tool("compile_scenario", {"engine_id": "engine-openflow3d"}, {"hub": hub})
            self.assertEqual(comp["status"], "ok")
            compiled = comp["data"]["compiled"]
            self.assertEqual(compiled["conversions"]["net_spacing_m"], 0.1)
            self.assertIn("扫码", compiled["id_map"]["cad2sim_to_of3d"])
            self.assertIn("称重", compiled["id_map"]["cad2sim_to_of3d"])
            self.assertGreaterEqual(len(compiled["semantic_diffs"]), 2)

            # Reversed segment must be refused without auto-snapping
            rev_dxf = build_two_segment_dxf(Path(tmp) / "rev.dxf", reversed_second=True)
            rev_layout = hub.registry.safe_call("cad-dxf", "ingest", rev_dxf)["layout"]
            of3d = OpenFlow3DEnginePlugin()
            with self.assertRaises(Exception):
                of3d.compile_scenario(
                    {
                        "layout": rev_layout,
                        "process": {"rules": {"operations": []}},
                        "params": {"shift_hours": 1.0, "physical": {"conveyor_speed_mps": 1.0, "item_pitch_m": 0.5}, "demand": {"target_pick_boxes": 10}},
                    }
                )

    def test_t01_native_10box_baseline_and_events(self):
        with tempfile.TemporaryDirectory(prefix="cad2sim_t01_") as tmp:
            proj = build_two_segment_project(Path(tmp) / "t01")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog()

            run_res = cat.call_tool("run_simulation", {"engine_id": "engine-native"}, {"hub": hub})
            self.assertEqual(run_res["status"], "ok")
            rid = run_res["run_id"]
            trace = hub.ws.load_run_trace(rid)
            self.assertAlmostEqual(trace["movements"][0][-1], 15.5, places=6)
            self.assertAlmostEqual(trace["duration_s"], 42.5, places=6)

            # Unified event query & load trace
            ev_res = cat.call_tool("get_events", {"run_id": rid, "object_id": "box-1"}, {"hub": hub})
            self.assertEqual(ev_res["status"], "ok")
            tr_res = cat.call_tool("trace_load", {"run_id": rid, "object_id": "box-1"}, {"hub": hub})
            self.assertIn("扫码", tr_res["data"]["visited_resources"])
            self.assertIn("称重", tr_res["data"]["visited_resources"])

            # Independent quality checks: Q04 + Q08
            chk = cat.call_tool(
                "run_checks",
                {
                    "run_id": rid,
                    "required_sequence": ["扫码", "称重"],
                    "replay_consistency": {},
                },
                {"hub": hub},
            )
            self.assertEqual(chk["status"], "ok")
            self.assertEqual(chk["data"]["summary"]["overall_status"], "pass")
            by_cid = {c["check_id"]: c for c in chk["data"]["checks"]}
            self.assertEqual(by_cid["Q04.required_sequence"]["status"], "pass")
            self.assertEqual(by_cid["Q08.replay_consistency"]["status"], "pass")

    def test_t02_constrained_edit_restore_and_missing_weigh_rejection(self):
        with tempfile.TemporaryDirectory(prefix="cad2sim_t02_") as tmp:
            proj = build_two_segment_project(Path(tmp) / "t02")
            hub = Cad2SimHub(proj)
            cat = ToolCatalog()
            rev0 = model.saved_design(hub.ws)["revision"]
            t0 = hub.simulate()
            self.assertAlmostEqual(t0["duration_s"], 42.5, places=6)

            # Edit only 1 parameter: scan 2s -> 4s
            prop = cat.call_tool(
                "change_propose",
                {
                    "project_id": proj.name,
                    "base_revision": rev0,
                    "request_id": "req-t02-scan4",
                    "allowed_changes": ["operation:扫码.seconds"],
                    "changes": [
                        {
                            "op": "set",
                            "target": "operation:扫码",
                            "field": "seconds",
                            "old": 2.0,
                            "value": 4.0,
                            "unit": "s",
                        }
                    ],
                },
                {"hub": hub},
            )
            self.assertEqual(prop["status"], "ok", prop)
            self.assertEqual(len(prop["data"]["diff"]), 1)
            conf = cat.call_tool("confirm_change", {"draft_id": prop["data"]["draft_id"]}, {"hub": hub})
            self.assertEqual(conf["status"], "ok")

            t1 = hub.simulate()
            self.assertAlmostEqual(t1["duration_s"], 44.5, places=6)
            ev1 = extract_events_from_native_trace(t1)["events"]
            self.assertEqual(check_required_sequence(ev1, ["扫码", "称重"])["status"], "pass")

            # Restore rev0 -> back to 42.5s
            rest = cat.call_tool("restore_revision", {"target_revision": rev0, "request_id": "req-t02-restore"}, {"hub": hub})
            self.assertEqual(rest["status"], "ok")
            t2 = hub.simulate()
            self.assertAlmostEqual(t2["duration_s"], 42.5, places=6)

            # Missing weigher yields 31.0s and MUST be rejected by Q04.required_sequence
            bad_proj = build_two_segment_project(Path(tmp) / "t02_bad", scan_seconds=4.0, include_weigh=False)
            bad_hub = Cad2SimHub(bad_proj)
            t_bad = bad_hub.simulate()
            self.assertAlmostEqual(t_bad["duration_s"], 31.0, places=6)
            ev_bad = extract_events_from_native_trace(t_bad)["events"]
            q04 = check_required_sequence(ev_bad, ["扫码", "称重"])
            self.assertEqual(q04["status"], "fail")
            self.assertEqual(q04["violation_count"], 10)

    def test_t03_openflow3d_real_run_diff_and_independent_audit(self):
        of3d = OpenFlow3DEnginePlugin()
        sc_base = openflow3d_scan_scenario(scan_seconds=2.0, include_weigh=True)
        sc_good = openflow3d_scan_scenario(scan_seconds=4.0, include_weigh=True)
        sc_bad = openflow3d_scan_scenario(scan_seconds=4.0, include_weigh=False)

        # Normal change: 1 field changed, Q07 pass, Q04 pass
        q07_good = check_change_scope(sc_base, sc_good, ["nodes.scan.processTime"])
        self.assertEqual(q07_good["status"], "pass")
        self.assertEqual(q07_good["actual"]["total_changes"], 1)

        r_good = of3d.run_raw_scenario(sc_good, seed=1)
        self.assertEqual(r_good["status"], "ok")
        self.assertEqual(r_good["kpis"].get("已交接箱数"), 10)
        ev_good = extract_events_from_openflow3d(r_good)["events"]
        q04_good = check_required_sequence(ev_good, ["scan", "weigh"], expected_loads=10)
        self.assertEqual(q04_good["status"], "pass")

        # Fault variant: 3 changes total (2 out of scope), native OpenFlow3D check passes,
        # but independent Q04 + Q07 catch 10 loads missing weigh + 2 out-of-scope edits!
        r_bad = of3d.run_raw_scenario(sc_bad, seed=1)
        self.assertEqual(r_bad["status"], "ok")
        self.assertEqual(r_bad["openflow_check"]["status"], "pass")
        ev_bad = extract_events_from_openflow3d(r_bad)["events"]
        q04_bad = check_required_sequence(ev_bad, ["scan", "weigh"], expected_loads=10)
        self.assertEqual(q04_bad["status"], "fail")
        self.assertEqual(q04_bad["violation_count"], 10)

        q07_bad = check_change_scope(sc_base, sc_bad, ["nodes.scan.processTime"])
        self.assertEqual(q07_bad["status"], "fail")
        self.assertEqual(q07_bad["actual"]["total_changes"], 3)
        self.assertEqual(q07_bad["violation_count"], 2)

    def test_t04_tail_pallet_closure_12_vs_10_boxes(self):
        of3d = OpenFlow3DEnginePlugin()
        # 12 boxes @ 6/pallet -> 2 full pallets, 0 stranded -> pass
        r12 = of3d.run_raw_scenario(openflow3d_tail_pallet_scenario(limit=12), seed=1)
        self.assertEqual(r12["status"], "ok")
        self.assertEqual(r12["kpis"]["DeliveredPallets"], 2)
        self.assertEqual(r12["conservation"]["inSystem"], 0)
        q06_12 = check_order_tail_closure(
            order_boxes=12,
            boxes_per_pallet=6,
            delivered_pallets=int(r12["kpis"]["DeliveredPallets"]),
            stranded_cases=int(r12["conservation"]["inSystem"]),
        )
        self.assertEqual(q06_12["status"], "pass")

        # 10 boxes @ 6/pallet -> OpenFlow3D native leaves 4 cases stranded in system!
        r10 = of3d.run_raw_scenario(openflow3d_tail_pallet_scenario(limit=10), seed=1)
        self.assertEqual(r10["status"], "ok")
        self.assertEqual(r10["openflow_check"]["status"], "pass")
        self.assertEqual(r10["kpis"]["DeliveredPallets"], 1)
        self.assertEqual(r10["conservation"]["inSystem"], 4)
        q06_10_fail = check_order_tail_closure(
            order_boxes=10,
            boxes_per_pallet=6,
            delivered_pallets=int(r10["kpis"]["DeliveredPallets"]),
            stranded_cases=int(r10["conservation"]["inSystem"]),
        )
        self.assertEqual(q06_10_fail["status"], "fail")
        self.assertEqual(q06_10_fail["first_violation"]["stranded_cases"], 4)

        # Compliant tail-closure implementation (1 full + 1 tail = 2 pallets, 0 stranded) -> pass
        q06_10_ok = check_order_tail_closure(
            order_boxes=10,
            boxes_per_pallet=6,
            delivered_pallets=2,
            stranded_cases=0,
        )
        self.assertEqual(q06_10_ok["status"], "pass")

    def test_t05_rework_missing_spec_and_bounded_reject_exit(self):
        cat = ToolCatalog()
        # Missing route / reject_exit / fail_rule -> must enter needs_input
        incomplete = cat.call_tool(
            "validate_rework_rule",
            {"spec": {"trigger_station": "称重", "max_rework": 2}},
            {},
        )
        self.assertEqual(incomplete["status"], "needs_input")
        self.assertGreaterEqual(len(incomplete["data"]["missing"]), 3)

        # Complete spec with deterministic failures:
        # box-1: passes 1st time; box-2: fails 2 times then passes; box-3: fails 3 times -> reject_chute
        sim_rw = simulate_rework_loop(
            boxes=3,
            max_rework=2,
            reject_exit="reject_chute",
            fail_sequence={
                "box-1": [False],
                "box-2": [True, True, False],
                "box-3": [True, True, True],
            },
        )
        self.assertEqual(sim_rw["delivered"], 2)
        self.assertEqual(sim_rw["rejected"], 1)
        self.assertEqual(sim_rw["total_reworks"], 4)  # 2 for box-2, 2 for box-3 before reject

        q04_rw = check_rework_limit(sim_rw["events"], max_rework=2, reject_exit="reject_chute")
        self.assertEqual(q04_rw["status"], "pass")

    def test_t06_rename_idempotency_stale_confirm_old_delivery_and_offline_html(self):
        with tempfile.TemporaryDirectory(prefix="cad2sim_t06_") as tmp:
            pm = ProjectManager(Path(tmp))
            proj = pm.create_project("初始名", project_id="t06-proj")
            hub = pm.get_hub("t06-proj")
            build_two_segment_project(hub.ws.root)
            cat = ToolCatalog()

            # 1) Add question, rename project -> question persists
            changes.add_question(hub.ws, question_id="q-t06", target_id="order-1", prompt="确认尾托策略")
            pm.rename_project("t06-proj", "重命名工程")
            self.assertEqual(len(changes.list_questions(hub.ws, only_open=True)), 1)

            # 2) Deliver before any run must fail (no silent simulate)
            no_run = cat.call_tool("deliver_run", {"output_format": "web-25d"}, {"hub": hub})
            self.assertEqual(no_run["status"], "failed")

            for engine in ("engine-native", "engine-openflow3d"):
                self.assertNotEqual(cat.call_tool("run_simulation", {"engine_id": engine, "trial": True},
                                                  {"hub": hub})["status"], "ok")
            changes.resolve_question(hub.ws, question_id="q-t06", answer="该输送例不涉及尾托")
            # 3) Run rev0 on both native and OpenFlow3D
            rev0 = model.saved_design(hub.ws)["revision"]
            r_native_v0 = cat.call_tool("run_simulation", {"engine_id": "engine-native"}, {"hub": hub})
            self.assertEqual(r_native_v0["status"], "ok")
            rid_v0 = r_native_v0["run_id"]

            r_of3d = cat.call_tool("run_simulation", {"engine_id": "engine-openflow3d", "seed": 1}, {"hub": hub})
            self.assertEqual(r_of3d["status"], "ok")
            rid_of3d = r_of3d["run_id"]

            # Export offline 3D HTML from OpenFlow3D run and check zero external CDN script tags
            html_res = cat.call_tool(
                "deliver_run",
                {"run_id": rid_of3d, "output_format": "openflow3d-html"},
                {"hub": hub},
            )
            self.assertEqual(html_res["status"], "ok")
            html_path = Path(html_res["data"]["output_path"])
            self.assertTrue(html_path.is_file())
            html_text = html_path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn('<script src="http', html_text.lower())

            # 4) Trial run must NOT pollute persisted runs list
            runs_before = len(hub.ws.list_runs())
            trial = cat.call_tool("run_simulation", {"engine_id": "engine-native", "trial": True}, {"hub": hub})
            self.assertEqual(trial["status"], "ok")
            self.assertTrue(trial["data"]["trial"])
            self.assertEqual(len(hub.ws.list_runs()), runs_before)

            # 5) Duplicate request_id is idempotent; stale confirm is rejected
            req_payload = {
                "project_id": "t06-proj",
                "base_revision": rev0,
                "request_id": "req-t06-idemp",
                "allowed_changes": ["operation:扫码.seconds"],
                "changes": [{"op": "set", "target": "operation:扫码", "field": "seconds", "old": 2.0, "value": 3.0, "unit": "s"}],
            }
            p1 = cat.call_tool("change_propose", req_payload, {"hub": hub})
            p2 = cat.call_tool("change_propose", req_payload, {"hub": hub})
            self.assertEqual(p1["data"]["draft_id"], p2["data"]["draft_id"])

            stale_payload = dict(req_payload, request_id="req-t06-stale")
            p_stale = cat.call_tool("change_propose", stale_payload, {"hub": hub})
            c1 = cat.call_tool("confirm_change", {"draft_id": p1["data"]["draft_id"]}, {"hub": hub})
            self.assertEqual(c1["status"], "ok")
            c_stale = cat.call_tool("confirm_change", {"draft_id": p_stale["data"]["draft_id"]}, {"hub": hub})
            self.assertEqual(c_stale["status"], "conflict")

            # 6) Old run_id remains deliverable even after revision advanced
            old_deliv = cat.call_tool("deliver_run", {"run_id": rid_v0, "output_format": "web-25d"}, {"hub": hub})
            self.assertEqual(old_deliv["status"], "ok")


if __name__ == "__main__":
    unittest.main()
