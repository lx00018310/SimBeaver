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


def build_synthetic_dual_line_shipping_project(
    project_dir: Path,
    *,
    dispatch_slots: int = 2,
    wip_slots: int = 6,
    loading_lanes: int = 3,
    batch_count: int = 2,
    shift_hours: float = 2.0,
    window_hours: float = 1.0,
    agv_total: int = 5,
    loading_fleet: int = 1,
    direct_fleet: int = 1,
    palletizer_bpm: float = 12.0,
    depalletizer_bpm: float = 60.0,
    confirm: bool = True,
) -> Path:
    """Build a fast, 100% synthetic dual-line mixed-shipping project.

    Covers:
    - pure full-pallet truck, pure pick truck, mixed trucks
    - duplicate truck number as independent trips
    - excluded pallet-truck row ('栈板车')
    - bounded dispatch buffer triggering reuse + overflow across batches
    - 3 dedicated AGV fleets (pick / loading / direct) and exclusive loading lanes
    """
    import openpyxl
    from cad2sim.pipeline import Cad2SimHub
    from cad2sim.plugins.inputs.cad_dxf import source_hash

    root = Path(project_dir)
    (root / "sources").mkdir(parents=True, exist_ok=True)
    (root / "profiles").mkdir(parents=True, exist_ok=True)

    # 1. Synthetic DXF (millimeters, X in 0..24000, Y in 0..20000)
    dxf_path = root / "sources" / "synthetic_dual_line.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    # Building perimeter & main conveyors + road lines
    msp.add_lwpolyline([(0, 0), (24000, 0), (24000, 20000), (0, 20000)], close=True, dxfattribs={"layer": "WALL"})
    msp.add_line((4000, 8000), (19000, 8000), dxfattribs={"layer": "CONVEYOR"})
    msp.add_line((20000, 9000), (5000, 9000), dxfattribs={"layer": "CONVEYOR"})
    msp.add_line((2000, 2000), (22000, 2000), dxfattribs={"layer": "AGV_LANE"})
    msp.add_line((2000, 14000), (22000, 14000), dxfattribs={"layer": "AGV_LANE"})
    msp.add_line((2000, 18000), (22000, 18000), dxfattribs={"layer": "AGV_LANE"})
    doc.saveas(dxf_path)
    dxf_sha = source_hash(dxf_path)

    # 2. Synthetic plant_detail + fully connected directed road network
    robot_x = [8000, 12000, 16000]
    rack_x = [[7200, 8800], [11200, 12800], [15200, 16800]]
    rack_y = 12000
    disp_pts = [[5000 + i * 2000, 3500] for i in range(dispatch_slots)]
    wip_pts = [[5000 + i * 2000, 15500] for i in range(wip_slots)]
    load_pts = [[6000 + i * 4000, 18500] for i in range(loading_lanes)]

    # Build a clean connected grid of road nodes (all bidirectional via spine nodes)
    spine_nodes: list[dict[str, Any]] = [
        {"id": "hub_sw", "x": 2000.0, "y": 2000.0, "leaf": False, "home": False},
        {"id": "hub_se", "x": 22000.0, "y": 2000.0, "leaf": False, "home": False},
        {"id": "hub_mw", "x": 2000.0, "y": 6000.0, "leaf": False, "home": False},
        {"id": "hub_me", "x": 22000.0, "y": 6000.0, "leaf": False, "home": False},
        {"id": "hub_nw", "x": 2000.0, "y": 14000.0, "leaf": False, "home": False},
        {"id": "hub_ne", "x": 22000.0, "y": 14000.0, "leaf": False, "home": False},
        {"id": "hub_tw", "x": 2000.0, "y": 18000.0, "leaf": False, "home": False},
        {"id": "hub_te", "x": 22000.0, "y": 18000.0, "leaf": False, "home": False},
        {"id": "hub_sm", "x": 12000.0, "y": 2000.0, "leaf": False, "home": False},
        {"id": "hub_nm", "x": 12000.0, "y": 14000.0, "leaf": False, "home": False},
        {"id": "hub_tm", "x": 12000.0, "y": 18000.0, "leaf": False, "home": False},
    ]
    edges: list[dict[str, str]] = []

    def link_bi(a: str, b: str) -> None:
        edges.append({"from": a, "to": b})
        edges.append({"from": b, "to": a})

    for a, b in (
        ("hub_sw", "hub_sm"), ("hub_sm", "hub_se"),
        ("hub_nw", "hub_nm"), ("hub_nm", "hub_ne"),
        ("hub_tw", "hub_tm"), ("hub_tm", "hub_te"),
        ("hub_sw", "hub_mw"), ("hub_mw", "hub_nw"), ("hub_nw", "hub_tw"),
        ("hub_se", "hub_me"), ("hub_me", "hub_ne"), ("hub_ne", "hub_te"),
        ("hub_sm", "hub_nm"), ("hub_nm", "hub_tm"),
    ):
        link_bi(a, b)

    leaf_specs = [
        ("asrs_out", 1500.0, 2000.0, False, "hub_sw"),
        ("asrs_return", 1500.0, 6000.0, False, "hub_mw"),
        ("asrs_finished", 1500.0, 10000.0, False, "hub_mw"),
        ("shelf_in", 2500.0, 15500.0, False, "hub_nw"),
        ("shelf_out", 2500.0, 14000.0, False, "hub_nw"),
        ("buffer0_in", 4500.0, 6000.0, False, "hub_mw"),
        ("buffer0_out", 3000.0, 6000.0, False, "hub_mw"),
        ("buffer1_in", 19500.0, 6000.0, False, "hub_me"),
        ("buffer1_out", 21000.0, 6000.0, False, "hub_me"),
        ("pick0", 4000.0, 11000.0, False, "hub_nw"),
        ("pick1", 20000.0, 11000.0, False, "hub_ne"),
        ("empty0", 3500.0, 10500.0, False, "hub_nw"),
        ("empty1", 20500.0, 10500.0, False, "hub_ne"),
    ]
    for i in range(3):
        for j in range(2):
            leaf_specs.append((f"rack:{i}:{j}", float(rack_x[i][j]), float(rack_y), False, "hub_nm"))
    for i, pt in enumerate(disp_pts):
        leaf_specs.append((f"dispatch:{i}", float(pt[0]), float(pt[1]), False, "hub_sm"))
    for i, pt in enumerate(wip_pts):
        leaf_specs.append((f"wip:{i}", float(pt[0]), float(pt[1]), False, "hub_nm"))
    for i, pt in enumerate(load_pts):
        leaf_specs.append((f"loading:{i}", float(pt[0]), float(pt[1]), False, "hub_tm"))
    for i in range(10):
        leaf_specs.append((f"park_{i}", float(3000 + i * 1800), 1500.0, True, "hub_sm"))

    nodes = list(spine_nodes)
    for nid, x, y, home, parent in leaf_specs:
        nodes.append({"id": nid, "x": x, "y": y, "leaf": True, "home": home})
        link_bi(nid, parent)

    plant_detail = {
        "plant_detail": {
            "drawing": "synthetic_dual_line.dxf",
            "unit_m": 0.001,
            "robot_x": robot_x,
            "rack_x": rack_x,
            "rack_y": rack_y,
            "rack_size": 1200,
            "line_y": [8000, 9000],
            "line_width": 600,
            "line_x": [[4000, 17000], [20000, 7000]],
            "staging_x": [[4000, 5600], [20000, 18400]],
            "branch_x": [[7600, 11600, 15600], [8400, 12400, 16400]],
            "branch_y": [[8300, 10700], [9300, 10700]],
            "depal_x": [[2600, 4400], [19600, 21400]],
            "depal_y": [[7200, 9200], [7200, 9200]],
            "layer_x": [3500, 20500],
            "pallet_conveyor_x": [[2400, 5200], [21600, 18800]],
            "pallet_conveyor_y": [5600, 6400],
            "pallet_slot_pitch": 600,
            "empty_x": [3500, 20500],
            "empty_stack_y": 9800,
            "empty_out_y": 10500,
            "pick_b_x": [4000, 20000],
            "pick_b_y": [11000, 11000],
            "agv_y": 6000,
            "building_x": [0, 24000],
            "building_y": [0, 20000],
            "asrs": {
                "zone_x": [200, 1800],
                "zone_y": [1000, 11000],
                "supply_dock": [1500, 2000],
                "return_dock": [1500, 6000],
                "finished_dock": [1500, 10000],
            },
            "shelf": {
                "zone_x": [1800, 3200],
                "zone_y": [13500, 16500],
                "bays": [[2500, 14500], [2500, 15500]],
                "capacity": 6,
            },
            "dispatch_buffer": {
                "zone_x": [4000, 20000],
                "zone_y": [2800, 4200],
                "slots": disp_pts,
            },
            "wip_buffer": {
                "zone_x": [4000, 20000],
                "zone_y": [14800, 16200],
                "slots": wip_pts,
            },
            "loading_docks": {
                "zone_x": [4000, 20000],
                "zone_y": [17800, 19500],
                "slots": load_pts,
            },
            "agv_lanes": [
                [[2000, 2000], [22000, 2000], "BI"],
                [[2000, 14000], [22000, 14000], "BI"],
                [[2000, 18000], [22000, 18000], "BI"],
            ],
        },
        "routing": {
            "stations": {
                "ASRS-SUP": {"dock_node": "asrs_out"},
                "ASRS-FIN": {"dock_node": "asrs_finished"},
                "ASRS-RET": {"dock_node": "asrs_return"},
                "DEPAL-03": {"dock_node": "buffer0_in", "pick_nodes": ["buffer0_in", "pick0"]},
                "DEPAL-04": {"dock_node": "buffer1_in", "pick_nodes": ["buffer1_in", "pick1"]},
                "R1": {"dock_node": "rack:0:0", "rack_nodes": ["rack:0:0", "rack:0:1"]},
                "R2": {"dock_node": "rack:1:0", "rack_nodes": ["rack:1:0", "rack:1:1"]},
                "R3": {"dock_node": "rack:2:0", "rack_nodes": ["rack:2:0", "rack:2:1"]},
            },
            "network": {"nodes": nodes, "edges": edges},
        },
    }
    write_json_fixture(root / "sources" / "plant_detail.json", plant_detail)

    # 3. Synthetic vehicle shipping Excel:
    # pure direct, pure pick, mixed, duplicate truck ID (2 trips), excluded pallet truck, shared SKUs across batches
    xlsx_path = root / "sources" / "orders_vehicle.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "排车明细"
    ws.append(["排车号码", "物料", "物料号码", "整板规格", "交货数量", "整板数量", "整板板数", "零头数量", "零头板数", "备注"])
    # Each row: (truck_or_none, sku, name, size, qty, whole, pallets, rem, rem_pallets, note)
    raw_rows = [
        # Pure full-pallet truck
        ("SYN-DIR-1", "SKU-A", "品项A", 40, 80, 80, 2, 0, 0, None),
        # Pure pick truck
        ("SYN-PCK-1", "SKU-A", "品项A", 40, 12, 0, 0, 12, 1, None),
        (None, "SKU-B", "品项B", 40, 10, 0, 0, 10, 1, None),
        # Mixed truck 1 (creates余料 for SKU-A, SKU-B, SKU-C)
        ("SYN-MIX-1", "SKU-A", "品项A", 40, 54, 40, 1, 14, 1, None),
        (None, "SKU-C", "品项C", 40, 9, 0, 0, 9, 1, None),
        # Excluded pallet truck (must be excluded cleanly)
        (None, "SKU-X", "排除品项", 40, 45, 40, 1, 5, 1, "栈板车"),
        # Duplicate truck plate trip #1
        ("SYN-DUP", "SKU-B", "品项B", 40, 52, 40, 1, 12, 1, None),
        (None, "SKU-D", "品项D", 40, 8, 0, 0, 8, 1, None),
        # Mixed truck 2 (batch 2 reuses SKU-A / SKU-B / SKU-C / SKU-D)
        ("SYN-MIX-2", "SKU-A", "品项A", 40, 50, 40, 1, 10, 1, None),
        (None, "SKU-C", "品项C", 40, 11, 0, 0, 11, 1, None),
        # Duplicate truck plate trip #2 (independent trip!)
        ("SYN-DUP", "SKU-B", "品项B", 40, 48, 40, 1, 8, 1, None),
        (None, "SKU-D", "品项D", 40, 7, 0, 0, 7, 1, None),
        # Mixed truck 3
        ("SYN-MIX-3", "SKU-A", "品项A", 40, 46, 40, 1, 6, 1, None),
        (None, "SKU-E", "品项E", 40, 13, 0, 0, 13, 1, None),
        # Pure full-pallet truck in batch 2
        ("SYN-DIR-2", "SKU-B", "品项B", 40, 40, 40, 1, 0, 0, None),
    ]
    trucks_count = sum(1 for r in raw_rows if r[0] is not None)
    tot_qty = sum(r[4] for r in raw_rows)
    tot_whole = sum(r[5] for r in raw_rows)
    tot_rem = sum(r[7] for r in raw_rows)
    for r in raw_rows:
        ws.append(list(r))
    ws.append([trucks_count, None, None, None, tot_qty, tot_whole, None, tot_rem, None, None])
    wb.save(xlsx_path)

    # 4. Scenario + SKU layer profiles JSON
    sku_profiles = {
        sku: {"name": f"品项{sku[-1]}", "pallet_boxes": 40, "layer_boxes": 10}
        for sku in ("SKU-A", "SKU-B", "SKU-C", "SKU-D", "SKU-E")
    }
    write_json_fixture(
        root / "sources" / "scenario_params.json",
        {
            "shift_hours": shift_hours,
            "conveyor_speed_mps": 2.0,
            "carton_pitch_m": 0.4,
            "source_pallet_boxes": 40,
            "boxes_per_layer": 10,
            "finished_pallet_boxes": 30,
            "depalletizer_boxes_per_minute": [depalletizer_bpm, depalletizer_bpm],
            "depalletizer_pick_positions": 2,
            "robot_boxes_per_minute": [palletizer_bpm, palletizer_bpm, palletizer_bpm],
            "order_slots_per_robot": 2,
            "empty_pallet_swap_seconds": 6.0,
            "agv_count": agv_total,
            "agv_speed_mps": 1.2,
            "agv_dock_seconds": 5.0,
            "enable_finished_agv_pickup": True,
            "enable_dispatch_buffer_prefetch": True,
            "sku_profiles": sku_profiles,
        },
    )

    # 5. Process markdown (dual_line + shipping)
    (root / "sources" / "process.md").write_text(
        "# 合成双线混合出货工艺\n- 双侧拆垛 + 3 台码垛机 + 三组专职 AGV + 装车线独占\n",
        encoding="utf-8",
    )

    manifest = {
        "name": "合成双线混合出货样本",
        "preset": "",
        "active_profile": "baseline",
        "strategy": "palletizing-priority",
        "sources": [
            {"path": "sources/synthetic_dual_line.dxf", "plugin": "cad-dxf", "role": "primary"},
            {"path": "sources/scenario_params.json", "plugin": "preset-json", "role": "primary"},
            {"path": "sources/orders_vehicle.xlsx", "plugin": "doc-excel", "role": "primary"},
            {"path": "sources/process.md", "plugin": "doc-markdown", "role": "primary"},
            {
                "path": "sources/plant_detail.json",
                "plugin": "preset-json",
                "role": "annotation",
                "for_sha256": dxf_sha,
            },
        ],
        "plugins": {"enabled": [], "disabled": [], "settings": {}},
    }
    (root / "cad2sim.yml").write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    (root / "profiles" / "baseline.json").write_text("{}", encoding="utf-8")

    rules = {
        "scheduler": "dual_line",
        "batch_count": batch_count,
        "window_hours": window_hours,
        "slice_minutes": 4.0,
        "layer_take_fraction": 0.4,
        "source_buffer_pallets_per_side": 3,
        "dispatch_buffer_target": min(dispatch_slots, 2),
        "enable_wip_buffer": True,
        "wip_idle_seconds": 120.0,
        "empty_pallet_mode": "agv_supply",
        "agv_mode": "layout",
        "agv_supply_seconds": 20.0,
        "agv_source_return_seconds": 20.0,
        "return_to_dispatch_if_needed": True,
        "finished_to_wip_then_loading": True,
        "loading_fleet": loading_fleet,
        "direct_fleet": direct_fleet,
    }
    hub = Cad2SimHub(root)
    draft = hub.propose({"unit_mm": 1.0, "rules": rules, "params": {"agv": {"count": agv_total}}})
    if confirm:
        if not draft["ready"]:
            raise RuntimeError(f"Synthetic dual-line draft not ready: {draft['questions']}")
        hub.confirm(draft["revision"])
    return root
