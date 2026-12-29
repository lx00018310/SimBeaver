"""Profile benchmark comparison & Monte-Carlo stability runner."""

from __future__ import annotations

from statistics import mean, stdev
from typing import Any

from cad2sim.core.workspace import ProjectWorkspace
from cad2sim.kernel.engine import run_simulation
from cad2sim.runtime.registry import PluginRegistry


def compare_profiles(
    ws: ProjectWorkspace,
    registry: PluginRegistry,
    profile_names: list[str] | None = None,
    strategy_id: str | None = None,
) -> list[dict[str, Any]]:
    from cad2sim.pipeline import Cad2SimHub
    hub=Cad2SimHub(ws.root,registry)
    layout = ws.read_ir("layout")
    process = ws.read_ir("process")
    manifest = ws.load_manifest()
    strat_id = strategy_id or manifest.get("strategy", "fifo-default")
    names = profile_names or list(dict.fromkeys(["baseline", *ws.list_profiles()]))

    rows: list[dict[str, Any]] = []
    for name in names:
        result=hub.verify(name)
        if not result["ok"]:
            raise ValueError(result["error"])
        params = ws.resolve_params(name)
        trace, _ = hub.evaluate_bundle(layout=layout, process=process, params=params,
                                       geometry_check=hub.geometry_check(layout), ledger=hub.ledger(),
                                       strategy_id=strat_id, profile_name=name)
        k = trace["kpis"]
        rows.append({
            "profile": name,
            "geometry_check": result["geometry_check"],
            "strategy": strat_id,
            "duration_h": round(trace["duration_s"] / 3600.0, 2),
            "delivered_boxes": k["delivered_boxes"],
            "target_boxes": k["target_boxes"],
            "completion_pct": k["completion_pct"],
            "throughput_bph": k["throughput_bph"],
            "agv_util": k["agv_utilization"],
            "pal_util": k["palletizer_utilization"],
            "depal_util": k["depalletizer_utilization"],
            "bottleneck": k["bottleneck"],
            "conservation_ok": k["conservation_ok"],
        })
    return rows


def run_monte_carlo(
    layout: dict[str, Any],
    process: dict[str, Any],
    params: dict[str, Any],
    strategy: Any,
    trials: int = 12,
    noise: float = 0.1,
    *, hub=None,
) -> dict[str, Any]:
    if trials < 1:
        raise ValueError("试算至少需要一轮")
    geometry = hub.geometry_check(layout) if hub else None
    delivered = []
    durations_h = []
    base_seed = int(params.get("seed", 20261207))
    for i in range(trials):
        p = dict(params)
        p["seed"] = base_seed + i * 17
        if hub:
            trace, _ = hub.evaluate_bundle(layout=layout, process=process, params=p, service_noise=noise,
                                           geometry_check=geometry, ledger=hub.ledger(), strategy_id=strategy)
        else:
            trace = run_simulation(layout, process, p, strategy, service_noise=noise, max_frames=10)
        delivered.append(trace["kpis"]["delivered_boxes"])
        durations_h.append(trace["duration_s"] / 3600.0)
    return {
        "trials": trials,
        "noise": noise,
        "delivered_mean": round(mean(delivered), 1),
        "delivered_std": round(stdev(delivered), 1) if len(delivered) > 1 else 0.0,
        "delivered_min": min(delivered),
        "delivered_max": max(delivered),
        "duration_h_mean": round(mean(durations_h), 2),
        "duration_h_std": round(stdev(durations_h), 2) if len(durations_h) > 1 else 0.0,
    }
