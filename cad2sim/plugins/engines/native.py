"""Native CAD2Sim DES Engine Plugin wrapping cad2sim.kernel.engine."""

from __future__ import annotations

from typing import Any

from cad2sim.kernel.engine import run_simulation
from cad2sim.runtime.contracts import EnginePlugin, PluginManifest


class NativeEnginePlugin(EnginePlugin):
    manifest = PluginManifest(
        id="engine-native",
        name="CAD2Sim 原生离散事件引擎",
        kind="engine",
        version="2.2.0",
        entrypoint="cad2sim.plugins.engines.native:NativeEnginePlugin",
        provides=[
            "engine:native",
            "sim:conveyor",
            "sim:palletizing",
            "sim:agv",
            "sim:dual_line",
            "sim:tail_pallet_closure",
            "sim:rework_loop",
        ],
        description="包装既有 cad2sim.kernel.engine 的兼容仿真引擎，支持连续输送、码垛、AGV 与双线配零调度。",
    )

    def capabilities(self) -> dict[str, Any]:
        return {
            "engine_id": self.manifest.id,
            "version": self.manifest.version,
            "available": True,
            "modes": ["conveyor", "palletizing", "agv", "dual_line"],
            "unit_system": "millimeters_internal_meters_derived",
            "ground_plane": "2D_XY",
            "spacing_semantics": "center_to_center_pitch_m",
            "supports": {
                "conveyor_operations": True,
                "tail_pallet_closure": True,
                "dual_line_scheduler": True,
                "rework_loop_and_reject_exit": False,
                "shared_single_lane_mutex": False,
                "vehicle_passing_avoidance": False,
                "offline_3d_html": False,
                "offline_25d_html": True,
            },
            "uncovered_constraints": [
                "未默认模拟 AGV 双向会车避让（单通道互斥需显式开启互斥规则）",
                "连续输送默认不建中间积放缓存，阻塞在上游入口等待整条路径预留",
            ],
        }

    def compile_scenario(self, bundle: dict[str, Any]) -> dict[str, Any]:
        layout = bundle["layout"]
        process = bundle["process"]
        params = bundle["params"]
        rules = process.get("rules", {})
        compile_losses: list[str] = []
        semantic_diffs: list[str] = []

        if rules.get("require_3d_html"):
            compile_losses.append("原生引擎仅支持 2.5D 回放页面，不支持 3D OpenFlow3D 渲染")
        if rules.get("shared_mutex_segments"):
            semantic_diffs.append("原生连续输送与旧基准路网未建模共享通道会车冲突，需由独立检查器核查")

        entities = ((layout.get("conveyors") or layout.get("belts") or [])
                    + layout.get("stations", []) + layout.get("road_network", {}).get("nodes", []))
        return {
            "engine_id": self.manifest.id,
            "engine_version": self.manifest.version,
            "bundle": bundle,
            "id_map": {
                "cad2sim_to_engine": {b["id"]: b["id"] for b in entities},
                "engine_to_cad2sim": {b["id"]: b["id"] for b in entities},
            },
            "compile_losses": compile_losses,
            "semantic_diffs": semantic_diffs,
        }

    def simulate(self, compiled: dict[str, Any], options: dict[str, Any] | None = None) -> dict[str, Any]:
        opts = options or {}
        bundle = compiled["bundle"]
        strategy = opts["strategy"]
        profile_name = opts.get("profile_name", "baseline")
        service_noise = float(opts.get("service_noise", 0.0))
        max_frames = int(opts.get("max_frames", 200))

        trace = run_simulation(
            bundle["layout"],
            bundle["process"],
            bundle["params"],
            strategy=strategy,
            profile_name=profile_name,
            service_noise=service_noise,
            max_frames=max_frames,
        )
        return {
            "status": "ok",
            "engine_id": self.manifest.id,
            "engine_version": self.manifest.version,
            "trace": trace,
            "kpis": trace.get("kpis", {}),
            "duration_s": float(trace.get("duration_s", trace.get("kpis", {}).get("makespan_sec", 0.0))),
            "seed": int(bundle["params"].get("seed", 0)),
        }
