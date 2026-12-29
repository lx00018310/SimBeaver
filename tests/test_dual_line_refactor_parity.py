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


# Frozen baseline captured before dual_line.py package refactoring (commit f9e5d3b / a4ed6b7)
FROZEN_BASELINE = {
    "case_main": {
        "duration_s": 693.7451077777987,
        "kpi_count": 14,
        "kpis_hash": "10c03f0c02ebf8bf05ef67bde7de9cf1356dfdd8fae4c17b6716eda10d2b8128",
        "dispatch_hash": "7a6a47905c14b7a9b2301e01a2d51f6f2e201338d134b1121cfb677292781f05",
        "movements_hash": "5e7c48965c14dfe2b8a48369343c5039e158e18974f748ead30050c5daf2165d",
        "vehicles_hash": "dd60f4113100cd00f9744145324d414b5ba08da5be9df8031efc57bea8bb74d8",
        "item_traces_hash": "21c01f5d77adf0b75ee2b0bb99aed60cd523ded4deaa9828c931ae17b6be303c",
        "hook_stats_hash": "8b3993c5b340a5b42aa0852787bab79f98aa8d3aa251b9d704e69745d40694d4",
        "conveyor_capacities_hash": "ed15ea929c7939d1286198e03aee1fcecb55909befc0f1e611d9e7b53c2b8f15",
        "movement_count": 120,
        "vehicle_count": 5,
    },
    "case_wip1": {
        "duration_s": 685.5949943000794,
        "kpi_count": 14,
        "kpis_hash": "2c65c0bbf11f70d1b4802d9a4e69dd637da607e944dc8bd099e8f33d96a1a92a",
        "dispatch_hash": "339bd012f34d62333a23098ffcff31b2b78dafdc6ea1c71e3467b02ca5518483",
        "movements_hash": "3fd417b2899121571ada3a14b99421c712da6a9851b75c8c0720464817758a7d",
        "vehicles_hash": "3fe680fca1ea2bb82b400f5b5d9de63c6e57fc2159c00ba8beddd929a98b4c9c",
        "item_traces_hash": "b1b0a93f4b787ce59e440fd06d6b1c97995f2f0d505d523c7289cdaeb95390f6",
        "hook_stats_hash": "d843a933ec035269a9c968591edd2e666038084467ae09f6d9518eede0471383",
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

    def test_tight_wip_slot_parity(self):
        s = _capture_snapshot(wip_slots=1, batch_count=1, seed=7)
        self.assertEqual(s, FROZEN_BASELINE["case_wip1"])


if __name__ == "__main__":
    unittest.main()
