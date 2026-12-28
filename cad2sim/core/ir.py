"""Canonical IR helpers and geometry calculations."""

from __future__ import annotations

import copy
import math
from typing import Any


def compute_conveyor_length_m(conveyor: dict[str, Any], unit_m: float = 0.001) -> float:
    """Compute physical length in meters from start/end CAD coordinates."""
    if conveyor.get("length_m") is not None and conveyor["length_m"] > 0:
        return round(float(conveyor["length_m"]), 3)
    x1, y1 = conveyor["start"]
    x2, y2 = conveyor["end"]
    return round(math.hypot(x2 - x1, y2 - y1) * unit_m, 3)


def enrich_layout_metrics(layout: dict[str, Any]) -> dict[str, Any]:
    """Ensure every conveyor has its CAD-derived length_m populated."""
    out = copy.deepcopy(layout)
    unit_m = float(out.get("unit_m", 0.001))
    for conv in out.get("conveyors", []):
        x1, y1 = conv["start"]
        x2, y2 = conv["end"]
        conv["length_m"] = round(math.hypot(x2 - x1, y2 - y1) * unit_m, 3)
    return out


def compute_conveyor_capacities(layout: dict[str, Any], item_pitch_m: float) -> dict[str, dict[str, Any]]:
    """Derive exact buffer box capacities strictly from CAD lengths and item pitch."""
    unit_m = float(layout.get("unit_m", 0.001))
    pitch = float(item_pitch_m)
    if pitch <= 0:
        raise ValueError("箱距必须为正数")
    capacities: dict[str, dict[str, Any]] = {}
    for conv in layout.get("conveyors", []):
        length_m = compute_conveyor_length_m(conv, unit_m)
        cap = math.floor(length_m / pitch + 1e-9)
        capacities[conv["id"]] = {
            "name": conv.get("name", conv["id"]),
            "kind": conv.get("kind", "conveyor"),
            "length_m": length_m,
            "capacity_items": cap,
        }
    return capacities


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override dict into a copy of base."""
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result
