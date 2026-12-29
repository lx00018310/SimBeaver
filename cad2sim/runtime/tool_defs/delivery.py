"""Tool definitions and handlers for the `delivery` domain."""

from __future__ import annotations

from typing import Any
from tempfile import TemporaryDirectory

from cad2sim.core.offline import FILENAME
from pathlib import Path

from cad2sim.core import model

from cad2sim.runtime.tool_defs._common import (
    error_response,
    ok_response,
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
            def verify_trace():
                if hub.ws.load_run_trace(rid) != trace:
                    raise ValueError("导出期间运行记录已变化")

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
                    verify_under_lock=verify_trace,
                    conflict_policy=conflict_policy,
                )
            out_path = Path(published["path"])
            data = {
                "run_id": trace["run_id"],
                "delivery": published,
                "output_path": str(out_path),
                "geometry_check": geometry,
                "bytes": published["size_bytes"],
                "page_id": published["page_id"],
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
        path = result.get("html_path") or result.get("report_path") or result["payload_path"]
        data = {"delivery": result, "output_path": path, "run_id": result["run_id"]}
        for key in ("page_id", "delivery_sha256", "backup_path"):
            if key in result:
                data[key] = result[key]
        return ok_response(f"已导出 {fmt}", data, run_id=result["run_id"], artifacts=[{"kind": fmt, "path": path}])

    def _handle_migrate_deliverables(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        hub = self._resolve_hub(args, ctx)
        if args.get("consolidate_root"):
            if any(k in args for k in ("filename", "cleanup_legacy", "conflict_policy")):
                raise ValueError("合并根目录只接受 consolidate_root，不能指定旧文件迁移参数")
            res = hub.ws.consolidate_deliveries()
            return ok_response("已核验工程单文件交付", res)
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

    def _resolve_html_path(self, raw_path: str, args: dict[str, Any], ctx: dict[str, Any]) -> Path:
        root = self._resolve_hub(args, ctx).ws.root
        path = (root / raw_path).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() != ".html" or ":" in path.name:
            raise ValueError("仅允许访问工程内的 HTML 文件")
        return path

    def _handle_compose_report_html(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.gui.light_ui import (
            extract_portal_pages,
            render_light_page,
            render_light_portal,
            validate_light_ui_html,
        )

        out_path = self._resolve_html_path(args["output_path"], args, ctx)
        hub = self._resolve_hub(args, ctx)
        if out_path != hub.ws.delivery_target(FILENAME):
            raise ValueError(f"正式交付路径必须为工程根目录的 {FILENAME}")
        signature = hub.signature()
        title = str(args.get("title") or "CAD2Sim 报告")
        subtitle = str(args.get("subtitle") or "")
        extra_css = str(args.get("extra_css") or "")
        extra_js = str(args.get("extra_js") or "")
        tabs = args.get("tabs")
        sections = args.get("sections")

        if tabs:
            source_pages_by_title: dict[str, dict[str, Any]] = {}
            source_pages_list: list[dict[str, Any]] = []
            src_portal_arg = args.get("source_portal_path")
            if src_portal_arg:
                src_portal_path = self._resolve_html_path(src_portal_arg, args, ctx)
                if not src_portal_path.is_file():
                    return error_response("failed", f"源离线报告不存在：{src_portal_path}", "source_portal_missing")
                source_pages_list = extract_portal_pages(src_portal_path.read_text(encoding="utf-8"))
                for sp in source_pages_list:
                    name = str(sp.get("title", ""))
                    source_pages_by_title[name] = None if name in source_pages_by_title else sp

            built_pages: list[dict[str, Any]] = []
            for idx, tab in enumerate(tabs):
                tab_title = str(tab.get("title") or f"页面 {idx + 1}")
                tab_id = str(tab.get("id") or f"tab-{idx + 1}")
                tab_kind = str(tab.get("kind") or "custom")
                if tab.get("sections"):
                    tab_html = render_light_page(
                        title=tab_title,
                        subtitle=str(tab.get("subtitle") or ""),
                        sections=tab["sections"],
                        extra_css=str(tab.get("extra_css") or ""),
                        extra_js=str(tab.get("extra_js") or ""),
                        doc_title=f"{tab_title} · {title}",
                    )
                elif tab.get("source_portal_tab") is not None:
                    ref = tab["source_portal_tab"]
                    matched = None
                    if isinstance(ref, int) and 0 <= ref < len(source_pages_list):
                        matched = source_pages_list[ref]
                    elif isinstance(ref, str) and ref in source_pages_by_title:
                        matched = source_pages_by_title[ref]
                    if not matched:
                        return error_response(
                            "failed",
                            f"在 source_portal_path 中未找到页签：{ref}",
                            "source_tab_not_found",
                        )
                    tab_html = matched["html"]
                    tab_kind = str(tab.get("kind") or matched.get("kind") or "preserved")
                elif tab.get("raw_html"):
                    tab_html = str(tab["raw_html"])
                else:
                    return error_response(
                        "failed",
                        f"页签 '{tab_title}' 必须提供 sections、source_portal_tab 或 raw_html 之一",
                        "invalid_tab_spec",
                    )
                built_pages.append({"id": tab_id, "title": tab_title, "kind": tab_kind, "html": tab_html})

            final_html = render_light_portal(built_pages, title=title)
        elif sections:
            final_html = render_light_page(
                title=title,
                subtitle=subtitle,
                sections=sections,
                extra_css=extra_css,
                extra_js=extra_js,
            )
        else:
            return error_response("failed", "必须提供 sections（单页模式）或 tabs（多页签门户模式）", "missing_content_spec")

        check = validate_light_ui_html(final_html)
        if not check["ok"]:
            return error_response(
                "failed",
                f"视觉规范校验未通过（共 {check['issue_count']} 项违规），已阻止写入：{check['issues'][0]['message']}",
                "ui_contract_violation",
                data={"validation": check},
            )

        def verify():
            if signature != hub.signature():
                raise ValueError("组装期间工程已变化，请重新生成")

        with TemporaryDirectory() as folder:
            staged = Path(folder) / FILENAME
            staged.write_text(final_html, encoding="utf-8")
            delivery = hub.ws.publish_html(staged, "analysis", source_key=signature, verify_under_lock=verify)

        return ok_response(
            f"已按 CAD2Sim 浅色视觉规范生成 HTML：{out_path.name}",
            {
                "delivery": delivery,
                "output_path": str(out_path),
                "size_kb": round(out_path.stat().st_size / 1024.0, 1),
                "validation": check,
            },
            artifacts=[{"kind": "report_html", "path": str(out_path)}],
        )

    def _handle_check_html_ui(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.gui.light_ui import validate_light_ui_html

        target = self._resolve_html_path(args["html_path"], args, ctx)
        if not target.is_file():
            return error_response("failed", f"待校验 HTML 文件不存在：{target}", "html_not_found")
        check = validate_light_ui_html(target.read_text(encoding="utf-8"))
        return ok_response(
            f"已检查 {len(check['checked_tabs'])} 个页面，发现 {check['issue_count']} 项问题",
            {"html_path": str(target), "validation": check,
             "checks": [{"id": "html_ui", "status": "pass" if check["ok"] else "fail", "issues": check["issues"]}]},
        )


def register(catalog) -> None:
    sections = {"type": "array", "minItems": 1, "items": {
        "type": "object", "required": ["title"],
        "properties": {"title": {"type": "string", "minLength": 1}, "body_html": {"type": "string"},
                       "hero": {"type": "object", "properties": {
                           "chips": {"type": "array", "items": {"type": "object"}}}}}}}
    tabs = {"type": "array", "minItems": 1, "items": {
        "type": "object", "oneOf": [{"required": [k]} for k in ("sections", "source_portal_tab", "raw_html")],
        "properties": {"sections": sections, "raw_html": {"type": "string", "minLength": 1},
                       "source_portal_tab": {"type": ["integer", "string"], "minimum": 0}}}}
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
            "output_schema": {"type": "object", "required": ["output_path", "delivery", "run_id"]},
        },
        catalog._handle_deliver_run,
    )

    catalog.register(
        {
            "tool_id": "compose_report_html",
            "version": "1.0.0",
            "provider": "cad2sim.gui",
            "kind": "standard",
            "title_zh": "按浅色视觉规范组装离线 HTML 报告",
            "description_zh": "强约束页面外壳与正文视觉层（黑字浅底、仅绿/红双强调色、全页纵向滚动、独立圆角矩形板块框、统一标题层级），同时对内容维度零限制；图纸与建模图形（<svg>/<canvas> 及 .cad-figure / data-cad-visual='true' 容器）自动豁免浅底与双色限制，以图纸最佳清晰度为准；仅发布到工程根目录 cad2sim_offline.html 的图形分析页。",
            "scope": "project",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "required": ["output_path"],
                "oneOf": [{"required": ["tabs"]}, {"required": ["sections"]}],
                "properties": {
                    "project_id": {"type": "string"},
                    "output_path": {"type": "string", "minLength": 1},
                    "title": {"type": "string"},
                    "subtitle": {"type": "string"},
                    "source_portal_path": {"type": "string"},
                    "sections": sections,
                    "tabs": tabs,
                    "extra_css": {"type": "string"},
                    "extra_js": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["output_path", "delivery", "validation"]},
        },
        catalog._handle_compose_report_html,
    )

    catalog.register(
        {
            "tool_id": "check_html_ui",
            "version": "1.0.0",
            "provider": "cad2sim.gui",
            "kind": "check",
            "title_zh": "校验 HTML 是否符合浅色视觉规范",
            "description_zh": "程序化门禁校验单个 HTML 或多页签离线门户（含内嵌 gzip 页签）是否满足黑字浅底、绿/红双强调色、全页滚动与圆角板块框规范（自动豁免 <svg>/<canvas> 及 .cad-figure / data-cad-visual='true' 图纸建模图形区域），返回结构化违规列表。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["html_path"],
                "properties": {
                    "project_id": {"type": "string"},
                    "html_path": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object", "required": ["html_path", "validation", "checks"]},
        },
        catalog._handle_check_html_ui,
    )

    catalog.register(
        {
            "tool_id": "migrate_deliverables",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "迁移旧工程正式 HTML 至根目录",
            "description_zh": "consolidate_root=true 合并台账登记的根目录页面，逐页验证后清理已合并旧文件及核验一致的内部副本。指定 filename 可迁移 .cad2sim/out/ 的历史交付。唯一入口为 cad2sim_offline.html。",
            "scope": "project",
            "side_effect": "export",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "filename": {"type": "string", "minLength": 1},
                    "consolidate_root": {"type": "boolean"},
                    "cleanup_legacy": {"type": "boolean"},
                    "conflict_policy": {
                        "type": "string",
                        "enum": ["reject", "overwrite", "backup_and_replace"],
                    },
                },
                "if": {"required": ["consolidate_root"], "properties": {"consolidate_root": {"const": True}}},
                "then": {"not": {"anyOf": [{"required": [key]} for key in ("filename", "cleanup_legacy", "conflict_policy")]}},
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_migrate_deliverables,
    )
