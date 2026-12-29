"""Tool definitions and handlers for the `delivery` domain."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import jsonschema

from cad2sim.core import changes, model
from cad2sim.core.experiments import ExperimentError
from cad2sim.core.validator import validate_document
from cad2sim.core.workspace import DeliveryConflictError
from cad2sim.runtime.contracts import CAD2SIM_API_VERSION, PluginError
from cad2sim.runtime.registry import PluginRegistry, create_default_registry


from cad2sim.runtime.tool_defs._common import (
    LEGACY_TOOL_ZH_METADATA,
    error_response,
    ok_response,
    probe_environment,
)

class DeliveryHandlersMixin:
    def _handle_deliver_run(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        import tempfile

        hub = self._resolve_hub(args, ctx)
        fmt = args["output_format"]
        rid = args.get("run_id")
        conflict_policy = args.get("conflict_policy", "reject")
        if fmt == "openflow3d-html":
            trace = hub.ws.load_run_trace(rid) if rid else None
            if not trace or trace.get("engine") != "engine-openflow3d":
                return error_response("failed", "导出 OpenFlow3D 离线 HTML 需要指定有效的 engine-openflow3d run_id", "missing_of3d_run")
            from cad2sim.quality.geometry import check_run
            geometry = check_run(trace)
            result = trace["openflow3d_result"]
            if (result.get("status") != "ok" or result.get("openflow_check", {}).get("status") not in ("pass", "warn")
                    or trace.get("run_id") != rid or not trace.get("events")):
                return error_response("failed", "指定运行未通过审查", "invalid_run")
            if result.get("seed") != 1:
                return error_response("unsupported", "独立页面无法指定非默认种子", "unsupported_build_seed")
            eng = self.registry.get("engine-openflow3d")
            hub.ws.ensure_dirs()
            with tempfile.TemporaryDirectory(dir=hub.ws.out_dir, prefix=".stage-of3d-") as stage_dir:
                staged_html = Path(stage_dir) / f"{trace['run_id']}_openflow3d.html"
                res = eng.build_offline_html(trace["scenario"], staged_html, title=trace["scenario"].get("name", "CAD2Sim 3D"))
                if res.get("status") != "ok":
                    return error_response("failed", f"OpenFlow3D HTML 构建失败：{res.get('stderr') or res.get('error')}", "of3d_html_failed")
                published = hub.ws.publish_html(
                    staged_html,
                    "openflow3d-html",
                    run_id=trace["run_id"],
                    model_revision=trace.get("model_revision"),
                    source_key=model.source_key(hub.ws),
                    audit_status=result["openflow_check"]["status"],
                    conflict_policy=conflict_policy,
                )
            out_path = Path(published["path"])
            data = {
                "run_id": trace["run_id"],
                "output_path": str(out_path),
                "geometry_check": geometry,
                "bytes": published["size_bytes"],
                "delivery_sha256": published["sha256"],
            }
            if "backup_path" in published:
                data["backup_path"] = published["backup_path"]
            return ok_response(
                f"已导出离线 3D HTML：{out_path.name}",
                data,
                artifacts=[{"kind": "openflow3d_html", "path": str(out_path)}],
                run_id=trace["run_id"],
            )
        result = hub.deliver(fmt, run_id=rid, allow_simulate=False, conflict_policy=conflict_policy)
        return ok_response(f"已导出 {fmt}", {"delivery": result}, run_id=rid)

    def _handle_migrate_deliverables(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        res = hub.ws.migrate_legacy_deliverable(
            filename=args.get("filename", "cad2sim_offline.html"),
            cleanup_legacy=bool(args.get("cleanup_legacy", False)),
            conflict_policy=args.get("conflict_policy", "reject"),
        )
        if not res.get("migrated") and not res.get("already_current"):
            return error_response(
                "needs_input",
                res.get("reason", "旧交付无法自动核验迁移，已保留原件"),
                "migration_unverified",
                target=res.get("filename", ""),
                data=res,
            )
        msg = (
            f"交付物 {res['filename']} 已位于工程根目录且字节一致"
            if res.get("already_current")
            else f"已将核验通过的 {res['filename']} 迁移至工程根目录"
        )
        return ok_response(msg, res, run_id=res.get("run_id"), effective_revision=res.get("model_revision"))

def register(catalog) -> None:
    catalog.register(
        {
            "tool_id": "deliver_run",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "按运行编号导出交付物",
            "description_zh": "基于已存在的 run_id 导出工程根目录单文件离线 HTML（html-bundle/report-html/openflow3d-html）或内部 2.5D 结构化回放（web-25d），无结果时拒绝悄悄重算。",
            "scope": "run",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "required": ["output_format"],
                "properties": {
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "output_format": {
                        "type": "string",
                        "enum": ["web-25d", "html-bundle", "report-html", "openflow3d-html"],
                    },
                    "conflict_policy": {
                        "type": "string",
                        "enum": ["reject", "overwrite", "backup_and_replace"],
                    },
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_deliver_run,
    )

    catalog.register(
        {
            "tool_id": "migrate_deliverables",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "迁移旧工程正式 HTML 至根目录",
            "description_zh": "显式核验旧工程 .cad2sim/out/ 下的正式 HTML 与审查记录，通过后原样发布到工程根目录并核对字节摘要，不扫描或删除任意文件。",
            "scope": "project",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "filename": {"type": "string", "minLength": 1},
                    "cleanup_legacy": {"type": "boolean"},
                    "conflict_policy": {
                        "type": "string",
                        "enum": ["reject", "overwrite", "backup_and_replace"],
                    },
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_migrate_deliverables,
    )

