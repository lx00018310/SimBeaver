"""Built-in Preset / JSON Input Plugin (compiles CAD detail JSON or scenario presets into generic LayoutIR/ParamsIR)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad2sim.runtime.contracts import InputPlugin, PluginManifest


def _compile_plant_detail_to_generic_ir(pd: dict[str, Any], drawing: str = "CAD_1to1") -> dict[str, Any]:
    unit_m = float(pd.get("unit_m", 0.001))
    bx0, bx1 = pd["building_x"]
    floor_min_y, floor_max_y = pd["building_y"]

    zones: list[dict[str, Any]] = []
    if "asrs" in pd:
        a = pd["asrs"]
        zones.append({
            "id": "zone_asrs", "name": "立库对接出入库区", "kind": "asrs",
            "x_min": a["zone_x"][0], "x_max": a["zone_x"][1],
            "y_min": a["zone_y"][0], "y_max": a["zone_y"][1],
            "color": "#d97706", "sub_elements": a,
        })
    if "shelf" in pd:
        s = pd["shelf"]
        zones.append({
            "id": "zone_shelf", "name": f"托盘货架临存区 ({len(s['bays'])*3}位)", "kind": "shelf",
            "x_min": s["zone_x"][0], "x_max": s["zone_x"][1],
            "y_min": s["zone_y"][0], "y_max": s["zone_y"][1],
            "color": "#2563eb", "slot_size": s.get("slot_size", 1550),
            "bays": s["bays"], "capacity": len(s["bays"]) * 3,
        })
    if "dispatch_buffer" in pd:
        d = pd["dispatch_buffer"]
        zones.append({
            "id": "zone_dispatch", "name": f"拆垛调度缓存区 ({len(d['slots'])}位)", "kind": "dispatch_buffer",
            "x_min": d["zone_x"][0], "x_max": d["zone_x"][1],
            "y_min": d["zone_y"][0], "y_max": d["zone_y"][1],
            "color": "#059669", "slot_size": d.get("slot_size", 1450),
            "slots": d["slots"], "capacity": len(d["slots"]),
        })
    if "wip_buffer" in pd:
        w = pd["wip_buffer"]
        zones.append({
            "id": "zone_wip", "name": f"配零盘中转缓存区 ({len(w['slots'])}位)", "kind": "wip_buffer",
            "x_min": w["zone_x"][0], "x_max": w["zone_x"][1],
            "y_min": w["zone_y"][0], "y_max": w["zone_y"][1],
            "color": "#7c3aed", "slot_size": w.get("slot_size", 1450),
            "slots": w["slots"], "capacity": len(w["slots"]),
        })
    if "loading_docks" in pd:
        ld = pd["loading_docks"]
        zones.append({
            "id": "zone_loading",
            "name": ld.get("name", f"顶部装车机构 ({len(ld['slots'])}条装车线 · 扩展区)"),
            "kind": "loading_docks",
            "x_min": ld["zone_x"][0], "x_max": ld["zone_x"][1],
            "y_min": ld["zone_y"][0], "y_max": ld["zone_y"][1],
            "color": "#0284c7", "slot_size": ld.get("slot_size", 1800),
            "slots": ld["slots"], "capacity": len(ld["slots"]),
        })

    stations: list[dict[str, Any]] = []
    if "asrs" in pd:
        a = pd["asrs"]
        stations.append({"id": "ASRS-SUP", "name": "立库整板出库口", "kind": "asrs_supply", "x": a["supply_dock"][0], "y": a["supply_dock"][1]})
        stations.append({"id": "ASRS-FIN", "name": "立库成品回库口", "kind": "asrs_finished", "x": a["finished_dock"][0], "y": a["finished_dock"][1]})
        stations.append({"id": "ASRS-RET", "name": "立库余料回库口", "kind": "asrs_return", "x": a["return_dock"][0], "y": a["return_dock"][1]})
    if "loading_docks" in pd:
        for i, pt in enumerate(pd["loading_docks"]["slots"]):
            stations.append({
                "id": f"LD-{i+1:02d}", "name": f"装车线 #{i+1}", "kind": "loading_dock",
                "x": pt[0], "y": pt[1], "dock_node": f"loading:{i}",
            })

    py_mid = (pd["pallet_conveyor_y"][0] + pd["pallet_conveyor_y"][1]) / 2.0
    pitch = float(pd.get("pallet_slot_pitch", 1750))
    for side in range(len(pd.get("depal_x", []))):
        d = 1 if side == 0 else -1
        lx = pd["layer_x"][side]
        ly = (pd["depal_y"][side][0] + pd["depal_y"][side][1]) / 2.0
        xa, xb = pd["pallet_conveyor_x"][side]
        base_x = (max(xa, xb) - 900) if side == 0 else (min(xa, xb) + 900)
        infeed_slots = [[round(base_x - d * k * pitch, 1), round(py_mid, 1)] for k in range(5)]
        stations.append({
            "id": f"DEPAL-0{side+3}", "name": f"0{side+3} 拆垛机", "kind": "depalletizer",
            "x": lx, "y": ly, "dir": d, "stand": [lx, ly],
            "out_pt": [pd["staging_x"][side][0], pd["line_y"][side]],
            "infeed_slots": infeed_slots, "infeed_belt": [[xa, py_mid], [xb, py_mid]],
            "b_slot": [pd["pick_b_x"][side], pd["pick_b_y"][side] if isinstance(pd["pick_b_y"], list) else pd["pick_b_y"]],
            "empty_slot": [pd["empty_x"][side], pd["empty_stack_y"]],
            "empty_belt": [[pd["empty_x"][side], py_mid], [pd["empty_x"][side], pd["empty_stack_y"] + 720]],
        })

    rack_y = pd["rack_y"]
    rack_sz = pd.get("rack_size", 1550)
    for i, rx in enumerate(pd.get("robot_x", [])):
        racks = [[x, rack_y] for x in pd["rack_x"][i]]
        stations.append({
            "id": f"R{i+1}", "name": f"码垛机 R{i+1}", "kind": "palletizer",
            "x": rx, "y": pd["robot_y"][i] if "robot_y" in pd else rack_y - 2600,
            "rack_size": rack_sz, "racks": racks, "slots": len(racks),
        })

    conveyors: list[dict[str, Any]] = []
    for side in range(len(pd.get("line_y", []))):
        y = pd["line_y"][side]
        xa, xb = pd["line_x"][side]
        col = "yellow" if side == 0 else "cyan"
        conveyors.append({
            "id": f"MAIN-0{side+3}", "from_station": f"DEPAL-0{side+3}", "name": f"0{side+3} 主输送线", "kind": "main",
            "start": [xa, y], "end": [xb, y], "width": pd.get("line_width", 644),
            "length_m": round(abs(xb - xa) * unit_m, 3), "z_level": 9.0, "color_tag": col,
            "diverters": [[bx, y] for bx in pd["branch_x"][side]],
        })
        by0, by1 = pd["branch_y"][side]
        for ri, bx in enumerate(pd["branch_x"][side]):
            conveyors.append({
                "id": f"BR-0{side+3}-R{ri+1}", "main": f"MAIN-0{side+3}", "name": f"0{side+3}分支→R{ri+1}", "kind": "branch",
                "start": [bx, by0], "end": [bx, by1],
                "width": pd.get("line_width", 644), "length_m": round(abs(by1 - by0) * unit_m, 3),
                "z_level": 12.2 if side == 0 else 9.0, "color_tag": col, "to_station": f"R{ri+1}",
            })

    vision_portals = [
        {"id": f"VIS-R{r+1}-0{s+3}", "x": vx, "y": vy, "station_id": f"R{r+1}", "z_base": 13.0 if s == 0 else 9.0}
        for vx, vy, r, s in pd.get("vision_stations", [])
    ]

    from cad2sim.plugins.inputs.cad_dxf import roads
    road = roads([(a,b,direction=="BI") for a,b,direction in pd.get("agv_lanes",[])])
    return {
        "version": "1.0", "drawing": pd.get("drawing", drawing), "unit_m": unit_m,
        "bounds": {"x_min": bx0, "x_max": bx1, "y_min": floor_min_y, "y_max": floor_max_y},
        "columns": pd.get("columns", []), "zones": zones, "stations": stations,
        "conveyors": conveyors, "vision_portals": vision_portals,
        "turn_markers": pd.get("cad_agv_markers", []),
        "road_network": road,
    }


class PresetJsonPlugin(InputPlugin):
    manifest = PluginManifest(
        id="preset-json", name="JSON / CAD Detail Importer", kind="input", version="1.0.0",
        entrypoint="cad2sim.plugins.inputs.preset_json:PresetJsonPlugin", extensions=[".json"],
        settings_schema={}, builtin=True,
    )

    def ingest(self, source_path: Path, context: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.loads(source_path.read_text(encoding="utf-8"))
        if "plant_detail" in data:
            layout = _compile_plant_detail_to_generic_ir(data["plant_detail"], source_path.name)
            if "routing" in data:
                layout["line_geometry"] = data["plant_detail"]
                routing = data["routing"]
                layout["road_network"] = routing["network"]
                for s in layout["stations"]:
                    s.update(routing["stations"].get(s["id"], {}))
            return {"layout": layout}
        if "layout" in data or "process" in data or "params" in data:
            return {k: data[k] for k in ("layout", "process", "params") if k in data}
        if "depalletizer_boxes_per_minute" in data or "robot_boxes_per_minute" in data:
            depal = data.get("depalletizer_boxes_per_minute", [60])
            robot = data.get("robot_boxes_per_minute", [12])
            return {
                "params": {
                    "version": "1.0", "seed": 20261207, "shift_hours": float(data.get("shift_hours", 24)),
                    "physical": {
                        "conveyor_speed_mps": float(data.get("conveyor_speed_mps", 4.0)),
                        "item_pitch_m": float(data.get("carton_pitch_m", 0.4)),
                        "source_pallet_boxes": int(data.get("source_pallet_boxes", 106)),
                        "boxes_per_layer": int(data.get("boxes_per_layer", 10)),
                        "finished_pallet_boxes": int(data.get("finished_pallet_boxes", 60)),
                    },
                    "equipment": {
                        "depalletizer_bpm": float(sum(depal) / max(len(depal), 1)),
                        "depalletizer_pick_positions": int(data.get("depalletizer_pick_positions", 2)),
                        "palletizer_bpm": float(sum(robot) / max(len(robot), 1)),
                        "order_slots_per_palletizer": int(data.get("order_slots_per_robot", 2)),
                        "empty_pallet_swap_s": float(data.get("empty_pallet_swap_seconds", 10.0)),
                    },
                    "agv": {
                        "count": int(data.get("agv_count", 6)),
                        "speed_mps": float(data.get("agv_speed_mps", 1.2)),
                        "dock_seconds": float(data.get("agv_dock_seconds", 8.0)),
                        "enable_finished_pickup": bool(data.get("enable_finished_agv_pickup", True)),
                        "enable_prefetch": bool(data.get("enable_dispatch_buffer_prefetch", True)),
                    },
                    "demand": {
                        "total_boxes": int(data.get("total_boxes", 220000)),
                        "target_pick_boxes": int(data.get("target_pick_boxes", 77000)),
                        "sku_profiles": data.get("sku_profiles", {}),
                    },
                    "assumptions": [],
                }
            }
        if "sku_profiles" in data:
            return {"params": {"demand": {"sku_profiles": data["sku_profiles"]}}}
        return {"params": data}
