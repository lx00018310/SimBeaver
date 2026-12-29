"""Deterministic parity regression snapshot for PLAN-6 Track B dual_line refactoring."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from cad2sim.core.project_manager import Cad2SimHub
from tests.fixtures.baseline_scenarios import build_synthetic_dual_line_shipping_project


def _canonical_hash(obj) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _capture_snapshot(*, wip_slots: int, batch_count: int, seed: int) -> dict:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "proj"
        build_synthetic_dual_line_shipping_project(
            root, wip_slots=wip_slots, batch_count=batch_count, confirm=True
        )
        hub = Cad2SimHub(root)
        res = hub.simulate(overrides={"seed": seed})
        return {
            "duration_s": res["duration_s"],
            "kpi_count": len(res["kpis"]),
            "kpis_hash": _canonical_hash(res["kpis"]),
            "dispatch_hash": _canonical_hash(res["dispatch"]),
            "movements_hash": _canonical_hash(res["movements"]),
            "vehicles_hash": _canonical_hash(res["vehicles"]),
            "item_traces_hash": _canonical_hash(res["item_traces"]),
            "hook_stats_hash": _canonical_hash(res["hook_stats"]),
            "conveyor_capacities_hash": _canonical_hash(res["conveyor_capacities"]),
            "movement_count": len(res["movements"]),
            "vehicle_count": len(res["vehicles"]),
        }


# P1-23: earlier arrivals can use free port intervals. Queue time is excluded from docking.
FROZEN_BASELINE = {
    "case_main": {
        "duration_s": 665.0112525745365,
        "kpi_count": 14,
        "kpis_hash": "23295dbf5bfdb8689c95b510c3568e24f0f278124b7e3d559d6e6875726c8c73",
        "dispatch_hash": "8b8533aba21d0a2e3cef0588a5c466c1882e9fd9946978776b85e5f39b97674d",
        "movements_hash": "07b33eaf206653d9039b25a19089c284fe577de29bb6fb24503d252fe9065c3e",
        "vehicles_hash": "10727e2b955cff5875bd75b4d812b240891e058b27fe650ea4704026298f2f1d",
        "item_traces_hash": "f83be447136784ae0b715365f6465d256a61455d8e032b08bc1a4a46b4321ec8",
        "hook_stats_hash": "aa5857df91de92bf941a824b4dad02322dbdd90efb0551a52bc4579d71a989a3",
        "conveyor_capacities_hash": "ed15ea929c7939d1286198e03aee1fcecb55909befc0f1e611d9e7b53c2b8f15",
        "movement_count": 120,
        "vehicle_count": 5,
    },
    "case_wip1": {
        "duration_s": 685.5949943000794,
        "kpi_count": 14,
        "kpis_hash": "2c65c0bbf11f70d1b4802d9a4e69dd637da607e944dc8bd099e8f33d96a1a92a",
        "dispatch_hash": "807fbe8d297da7a925661d95eae6c7bb3ede20c3731b84796e83b4830136837a",
        "movements_hash": "3fd417b2899121571ada3a14b99421c712da6a9851b75c8c0720464817758a7d",
        "vehicles_hash": "fca5e174afe007f7083ba75148e2fd13d626c1ddcd835377a5023c666e42fdb5",
        "item_traces_hash": "b1b0a93f4b787ce59e440fd06d6b1c97995f2f0d505d523c7289cdaeb95390f6",
        "hook_stats_hash": "cec1cd03368b71875d26017ef6af5bcf52cf29c5afb7c3ca693a7871d04f3728",
        "conveyor_capacities_hash": "ed15ea929c7939d1286198e03aee1fcecb55909befc0f1e611d9e7b53c2b8f15",
        "movement_count": 120,
        "vehicle_count": 5,
    },
}


class TestDualLineRefactorParity(unittest.TestCase):
    def test_public_imports_backward_compatible(self):
        from cad2sim.kernel.dual_line import (
            AGVFleet,
            AGVUnit,
            Assignment,
            BeltLeg,
            BufferedCarton,
            Carton,
            CartonBuffer,
            Clock,
            Conveyor,
            DispatchEntry,
            Lane,
            LineSimulation,
            ORDER_ALGORITHMS,
            Order,
            Pallet,
            Robot,
            Station,
            WipEntry,
            branch_length_m,
            conveyor_capacities,
            main_path,
            path_length,
            staging_path,
        )

        self.assertTrue(callable(staging_path))
        self.assertTrue(callable(main_path))
        self.assertTrue(callable(branch_length_m))
        self.assertTrue(callable(conveyor_capacities))
        self.assertTrue(callable(path_length))
        self.assertIsNotNone(LineSimulation)
        self.assertIsNotNone(AGVFleet)
        self.assertIsNotNone(ORDER_ALGORITHMS)

    def test_main_dual_line_shipping_parity_and_determinism(self):
        s1 = _capture_snapshot(wip_slots=2, batch_count=2, seed=1)
        s2 = _capture_snapshot(wip_slots=2, batch_count=2, seed=1)
        self.assertEqual(s1, s2, "Simulation must be 100% deterministic across repeated runs")
        self.assertEqual(s1, FROZEN_BASELINE["case_main"])

    def test_direct_only_batch_keeps_shipping_timeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "p"
            build_synthetic_dual_line_shipping_project(root, batch_count=8, confirm=True)
            hub = Cad2SimHub(root)
            process = hub.ws.read_ir("process")
            process["rules"]["batch"] = 1
            trace, _ = hub.evaluate_bundle(
                layout=hub.ws.read_ir("layout"), process=process, params=hub.ws.resolve_params("baseline"),
                geometry_check=None, ledger=hub.ledger(), strategy_id=hub.ws.load_manifest()["strategy"],
            )
            self.assertEqual(trace["kpis"]["target_boxes"], 0)
            self.assertEqual(trace["dispatch"]["shipping"]["direct_boxes"], 80)
            self.assertEqual(trace["duration_s"], trace["dispatch"]["shipping"]["completed_s"])

    def test_first_batch_is_included_in_hook_stats(self):
        from unittest.mock import patch
        from cad2sim.kernel import dispatch

        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(Path(td) / "p", wip_slots=2))
            with patch.object(dispatch, "prepare", wraps=dispatch.prepare) as prepare:
                trace = hub.simulate()
                self.assertLessEqual(prepare.call_count, 3)
            for name in ("admission", "palletizer"):
                hook = trace["hook_stats"]["hooks"][name]
                self.assertEqual(hook["samples"][0]["reason"], "initial_palletizing_plan")
                self.assertEqual(hook["samples"][0]["time_s"], 0)
                self.assertEqual(hook["changed_decisions"], 0)
                self.assertEqual(trace["dispatch"]["hook_stats"]["hooks"][name], hook)

    def test_tight_wip_slot_parity(self):
        s = _capture_snapshot(wip_slots=1, batch_count=1, seed=7)
        self.assertEqual(s, FROZEN_BASELINE["case_wip1"])


if __name__ == "__main__":
    unittest.main()
