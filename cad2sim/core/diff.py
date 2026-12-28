"""CAD Layout Diff engine — compare two LayoutIR snapshots including direction reversal & ports."""

from __future__ import annotations

import math
from typing import Any

from cad2sim.core.ir import compute_conveyor_length_m


def _pts_close(a: list[float] | None, b: list[float] | None, tol: float = 1e-3) -> bool:
    if not a or not b or len(a) < 2 or len(b) < 2:
        return False
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1])) <= tol


def diff_layouts(
    old_layout: dict[str, Any],
    new_layout: dict[str, Any],
    item_pitch_m: float = 0.4,
) -> dict[str, Any]:
    """Compute structured differences between two LayoutIR versions.

    Detects station moves, conveyor length/capacity changes, endpoint shifts,
    equal-length direction reversals, port changes, zone changes, and road edge diffs.
    """
    if item_pitch_m <= 0:
        raise ValueError("箱距必须为正数")
    old_unit = float(old_layout.get("unit_m", 0.001))
    new_unit = float(new_layout.get("unit_m", 0.001))

    # Stations diff
    old_st = {s["id"]: s for s in old_layout.get("stations", [])}
    new_st = {s["id"]: s for s in new_layout.get("stations", [])}
    stations_added = [new_st[k] for k in sorted(new_st.keys() - old_st.keys())]
    stations_removed = [old_st[k] for k in sorted(old_st.keys() - new_st.keys())]
    stations_moved = []
    for k in sorted(old_st.keys() & new_st.keys()):
        dx = (new_st[k]["x"] - old_st[k]["x"]) * new_unit
        dy = (new_st[k]["y"] - old_st[k]["y"]) * new_unit
        dist = round(math.hypot(dx, dy), 3)
        if dist > 0.01 or old_st[k].get("slots") != new_st[k].get("slots"):
            stations_moved.append(
                {
                    "id": k,
                    "name": new_st[k].get("name", k),
                    "shift_m": dist,
                    "old_slots": old_st[k].get("slots", 1),
                    "new_slots": new_st[k].get("slots", 1),
                }
            )

    # Conveyors diff (length, capacity, endpoint shift, equal-length reversal, port changes)
    old_cv = {c["id"]: c for c in old_layout.get("conveyors", [])}
    new_cv = {c["id"]: c for c in new_layout.get("conveyors", [])}
    conveyors_added = [new_cv[k] for k in sorted(new_cv.keys() - old_cv.keys())]
    conveyors_removed = [old_cv[k] for k in sorted(old_cv.keys() - new_cv.keys())]
    conveyors_changed = []
    conveyors_reversed = []
    invalidated_bindings: list[str] = []

    for k in sorted(old_cv.keys() & new_cv.keys()):
        oc, nc = old_cv[k], new_cv[k]
        old_len = compute_conveyor_length_m(oc, old_unit)
        new_len = compute_conveyor_length_m(nc, new_unit)
        len_changed = abs(new_len - old_len) > 0.01

        is_reversed = _pts_close(oc.get("start"), nc.get("end")) and _pts_close(oc.get("end"), nc.get("start"))
        start_moved = not _pts_close(oc.get("start"), nc.get("start"))
        end_moved = not _pts_close(oc.get("end"), nc.get("end"))
        port_changed = (
            oc.get("from_station") != nc.get("from_station")
            or oc.get("to_station") != nc.get("to_station")
            or oc.get("main") != nc.get("main")
        )

        if is_reversed:
            rev_rec = {
                "id": k,
                "name": nc.get("name", k),
                "change_type": "direction_reversed",
                "length_m": new_len,
                "old_start": oc.get("start"),
                "old_end": oc.get("end"),
                "new_start": nc.get("start"),
                "new_end": nc.get("end"),
            }
            conveyors_reversed.append(rev_rec)
            invalidated_bindings.append(k)

        if len_changed or is_reversed or start_moved or end_moved or port_changed:
            old_cap = math.floor(old_len / item_pitch_m + 1e-9)
            new_cap = math.floor(new_len / item_pitch_m + 1e-9)
            conveyors_changed.append(
                {
                    "id": k,
                    "name": nc.get("name", k),
                    "direction_reversed": is_reversed,
                    "endpoints_moved": start_moved or end_moved,
                    "port_changed": port_changed,
                    "old_start": oc.get("start"),
                    "old_end": oc.get("end"),
                    "new_start": nc.get("start"),
                    "new_end": nc.get("end"),
                    "old_length_m": old_len,
                    "new_length_m": new_len,
                    "delta_length_m": round(new_len - old_len, 3),
                    "old_capacity": old_cap,
                    "new_capacity": new_cap,
                    "delta_capacity": new_cap - old_cap,
                }
            )
            if k not in invalidated_bindings:
                invalidated_bindings.append(k)

    # Zones diff
    old_zn = {z["id"]: z for z in old_layout.get("zones", [])}
    new_zn = {z["id"]: z for z in new_layout.get("zones", [])}
    zones_changed = []
    for k in sorted(old_zn.keys() & new_zn.keys()):
        if old_zn[k].get("capacity") != new_zn[k].get("capacity") or old_zn[k].get("polygon") != new_zn[k].get("polygon"):
            zones_changed.append(
                {
                    "id": k,
                    "name": new_zn[k].get("name", k),
                    "old_capacity": old_zn[k].get("capacity", 0),
                    "new_capacity": new_zn[k].get("capacity", 0),
                }
            )

    # Road network diff
    old_edges = {(e["from"], e["to"]) for e in old_layout.get("road_network", {}).get("edges", [])}
    new_edges = {(e["from"], e["to"]) for e in new_layout.get("road_network", {}).get("edges", [])}

    return {
        "old_drawing": old_layout.get("drawing", "v1"),
        "new_drawing": new_layout.get("drawing", "v2"),
        "summary": {
            "stations_added": len(stations_added),
            "stations_removed": len(stations_removed),
            "stations_moved": len(stations_moved),
            "conveyors_added": len(conveyors_added),
            "conveyors_removed": len(conveyors_removed),
            "conveyors_changed": len(conveyors_changed),
            "conveyors_reversed": len(conveyors_reversed),
            "zones_changed": len(zones_changed),
            "road_edges_added": len(new_edges - old_edges),
            "road_edges_removed": len(old_edges - new_edges),
        },
        "stations": {
            "added": stations_added,
            "removed": stations_removed,
            "moved": stations_moved,
        },
        "conveyors": {
            "added": conveyors_added,
            "removed": conveyors_removed,
            "changed": conveyors_changed,
            "reversed": conveyors_reversed,
        },
        "zones_changed": zones_changed,
        "invalidated_bindings": invalidated_bindings,
    }
