"""Customer-free synthetic fixtures for A0 baseline, A3 T01-T06, and quality checks.

Contains zero customer coordinates, zero real orders, and zero references to dist/
or personal machine paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import ezdxf
import yaml


def build_two_segment_dxf(path: Path, *, reversed_second: bool = False) -> Path:
    """Create a 2-segment conveyor DXF (5m + 5m = 10m in mm units).

    Segment 1: (0, 0) -> (3000, 4000)  (length 5.0 m)
    Segment 2: (3000, 4000) -> (3000, 9000)  (length 5.0 m), or reversed if requested.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (3000, 4000)], dxfattribs={"layer": "CONVEYOR"})
    seg2_pts = [(3000, 9000), (3000, 4000)] if reversed_second else [(3000, 4000), (3000, 9000)]
    msp.add_lwpolyline(seg2_pts, dxfattribs={"layer": "CONVEYOR"})
    doc.saveas(path)
    return path


def build_conflicting_paths_dxf(path: Path) -> Path:
    """Create a 2-branch layout with conflicting/diverging paths for topology tests."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    # Trunk segment: (0, 0) -> (4000, 0)
    msp.add_lwpolyline([(0, 0), (4000, 0)], dxfattribs={"layer": "CONVEYOR"})
    # Branch A: (4000, 0) -> (8000, 2000)
    msp.add_lwpolyline([(4000, 0), (8000, 2000)], dxfattribs={"layer": "CONVEYOR"})
    # Branch B: (4000, 0) -> (8000, -2000)
    msp.add_lwpolyline([(4000, 0), (8000, -2000)], dxfattribs={"layer": "CONVEYOR"})
    doc.saveas(path)
    return path


def build_two_segment_project(
    project_dir: Path,
    *,
    boxes: int = 10,
    scan_seconds: float = 2.0,
    scan_parallel: int = 2,
    weigh_seconds: float = 3.0,
    weigh_parallel: int = 1,
    include_weigh: bool = True,
    confirm: bool = True,
) -> Path:
    """Build an isolated 2-segment conveyor project (T01/T02 baseline fixture)."""
    from cad2sim.pipeline import Cad2SimHub

    root = Path(project_dir)
    (root / "sources").mkdir(parents=True, exist_ok=True)
    (root / "profiles").mkdir(parents=True, exist_ok=True)
    dxf_path = build_two_segment_dxf(root / "sources" / "line_two_seg.dxf")

    manifest = {
        "name": "两段输送扫码称重基线",
        "strategy": "fifo-default",
        "active_profile": "baseline",
        "sources": [{"path": f"sources/{dxf_path.name}", "plugin": "cad-dxf"}],
    }
    (root / "cad2sim.yml").write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    (root / "profiles" / "baseline.yml").write_text(
        yaml.safe_dump({}, allow_unicode=True), encoding="utf-8"
    )

    operations: list[dict[str, Any]] = [
        {
            "name": "扫码",
            "after": 1,
            "seconds": scan_seconds,
            "parallel": scan_parallel,
        }
    ]
    if include_weigh:
        operations.append(
            {
                "name": "称重",
                "after": 2,
                "seconds": weigh_seconds,
                "parallel": weigh_parallel,
            }
        )

    hub = Cad2SimHub(root)
    draft = hub.propose(
        {
            "mode": "conveyor",
            "unit_mm": 1,
            "mapping": {"layer:CONVEYOR": "main"},
            "rules": {"operations": operations},
            "params": {
                "shift_hours": 1.0,
                "physical": {"conveyor_speed_mps": 1.0, "item_pitch_m": 0.5},
                "demand": {"target_pick_boxes": boxes},
            },
        }
    )
    if confirm:
        if not draft["ready"]:
            raise RuntimeError(f"Fixture draft not ready: {draft['questions']}")
        hub.confirm(draft["revision"])
    return root


def openflow3d_scan_scenario(
    *,
    scan_seconds: float = 2.0,
    include_weigh: bool = True,
    limit: int = 10,
    duration: float = 60.0,
    dt: float = 0.01,
) -> dict[str, Any]:
    """Generate the clean OpenFlow3D 1.0.0 10-box scan+weigh scenario (or missing-weigh fault)."""
    nodes: list[dict[str, Any]] = [
        {
            "type": "source",
            "id": "conveyor-2F-in",
            "output": "belt1",
            "interval": 0.5,
            "limit": limit,
            "load": {"length": 0.4, "width": 0.3, "height": 0.26},
        },
        {
            "type": "track",
            "id": "belt1",
            "path": {"start": [0, 0.8, 0], "segments": [{"to": [3, 0.8, -4]}]},
            "speed": 1,
            "spacing": 0.1,
            "exits": ["scan"],
        },
        {
            "type": "station",
            "id": "scan",
            "position": [3, 0.8, -4],
            "processTime": scan_seconds,
            "capacity": 2,
            "output": "belt2",
            "operator": "none",
        },
        {
            "type": "track",
            "id": "belt2",
            "path": {"start": [3, 0.8, -4], "segments": [{"to": [3, 0.8, -9]}]},
            "speed": 1,
            "spacing": 0.1,
            "exits": ["weigh" if include_weigh else "sink"],
        },
    ]
    if include_weigh:
        nodes.append(
            {
                "type": "station",
                "id": "weigh",
                "position": [3, 0.8, -9],
                "processTime": 3,
                "capacity": 1,
                "output": "sink",
                "operator": "none",
            }
        )
    nodes.append({"type": "sink", "id": "sink"})
    return {
        "version": 1,
        "name": "10 箱试算 · 双工位扫码与单工位称重",
        "nodes": nodes,
        "kpis": [{"name": "已交接箱数", "count": "sink.consumed"}],
        "duration": duration,
        "dt": dt,
    }


def openflow3d_tail_pallet_scenario(
    *,
    limit: int = 10,
    per_layer: int = 3,
    layers: int = 2,
    duration: float = 3600.0,
) -> dict[str, Any]:
    """Generate the clean OpenFlow3D 1.0.0 finite-order tail-pallet scenario (pal10 / pal12)."""
    return {
        "version": 1,
        "duration": duration,
        "name": "订单尾托试验",
        "dt": 0.01,
        "nodes": [
            {
                "type": "source",
                "id": "in",
                "interval": 2,
                "limit": limit,
                "output": "pal",
                "load": {"length": 0.3, "width": 0.25, "height": 0.2},
            },
            {
                "type": "palletizer",
                "id": "pal",
                "position": [0, 0, 0],
                "perLayer": per_layer,
                "layers": layers,
                "cycleTime": 1,
                "output": "sink",
            },
            {"type": "sink", "id": "sink"},
        ],
        "kpis": [
            {"name": "PackedCases", "count": "pal.cases"},
            {"name": "Pallets", "count": "pal.pallets"},
            {"name": "DeliveredPallets", "count": "sink.consumed"},
        ],
    }


def evaluate_required_sequence(
    per_load_steps: dict[str, list[str]],
    required_sequence: list[str],
) -> dict[str, Any]:
    """Independent business audit: verify every load traverses required_sequence in order."""
    violations: list[dict[str, Any]] = []
    for load_id, steps in sorted(per_load_steps.items()):
        cursor = 0
        missing: list[str] = []
        for req in required_sequence:
            try:
                idx = steps.index(req, cursor)
                cursor = idx + 1
            except ValueError:
                missing.append(req)
        if missing:
            violations.append({"load_id": load_id, "missing_steps": missing, "observed": steps})
    return {
        "status": "pass" if not violations else "fail",
        "checked_loads": len(per_load_steps),
        "violation_count": len(violations),
        "first_violation": violations[0] if violations else None,
        "violations": violations,
    }


def evaluate_tail_pallet_closure(
    *,
    order_boxes: int,
    pallet_capacity: int,
    delivered_pallets: int,
    remaining_cases_in_system: int,
    tail_policy: str = "close_at_order_end",
) -> dict[str, Any]:
    """Independent business audit: finite order must close partial tail pallet when policy requires."""
    if tail_policy != "close_at_order_end":
        return {"status": "not_applicable", "reason": f"tail_policy={tail_policy}"}
    full_pallets, remainder = divmod(order_boxes, pallet_capacity)
    expected_pallets = full_pallets + (1 if remainder > 0 else 0)
    ok = delivered_pallets == expected_pallets and remaining_cases_in_system == 0
    return {
        "status": "pass" if ok else "fail",
        "expected_full_pallets": full_pallets,
        "expected_tail_pallets": 1 if remainder > 0 else 0,
        "expected_total_pallets": expected_pallets,
        "delivered_pallets": delivered_pallets,
        "remaining_cases_in_system": remaining_cases_in_system,
    }


def write_json_fixture(path: Path, data: dict[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
