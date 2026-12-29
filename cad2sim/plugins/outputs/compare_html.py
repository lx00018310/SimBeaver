"""Built-in Offline Experiment Comparison & 2.5D Candidate Replay Output Plugin (P9)."""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cad2sim.core import experiments as exp
from cad2sim.core import model
from cad2sim.kernel.optimization import compare_experiment
from cad2sim.plugins.outputs.html_bundle import HtmlBundlePlugin
from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


class CompareHtmlPlugin(OutputPlugin):
    manifest = PluginManifest(
        id="compare-html",
        name="Single-File Offline Experiment Comparison & 2.5D Replay HTML Deliverable",
        kind="output",
        version="1.0.0",
        entrypoint="cad2sim.plugins.outputs.compare_html:CompareHtmlPlugin",
        builtin=True,
        description="将冻结实验的多方案分层对比、Pareto 选集、瓶颈诊断与 2.5D 原图交互回放打包为工程根目录单文件离线 HTML。",
    )

    def deliver(self, bundle: dict[str, Any], trace: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        static_dir = Path(__file__).resolve().parents[2] / "gui" / "static"
        html_src = (static_dir / "compare_25d.html").read_text(encoding="utf-8")
        renderer_js = (static_dir / "generic_25d.js").read_text(encoding="utf-8")

        inject_renderer = f"<script>\n{renderer_js}\n</script>"
        payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        inject_data = f"<script>window.__CAD2SIM_COMPARE__ = {payload};</script>"
        bundled = html_src.replace("<!--__RENDERER_25D__-->", inject_renderer).replace(
            "<!--__DATA_BOOTSTRAP__-->", inject_data
        )
        target = out_dir / "cad2sim_compare.html"
        target.write_text(bundled, encoding="utf-8")
        return {
            "ok": True,
            "html_path": str(target),
            "size_kb": round(target.stat().st_size / 1024.0, 1),
        }


def _verify_attempt_integrity(ws, edir: Path, att_rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Verify persisted trace & audit files match recorded trace_digest before publishing any HTML!"""
    trace, audit, diag = exp.verify_attempt_files(ws, edir, att_rec)
    if any(att_rec["metrics"].get(key) != value for key, value in diag["metrics"].items()):
        raise ValueError("对比指标与封存诊断不一致")
    return trace, audit, diag


def _publication_guard(ws, experiment_id, spec, state, attempt_ids):
    def verify():
        if exp.load_experiment_state(ws, experiment_id) != state or exp.load_experiment_spec(ws, experiment_id) != spec:
            raise ValueError("导出期间实验已变化，请重新导出")
        exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
        edir = exp.experiment_dir(ws, experiment_id)
        for aid in attempt_ids:
            _verify_attempt_integrity(ws, edir, state["attempts"][aid])
    return verify


def deliver_experiment_compare(
    hub,
    experiment_id: str,
    *,
    max_embed_mb: float = 40.0,
    conflict_policy: str = "reject",
    embed_candidate_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Update the comparison page of the shared offline file."""
    ws = hub.ws
    edir = exp.experiment_dir(ws, experiment_id)
    spec = exp.load_experiment_spec(ws, experiment_id)
    state = exp.load_experiment_state(ws, experiment_id)
    snapshot = exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])
    cmp = compare_experiment(hub, experiment_id, persist=state["status"] != "archived")

    # Order priority for embedding full 2.5D replays within byte budget
    priority_ids: list[str] = []
    if embed_candidate_ids:
        for cid in embed_candidate_ids:
            if cid and cid not in priority_ids:
                priority_ids.append(cid)
    else:
        for cid in [
            cmp["baseline_candidate_id"],
            (cmp["recommendations"].get("recommended") or {}).get("candidate_id"),
            (cmp["recommendations"].get("fastest") or {}).get("candidate_id"),
            (cmp["recommendations"].get("min_resource_feasible") or {}).get("candidate_id"),
            *(cmp["pareto"].get("feasible_pareto_ids") or []),
            *(cmp["pareto"].get("all_valid_pareto_ids") or []),
            *(r["candidate_id"] for r in cmp["ranked_valid_candidates"]),
        ]:
            if cid and cid not in priority_ids:
                priority_ids.append(cid)

    underlays = {}
    max_embed_bytes = int(max(0.001, float(max_embed_mb)) * 1024 * 1024)
    embedded_replays: dict[str, dict[str, Any]] = {}
    diagnoses: dict[str, dict[str, Any]] = {}
    checked = [aid for aid, row in state["attempts"].items() if row["status"] == "ok"]
    required = {cmp["baseline_candidate_id"], (cmp["recommendations"].get("recommended") or {}).get("candidate_id")}
    omitted: list[dict[str, Any]] = []
    used_bytes = 0

    for cid in priority_ids:
        if cid in embedded_replays:
            continue
        cand = state["candidates"].get(cid)
        if not cand or cand.get("status") != "completed":
            continue
        # Pick primary (first scenario, first seed) attempt for replay
        sc0 = cand["scenarios"][0]
        sd0 = int(cand["seeds"][0])
        aid = f"att-{cid}-{sc0}-s{sd0}"
        att_rec = state["attempts"].get(aid)
        if not att_rec or att_rec.get("status") != "ok":
            continue

        # Strict pre-publish integrity verification (raises ValueError on tamper/mismatch!)
        tr_full, _aud, diag = _verify_attempt_integrity(ws, edir, att_rec)
        if diag:
            diagnoses[cid] = {
                "drilldown": diag.get("drilldown") or diag.get("drilldowns") or {},
                "findings": diag.get("findings") or [],
                "capacity_analysis": diag.get("capacity_analysis") or diag.get("capacity_bounds") or {},
            }

        snap_used = tr_full.get("snapshot") or {}
        layout_used = snap_used.get("layout") or snapshot["layout"]
        params_used = snap_used.get("params") or snapshot["effective_params"]
        layout_dig = model.digest(layout_used)
        # Strip heavy nested snapshot inside trace copy for clean single-layer embedding
        clean_trace = {k: v for k, v in tr_full.items() if k != "snapshot"}

        report = clean_trace.get("geometry_check") or snapshot.get("geometry_check") or {}
        key = (layout_dig, model.digest(report))
        if key not in underlays:
            underlays[key] = hub.underlay(layout_used, report)
        entry = {
            "candidate_id": cid,
            "attempt_id": aid,
            "run_id": att_rec["run_id"],
            "trace_digest": att_rec["trace_digest"],
            "layout_digest": layout_dig,
            "layout": layout_used,
            "underlay": underlays[key],
            "params": params_used,
            "geometry_check": report,
            "trace": clean_trace,
        }
        est_size = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        # Always include baseline + at least first recommended even if large; enforce budget on subsequent ones
        if cid not in required and embedded_replays and (used_bytes + est_size) > max_embed_bytes:
            omitted.append(
                {
                    "candidate_id": cid,
                    "attempt_id": aid,
                    "estimated_mb": round(est_size / 1048576.0, 2),
                    "reason": f"超出对比页内嵌体积预算 {max_embed_mb} MB，请按需单候选导出",
                }
            )
            continue
        embedded_replays[cid] = entry
        used_bytes += est_size

    if not embedded_replays:
        raise ValueError("实验尚无通过独立审查的有效候选回放，拒绝发布对比页面")

    manifest = ws.load_manifest()
    compare_payload = {
        "standalone": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": {"id": ws.root.name, "name": manifest.get("name", ws.root.name)},
        "spec": spec,
        "comparison": cmp,
        "diagnoses": diagnoses,
        "embedded_replays": embedded_replays,
        "omitted_replay_candidates": omitted,
        "embed_budget_mb": round(float(max_embed_mb), 2),
        "embedded_size_mb": round(used_bytes / 1048576.0, 2),
    }

    plugin = CompareHtmlPlugin()
    staging_root = edir / "artifacts"
    staging_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging_root, prefix="_stage_cmp_") as tmp_stage:
        rendered = plugin.deliver(compare_payload, {}, Path(tmp_stage))
        pub = ws.publish_html(
            rendered["html_path"],
            kind="experiment-compare",
            verify_under_lock=_publication_guard(ws, experiment_id, spec, state, checked),
            experiment_id=experiment_id,
            model_revision=spec["base_revision"],
            source_key=spec.get("source_key"),
            audit_status="pass",
            conflict_policy=conflict_policy,
            extra_meta={
                "comparison_id": cmp["comparison_id"],
                "embedded_candidates": list(embedded_replays.keys()),
                "omitted_candidates": [o["candidate_id"] for o in omitted],
                "embed_budget_mb": round(float(max_embed_mb), 2),
            },
        )
    return {
        "ok": True,
        "experiment_id": experiment_id,
        "comparison_id": cmp["comparison_id"],
        "html_path": pub["path"],
        "filename": pub["filename"],
        "page_id": pub["page_id"],
        "sha256": pub["sha256"],
        "size_bytes": pub["size_bytes"],
        "size_mb": round(pub["size_bytes"] / 1048576.0, 2),
        "embedded_candidates": list(embedded_replays.keys()),
        "omitted_replay_candidates": omitted,
        "backup_path": pub.get("backup_path"),
    }


