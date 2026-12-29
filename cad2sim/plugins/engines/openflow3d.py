"""OpenFlow3D 1.0.0 Engine Plugin: scenario compiler, headless runner, and offline HTML builder."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from cad2sim.runtime.contracts import EnginePlugin, PluginError, PluginManifest


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _runner_path() -> Path:
    return Path(__file__).resolve().with_name("openflow3d_runner.mjs")


def _of3d_package_json() -> Path:
    return _repo_root() / "node_modules" / "openflow3d" / "package.json"


def read_openflow3d_package_info() -> dict[str, Any]:
    pkg_path = _of3d_package_json()
    if not pkg_path.is_file():
        return {"installed": False, "version": None, "license": None, "path": str(pkg_path)}
    try:
        raw = json.loads(pkg_path.read_text(encoding="utf-8"))
        return {
            "installed": True,
            "version": raw.get("version"),
            "license": raw.get("license"),
            "path": str(pkg_path),
            "cli_bin": str(_repo_root() / "node_modules" / "openflow3d" / "bin" / "openflow3d.mjs"),
        }
    except Exception:
        return {"installed": False, "version": None, "license": None, "path": str(pkg_path)}


def cad2sim_xy_to_of3d_xz(pt_mm: list[float] | tuple[float, float], unit_m: float = 0.001, elevation_m: float = 0.8) -> list[float]:
    """Convert CAD2Sim 2D (X, Y) in drawing units to OpenFlow3D 3D right-handed Y-up [X_m, Y_elev, -Y_m]."""
    x_m = round(float(pt_mm[0]) * unit_m, 6)
    z_m = round(-float(pt_mm[1]) * unit_m, 6)
    return [x_m, round(float(elevation_m), 6), z_m]


def pitch_to_net_spacing_m(item_pitch_m: float, load_length_m: float) -> float:
    """Convert center-to-center item pitch (m) to OpenFlow3D net gap spacing (m)."""
    return round(max(0.0, float(item_pitch_m) - float(load_length_m)), 6)


class OpenFlow3DEnginePlugin(EnginePlugin):
    manifest = PluginManifest(
        id="engine-openflow3d",
        name="OpenFlow3D 1.0.0 仿真引擎",
        kind="engine",
        version="1.0.0",
        entrypoint="cad2sim.plugins.engines.openflow3d:OpenFlow3DEnginePlugin",
        provides=[
            "engine:openflow3d",
            "sim:conveyor",
            "sim:3d_html",
        ],
        description="基于本地锁定版本 openflow3d@1.0.0 的离散事件仿真与离线 3D HTML 构建适配器。",
    )

    @classmethod
    def check_dependencies(cls) -> tuple[bool, list[str]]:
        missing: list[str] = []
        if not shutil.which("node"):
            missing.append("node (Node.js >= 20.16)")
        if not _of3d_package_json().is_file():
            missing.append("openflow3d@1.0.0 (请运行 npm install)")
        return (len(missing) == 0, missing)

    def capabilities(self) -> dict[str, Any]:
        ok, missing = self.check_dependencies()
        pkg = read_openflow3d_package_info()
        return {
            "engine_id": self.manifest.id,
            "version": pkg.get("version") or self.manifest.version,
            "license": pkg.get("license"),
            "available": ok,
            "missing_dependencies": missing,
            "remediation": (
                "请安装 Node.js >= 20.16 并在仓库根目录运行 npm install 以恢复 openflow3d@1.0.0"
                if not ok
                else ""
            ),
            "modes": ["conveyor"],
            "unit_system": "meters",
            "ground_plane": "3D_XZ_Y_up",
            "spacing_semantics": "net_gap_m (item_pitch_m - load_length_m)",
            "supports": {
                "conveyor_operations": True,
                "tail_pallet_closure": False,
                "dual_line_scheduler": False,
                "rework_loop_and_reject_exit": False,
                "shared_single_lane_mutex": False,
                "vehicle_passing_avoidance": False,
                "offline_3d_html": ok,
                "offline_25d_html": False,
            },
            "uncovered_constraints": [
                "OpenFlow3D 原生 palletizer 节点在有限订单结束时不会自动封托交接尾托（剩余不足整托箱子滞留 inSystem）",
                "OpenFlow3D 不支持双线专用 dual_line 调度器（动态补单/半托寄存召回/预拉余料回库）",
                "OpenFlow3D 连续输送为动态积放与物理占位模型，与原生内核整路径预留模型存在首箱放行和积放语义差异",
            ],
        }

    def compile_scenario(self, bundle: dict[str, Any]) -> dict[str, Any]:
        """Compile CAD2Sim Canonical IR into an OpenFlow3D 1.0.0 scenario with bidirectional ID map."""
        layout = bundle["layout"]
        process = bundle["process"]
        params = bundle["params"]
        rules = process.get("rules", {})
        phy = params.get("physical", {})

        if rules.get("scheduler") == "dual_line":
            raise PluginError(
                "OpenFlow3D 适配器不支持 dual_line 双线调度工艺，禁止静默降级或删除规则；请使用 engine-native。"
            )

        from cad2sim.core.design import process_mode
        if process.get("stages") and process_mode(process) != "conveyor":
            raise PluginError("当前适配器仅支持连续输送，不能省略其他工艺")
        if process.get("mode") not in (None, "auto", "conveyor") or rules.get("mode") not in (None, "auto", "conveyor"):
            raise PluginError("当前适配器只支持串联输送")
        unit_m = float(layout.get("unit_m", 0.001))
        speed_mps = float(phy.get("conveyor_speed_mps", 1.0))
        pitch_m = float(phy.get("item_pitch_m", 0.5))
        load_length_m = float(phy.get("load_length_m", 0.4))
        load_width_m = float(phy.get("load_width_m", 0.3))
        load_height_m = float(phy.get("load_height_m", 0.26))
        spacing_m = pitch_to_net_spacing_m(pitch_m, load_length_m)
        interval_s = round(pitch_m / speed_mps, 6) if speed_mps > 0 else 0.5

        belts = layout.get("conveyors") or layout.get("belts") or []
        if not belts:
            raise PluginError("布局中缺少输送段，无法编译 OpenFlow3D 场景")

        # Follow explicit path order if given, otherwise chain directed belts without auto-snapping
        paths = rules.get("paths", [])
        by_id = {b["id"]: b for b in belts}
        if paths:
            if len(paths) > 1:
                raise PluginError("当前最小 OpenFlow3D 编译仅支持单主干串联路径，多分支请显式提供分流条件")
            ordered_ids = list(paths[0]["segments"])
        else:
            following = {tuple(b["start"]): b for b in belts}
            heads = set(following) - {tuple(b["end"]) for b in belts}
            if len(following) != len(belts) or len(heads) != 1:
                raise PluginError("输送段存在断开、反向或分叉且未声明路径，禁止自动吸附")
            cur = heads.pop()
            ordered_ids = []
            while cur in following:
                b = following.pop(cur)
                ordered_ids.append(b["id"])
                cur = tuple(b["end"])
            if following:
                raise PluginError("输送段存在未连接的孤立片段，禁止自动吸附")

        if (len(ordered_ids) != len(belts) or len(set(ordered_ids)) != len(belts)
                or set(ordered_ids) != set(by_id)
                or any(by_id[a]["end"] != by_id[b]["start"] for a, b in zip(ordered_ids, ordered_ids[1:]))):
            raise PluginError("路径遗漏、重复或方向断开，无法编译为串联场景")
        ops_by_seg: dict[str, list[dict[str, Any]]] = {}
        for op in rules.get("operations", []):
            if op.get("pauses"):
                raise PluginError("当前 OpenFlow3D 适配器不能执行工位停机计划")
            after = op["after"]
            if isinstance(after, int) and not 1 <= after <= len(ordered_ids):
                raise PluginError("工序位置超出输送段范围")
            seg_id = ordered_ids[after - 1] if isinstance(after, int) else after
            if seg_id not in by_id:
                raise PluginError(f"工序 {op['name']} 引用了不存在的输送段 {seg_id}")
            if op.get("rework"):
                raise PluginError(
                    f"工序 {op['name']} 含返工循环规则，当前 OpenFlow3D 最小适配器不支持该工艺，禁止静默删除"
                )
            ops_by_seg.setdefault(seg_id, []).append(op)

        demand = params.get("demand", {})
        orders = [o for o in demand.get("orders", []) if o.get("flow", "pick") == "pick"]
        total_boxes = sum(int(o["boxes"]) for o in orders) if orders else int(demand.get("target_pick_boxes", 10))
        duration_s = float(params.get("shift_hours", 1.0)) * 3600.0


        cad2sim_to_of3d: dict[str, str] = {}
        of3d_to_cad2sim: dict[str, str] = {}
        nodes: list[dict[str, Any]] = []

        first_belt_of3d = f"belt_{ordered_ids[0]}"
        nodes.append(
            {
                "type": "source",
                "id": "src_in",
                "output": first_belt_of3d,
                "interval": interval_s,
                "limit": total_boxes,
                "load": {"length": load_length_m, "width": load_width_m, "height": load_height_m},
            }
        )

        # Pre-compute node chain so each track/station knows its exact next node ID
        chain_items: list[tuple[str, str, Any]] = []
        for idx, seg_id in enumerate(ordered_ids):
            t_id = f"belt_{seg_id}"
            cad2sim_to_of3d[seg_id] = t_id
            of3d_to_cad2sim[t_id] = seg_id
            chain_items.append(("track", t_id, by_id[seg_id]))
            for op_i, op in enumerate(ops_by_seg.get(seg_id, [])):
                op_key = op.get("id") or op["name"]
                st_id = f"st_{idx + 1}_{op_i + 1}"
                if op_key in cad2sim_to_of3d:
                    raise PluginError("工序编号重复，请提供独立工序 ID")
                cad2sim_to_of3d[op_key] = st_id
                of3d_to_cad2sim[st_id] = op["name"]
                chain_items.append(("station", st_id, (op, by_id[seg_id]["end"])))

        for i, (kind, node_id, payload) in enumerate(chain_items):
            next_id = chain_items[i + 1][1] if i + 1 < len(chain_items) else "sink"
            if kind == "track":
                start_3d = cad2sim_xy_to_of3d_xz(payload["start"], unit_m=unit_m)
                end_3d = cad2sim_xy_to_of3d_xz(payload["end"], unit_m=unit_m)
                nodes.append(
                    {
                        "type": "track",
                        "id": node_id,
                        "path": {"start": start_3d, "segments": [{"to": end_3d}]},
                        "speed": speed_mps,
                        "spacing": spacing_m,
                        "exits": [next_id],
                    }
                )
            else:
                op, end_pt = payload
                pos_3d = cad2sim_xy_to_of3d_xz(end_pt, unit_m=unit_m)
                nodes.append(
                    {
                        "type": "station",
                        "id": node_id,
                        "position": pos_3d,
                        "processTime": float(op["seconds"]),
                        "capacity": int(op.get("parallel", 1)),
                        "output": next_id,
                        "operator": "none",
                    }
                )

        nodes.append({"type": "sink", "id": "sink"})

        scenario = {
            "version": 1,
            "name": bundle.get("project", {}).get("name", "CAD2Sim OpenFlow3D 场景"),
            "duration": duration_s,
            "dt": 0.01,
            "nodes": nodes,
            "kpis": [{"name": "已交接箱数", "count": "sink.consumed"}],
        }

        semantic_diffs = [
            f"单位换算：CAD2Sim 内部 {unit_m} m/单位 -> OpenFlow3D 米制 3D 地面坐标 [X, 0.8, -Y]",
            f"间距换算：中心距 {pitch_m} m - 箱长 {load_length_m} m -> 净距 spacing={spacing_m} m",
            "首箱时刻：OpenFlow3D 可在零时刻生成首箱，原生输送在放行后一个箱距节拍入线",
            "阻塞语义：OpenFlow3D 采用段内物理占位与下游阻塞；原生内核采用入口整路径预留，两者绝对完工秒数可能存在差异",
        ]
        compile_losses: list[str] = []
        if any(o.get("release_minute", 0) or o.get("release_s", 0) or o.get("release_time_s", 0) for o in orders):
            compile_losses.append("当前适配器不支持逐单定时放行")
        if pitch_m < load_length_m:
            compile_losses.append("中心距小于箱长，无法按原箱距编译")
        if any(len(v) > 1 for v in ops_by_seg.values()):
            compile_losses.append("同一输送段存在多个重合工位，请先明确工位坐标")
        if len(orders) > 1:
            compile_losses.append("当前适配器无法保留多订单身份与分配")
        if rules.get("require_tail_pallet_closure"):
            compile_losses.append(
                "项目要求有限订单结束时交接尾托，但 OpenFlow3D 原生 palletizer 不支持尾托自动封托"
            )

        return {
            "engine_id": self.manifest.id,
            "engine_version": read_openflow3d_package_info().get("version") or "1.0.0",
            "scenario": scenario,
            "id_map": {
                "order_id": orders[0].get("order_id", "") if len(orders) == 1 else "",
                "sku": orders[0].get("sku", "") if len(orders) == 1 else "",
                "cad2sim_to_engine": cad2sim_to_of3d,
                "engine_to_cad2sim": of3d_to_cad2sim,
                "cad2sim_to_of3d": cad2sim_to_of3d,
                "of3d_to_cad2sim": of3d_to_cad2sim,
            },
            "conversions": {
                "unit_m": unit_m,
                "pitch_m": pitch_m,
                "load_length_m": load_length_m,
                "net_spacing_m": spacing_m,
            },
            "compile_losses": compile_losses,
            "semantic_diffs": semantic_diffs,
        }

    def run_raw_scenario(
        self,
        scenario: dict[str, Any],
        *,
        seed: int = 1,
        duration_s: float | None = None,
        timeout_s: int = 60,
    ) -> dict[str, Any]:
        """Run an OpenFlow3D scenario JSON directly via local Node runner."""
        ok, missing = self.check_dependencies()
        if not ok:
            raise PluginError(f"OpenFlow3D 不可用，缺少依赖：{', '.join(missing)}")
        node_bin = shutil.which("node")
        with tempfile.TemporaryDirectory(prefix="cad2sim_of3d_") as tmp:
            sc_path = Path(tmp) / "scenario.json"
            sc_path.write_text(json.dumps(scenario, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd = [node_bin, str(_runner_path()), "run", str(sc_path), "--seed", str(int(seed))]
            if duration_s is not None:
                cmd.extend(["--duration", str(float(duration_s))])
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, encoding="utf-8")
            except subprocess.TimeoutExpired as exc:
                return {
                    "status": "timeout",
                    "engine_id": self.manifest.id,
                    "error": f"OpenFlow3D 运行超时（>{timeout_s}s）",
                    "stderr": str(exc.stderr or ""),
                }
            if not proc.stdout.strip():
                return {
                    "status": "failed",
                    "engine_id": self.manifest.id,
                    "exit_code": proc.returncode,
                    "error": proc.stderr.strip() or "OpenFlow3D runner produced empty output",
                }
            try:
                res = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                raise PluginError(f"OpenFlow3D 返回非 JSON 数据：{proc.stderr.strip() or proc.stdout[:200]}") from exc
            res["exit_code"] = proc.returncode
            if proc.stderr.strip():
                res["stderr"] = proc.stderr.strip()
            return res

    def simulate(self, compiled: dict[str, Any], options: dict[str, Any] | None = None) -> dict[str, Any]:
        opts = options or {}
        seed = int(opts.get("seed", 1))
        duration_s = opts.get("duration_s")
        timeout_s = int(opts.get("timeout_s", 60))
        res = self.run_raw_scenario(compiled["scenario"], seed=seed, duration_s=duration_s, timeout_s=timeout_s)
        res["id_map"] = compiled.get("id_map", {})
        res["scenario"] = compiled["scenario"]
        return res

    def compare_scenarios(
        self,
        scenario_a: dict[str, Any],
        scenario_b: dict[str, Any],
        *,
        seed: int = 1,
        duration_s: float | None = None,
    ) -> dict[str, Any]:
        ok, missing = self.check_dependencies()
        if not ok:
            raise PluginError(f"OpenFlow3D 不可用，缺少依赖：{', '.join(missing)}")
        node_bin = shutil.which("node")
        with tempfile.TemporaryDirectory(prefix="cad2sim_of3d_cmp_") as tmp:
            pa = Path(tmp) / "a.json"
            pb = Path(tmp) / "b.json"
            pa.write_text(json.dumps(scenario_a, ensure_ascii=False, indent=2), encoding="utf-8")
            pb.write_text(json.dumps(scenario_b, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd = [node_bin, str(_runner_path()), "compare", str(pa), str(pb), "--seed", str(int(seed))]
            if duration_s is not None:
                cmd.extend(["--duration", str(float(duration_s))])
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90, encoding="utf-8")
            if not proc.stdout.strip():
                raise PluginError(proc.stderr.strip() or "OpenFlow3D compare returned empty output")
            return json.loads(proc.stdout)

    def build_offline_html(
        self,
        scenario: dict[str, Any],
        out_html_path: Path,
        *,
        title: str = "CAD2Sim OpenFlow3D 仿真",
    ) -> dict[str, Any]:
        ok, missing = self.check_dependencies()
        if not ok:
            raise PluginError(f"OpenFlow3D 不可用，缺少依赖：{', '.join(missing)}")
        node_bin = shutil.which("node")
        out_html_path = Path(out_html_path)
        out_html_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="cad2sim_of3d_html_") as tmp:
            sc_path = Path(tmp) / "scenario.json"
            sc_path.write_text(json.dumps(scenario, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd = [
                node_bin,
                str(_runner_path()),
                "build_html",
                str(sc_path),
                str(out_html_path),
                "--title",
                title,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90, encoding="utf-8")
            if not proc.stdout.strip():
                raise PluginError(proc.stderr.strip() or "OpenFlow3D build_html returned empty output")
            return json.loads(proc.stdout)
