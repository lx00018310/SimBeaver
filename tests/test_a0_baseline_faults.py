"""A0 baseline & fault-reproduction suite.

Runs strictly inside isolated TemporaryDirectories with customer-free synthetic fixtures.
Documents reproducible baseline behaviors and known failure modes prior to A2-A4 fixes.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core.diff import diff_layouts
from cad2sim.core.project_manager import ProjectManager
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import (
    build_conflicting_paths_dxf,
    build_two_segment_dxf,
    build_two_segment_project,
    evaluate_required_sequence,
    evaluate_tail_pallet_closure,
    openflow3d_scan_scenario,
    openflow3d_tail_pallet_scenario,
)


class TestA0BaselineAndFaults(unittest.TestCase):
    def test_a0_t01_baseline_two_segment_scan_weigh(self) -> None:
        """T01 baseline: 10m, 1m/s, 0.5m pitch, 2s dual-slot scan, 3s single-slot weigh -> 15.5s / 42.5s."""
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "t01-baseline")
            hub = Cad2SimHub(proj)
            trace = hub.simulate("baseline", "fifo-default")
            self.assertTrue(trace["kpis"]["conservation_ok"])
            self.assertEqual(trace["kpis"]["delivered_boxes"], 10)
            # First box: 0.5s release + 5s belt1 + 2s scan + 5s belt2 + 3s weigh = 15.5s
            # 10th box finishes at 42.5s
            self.assertAlmostEqual(trace["duration_s"], 42.5, places=2)
            self.assertAlmostEqual(trace["movements"][0][-1], 15.5, places=2)

    def test_a0_fault_engine_passes_while_missing_weigher(self) -> None:
        """Reproduce 'engine passes, business fails': dropping weigher passes physics & conservation."""
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(
                Path(tmp) / "missing-weigh", scan_seconds=4.0, include_weigh=False
            )
            hub = Cad2SimHub(proj)
            ver = hub.verify("baseline")
            self.assertTrue(ver["ok"])
            trace = hub.simulate("baseline", "fifo-default")
            self.assertTrue(trace["kpis"]["conservation_ok"])
            # Without weigher, duration drops to 31.0s instead of 44.5s
            self.assertAlmostEqual(trace["duration_s"], 31.0, places=2)
            # Independent sequence check catches the missing weigher
            observed_ops = [op["name"] for op in hub.ws.read_ir("process")["rules"]["operations"]]
            per_load = {f"box-{i}": [*observed_ops, "sink"] for i in range(1, 11)}
            audit = evaluate_required_sequence(per_load, ["扫码", "称重", "sink"])
            self.assertEqual(audit["status"], "fail")
            self.assertEqual(audit["violation_count"], 10)
            self.assertEqual(audit["first_violation"]["missing_steps"], ["称重"])

    def test_a0_fault_array_replacement_drops_weigher(self) -> None:
        """Reproduce baseline model.stage defect: editing rules.operations array replaces whole list."""
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "array-replace")
            hub = Cad2SimHub(proj)
            draft = hub.propose(
                {
                    "rules": {
                        "operations": [
                            {"name": "扫码", "after": 1, "seconds": 4.0, "parallel": 2}
                        ]
                    }
                }
            )
            ops = draft["summary"]["rules"]["operations"]
            # In baseline 07dc225, deep_merge replaces list arrays wholesale -> weigher silently vanishes
            self.assertEqual([o["name"] for o in ops], ["扫码"])

    def test_a0_fault_equal_length_reversal_missed_by_diff(self) -> None:
        """Fixed in A4.3: reversing a 5m conveyor is now detected as reversed & changed."""
        with TemporaryDirectory() as tmp:
            d1 = build_two_segment_dxf(Path(tmp) / "v1.dxf", reversed_second=False)
            d2 = build_two_segment_dxf(Path(tmp) / "v2.dxf", reversed_second=True)
            from cad2sim.runtime.registry import create_default_registry

            reg = create_default_registry()
            l1 = reg.safe_call("cad-dxf", "ingest", d1)["layout"]
            l2 = reg.safe_call("cad-dxf", "ingest", d2)["layout"]
            diff = diff_layouts(l1, l2, item_pitch_m=0.5)
            self.assertGreaterEqual(diff["summary"]["conveyors_changed"], 1)
            self.assertGreaterEqual(diff["summary"].get("conveyors_reversed", 0), 1)

    def test_a0_fault_openflow_fixtures_and_tail_pallet_check(self) -> None:
        """Verify customer-free OpenFlow3D 1.0.0 fixtures & independent tail-pallet audit."""
        scan2 = openflow3d_scan_scenario(scan_seconds=2.0, include_weigh=True)
        missing = openflow3d_scan_scenario(scan_seconds=4.0, include_weigh=False)
        self.assertEqual([n["id"] for n in scan2["nodes"]], ["conveyor-2F-in", "belt1", "scan", "belt2", "weigh", "sink"])
        self.assertNotIn("weigh", [n["id"] for n in missing["nodes"]])

        pal10 = openflow3d_tail_pallet_scenario(limit=10)
        pal12 = openflow3d_tail_pallet_scenario(limit=12)
        self.assertEqual(pal10["nodes"][0]["limit"], 10)
        self.assertEqual(pal12["nodes"][0]["limit"], 12)

        # Native OpenFlow3D delivers 2 full pallets for 12 boxes (pass),
        # but only 1 full pallet + 4 stranded cases for 10 boxes (business fail).
        r12 = evaluate_tail_pallet_closure(
            order_boxes=12, pallet_capacity=6, delivered_pallets=2, remaining_cases_in_system=0
        )
        r10 = evaluate_tail_pallet_closure(
            order_boxes=10, pallet_capacity=6, delivered_pallets=1, remaining_cases_in_system=4
        )
        self.assertEqual(r12["status"], "pass")
        self.assertEqual(r10["status"], "fail")
        self.assertEqual(r10["expected_total_pallets"], 2)

    def test_a0_conflicting_paths_fixture_builds_cleanly(self) -> None:
        """Verify conflicting 2-branch DXF fixture parses cleanly in isolation."""
        with TemporaryDirectory() as tmp:
            dxf = build_conflicting_paths_dxf(Path(tmp) / "branches.dxf")
            from cad2sim.runtime.registry import create_default_registry

            reg = create_default_registry()
            parsed = reg.safe_call("cad-dxf", "ingest", dxf)
            self.assertEqual(len(parsed["layout"]["conveyors"]), 3)

    def test_a0_fault_empty_workspace_auto_creates_default_project(self) -> None:
        """Fixed in A2.7: empty directory stays zero-project and never auto-creates default-project."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty-ws"
            root.mkdir()
            pm = ProjectManager(root)
            self.assertEqual(pm.list_projects(), [])
            res = ToolCatalog().call_tool("list_projects", {}, {"pm": pm})
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["data"]["projects"], [])
            self.assertFalse((root / "default-project").exists())

    def test_a0_fault_deliver_silently_simulates_without_trace(self) -> None:
        """Fixed in A2: exporting without an existing trace refuses to silently run simulate()."""
        with TemporaryDirectory() as tmp:
            proj = build_two_segment_project(Path(tmp) / "no-trace-export")
            hub = Cad2SimHub(proj)
            self.assertIsNone(hub.last_run())
            with self.assertRaises(ValueError):
                hub.deliver("html-bundle", "baseline")
            self.assertIsNone(hub.last_run())


if __name__ == "__main__":
    unittest.main()