def deliver_single_candidate(
    hub,
    experiment_id: str,
    candidate_id: str,
    *,
    scenario_id: str | None = None,
    seed: int | None = None,
    conflict_policy: str = "reject",
) -> dict[str, Any]:
    """Add one verified candidate page while preserving the main replay."""
    ws = hub.ws
    edir = exp.experiment_dir(ws, experiment_id)
    spec = exp.load_experiment_spec(ws, experiment_id)
    state = exp.load_experiment_state(ws, experiment_id)
    snapshot = exp.load_snapshot(ws, experiment_id, spec["snapshot_digest"])

    cand = state["candidates"].get(candidate_id)
    if not cand:
        raise ValueError(f"实验中不存在候选 {candidate_id}")
    if cand.get("status") != "completed":
        raise ValueError(f"候选 {candidate_id} 状态为 {cand.get('status')}，不可导出有效回放")

    sc = scenario_id or cand["scenarios"][0]
    sd = int(seed if seed is not None else cand["seeds"][0])
    aid = f"att-{candidate_id}-{sc}-s{sd}"
    att_rec = state["attempts"].get(aid)
    if not att_rec or att_rec.get("status") != "ok":
        raise ValueError(f"未找到候选 {candidate_id} 在 ({sc}, seed={sd}) 的有效尝试记录")

    tr_full, _aud, _diag = _verify_attempt_integrity(ws, edir, att_rec)
    snap_used = tr_full.get("snapshot") or {}
    layout_used = snap_used.get("layout") or snapshot["layout"]
    process_used = snap_used.get("process") or snapshot["process"]
    params_used = snap_used.get("params") or snapshot["effective_params"]
    clean_trace = {k: v for k, v in tr_full.items() if k != "snapshot"}

    underlay = hub.underlay(layout_used, clean_trace.get("geometry_check") or snapshot.get("geometry_check") or {})

    manifest = ws.load_manifest()
    bundle = {
        "project": {
            "id": ws.root.name,
            "name": f"{manifest.get('name', ws.root.name)} · 实验候选 {candidate_id}",
            "experiment_id": experiment_id,
            "candidate_id": candidate_id,
        },
        "sources": manifest.get("sources", []),
        "layout": layout_used,
        "underlay": underlay,
        "process": process_used,
        "params": params_used,
        "ledger": snapshot.get("ledger") or {"requirements": [], "questions": []},
        "warnings": list(snapshot.get("warnings") or [])
        + [f"本页面为实验 {experiment_id} 候选 {candidate_id} 独立回放，尚未正式采纳"],
        "profiles": [sc],
        "profile_comparison": [],
        "cad_diff": None,
    }

    plugin = HtmlBundlePlugin()
    staging_root = edir / "artifacts"
    staging_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging_root, prefix="_stage_cand_") as tmp_stage:
        rendered = plugin.deliver(bundle, clean_trace, Path(tmp_stage))
        pub = ws.publish_html(
            rendered["html_path"],
            kind="experiment-candidate",
            verify_under_lock=_publication_guard(ws, experiment_id, spec, state, [aid]),
            run_id=att_rec["run_id"],
            experiment_id=experiment_id,
            candidate_id=candidate_id,
            model_revision=spec["base_revision"],
            source_key=spec.get("source_key"),
            audit_status="pass",
            conflict_policy=conflict_policy,
            extra_meta={
                "attempt_id": aid,
                "trace_digest": att_rec["trace_digest"],
                "scenario_id": sc,
                "seed": sd,
            },
        )
    return {
        "ok": True,
        "experiment_id": experiment_id,
        "candidate_id": candidate_id,
        "attempt_id": aid,
        "run_id": att_rec["run_id"],
        "html_path": pub["path"],
        "filename": pub["filename"],
        "page_id": pub["page_id"],
        "sha256": pub["sha256"],
        "size_bytes": pub["size_bytes"],
        "backup_path": pub.get("backup_path"),
    }
