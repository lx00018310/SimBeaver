"""Tool definitions and handlers for CAD drawing inspection and geometry queries."""

from __future__ import annotations

from typing import Any
from cad2sim.core import model

from cad2sim.runtime.tool_defs._common import error_response, ok_response, register_mcp_bridge_tools


class CadHandlersMixin:
    def _inspect_drawing(self, args, ctx):
        from cad2sim.core.spatial import inspect_drawing
        hub = self._resolve_hub(args, ctx)
        draft = hub.ws.read_ir("draft") or {}
        if not hub.current() and draft.get("source") != model.source_key(hub.ws):
            raise ValueError("请先解析当前图纸")
        from cad2sim.core.model import inspection_cad
        result = inspect_drawing(inspection_cad(hub.ws), **{k:v for k,v in args.items() if k != "project_id"})
        summary = "候选角色待核图"
        if result["svg_truncated"]:
            summary += "，图元过多，已省略预览。请限定图层或区域后核图"
        return ok_response(summary, result)

    def _resolve_layout_arg(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        if args.get("layout") is not None:
            return args["layout"]
        hub = self._resolve_hub(args, ctx)
        layout = hub.ws.read_ir("layout")
        if layout is None:
            from cad2sim.core import model
            draft = hub.ws.read_ir("draft") or {}
            if draft.get("source") == model.source_key(hub.ws):
                layout = model.collect(hub, draft["design"])["layout"]
        if not layout:
            raise ValueError("缺少已确认布局，请提供 layout 或先确认设计")
        return layout

    def _handle_query_region(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.spatial import query_region

        layout = self._resolve_layout_arg(args, ctx)
        res = query_region(layout, tuple(args["bbox"]))
        return ok_response("区域查询完成", res)

    def _handle_measure_geometry(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.spatial import (
            analyze_connections,
            detect_equipment_candidates,
            measure_conveyor,
            measure_distance,
        )

        action = args["action"]
        if action == "distance":
            if not args.get("p1") or not args.get("p2"):
                return error_response("failed", "distance 模式需要提供 p1 和 p2 坐标", "missing_points")
            res = measure_distance(args["p1"], args["p2"], unit_m=float(args.get("unit_m", 0.001)))
            return ok_response("几何测距完成", res)
        if action == "conveyor":
            layout = self._resolve_layout_arg(args, ctx)
            cid = args.get("conveyor_id")
            if not cid:
                return error_response("failed", "conveyor 模式需要提供 conveyor_id", "missing_conveyor_id")
            res = measure_conveyor(layout, cid)
            return ok_response(f"输送段 {cid} 测量完成", res)
        if action == "candidates":
            entities = args.get("entities") or []
            res = detect_equipment_candidates(entities)
            return ok_response("候选设备识别完成", res)
        if action == "connections":
            layout = self._resolve_layout_arg(args, ctx)
            res = analyze_connections(layout)
            return ok_response("拓扑连接分析完成", res)
        return error_response("unsupported", f"未知测量动作：{action}", "unknown_action")

    def _handle_diff_layouts(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.core.diff import diff_layouts

        res = diff_layouts(
            args["before_layout"],
            args["after_layout"],
            item_pitch_m=float(args.get("item_pitch_m", 0.5)),
        )
        return ok_response("图纸布局对比完成", res)

def register(catalog) -> None:
    strings = {"type": "array", "items": {"type": "string"}}
    catalog.register(dict(tool_id="inspect_drawing", provider="cad2sim.core", version="1.0.0", kind="standard",
        title_zh="图纸核图与设备候选", description_zh="按图层、原图区域和重复次数核对块，返回编号 SVG、图元 ID 和反证。可排除例外。",
        scope="project", side_effect="read_only", output_schema={"type": "object"},
        input_schema={"type": "object", "additionalProperties": False, "properties": {
            "project_id": {"type": "string"}, "layers": dict(strings, minItems=1), "excluded_ids": strings,
            "repeat_count": {"type": "integer", "minimum": 1},
            "bbox": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number"}}}}),
        catalog._inspect_drawing)
    register_mcp_bridge_tools(catalog, allowed_names={"inspect_entities", "diff_cad"})
    catalog.register(
        {
            "tool_id": "query_region",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "查询图纸局部区域",
            "description_zh": "按边界框过滤并返回布局中的输送段、工位与路网节点，支持局部核对与反查。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["bbox"],
                "properties": {
                    "project_id": {"type": "string"},
                    "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                    "layout": {"type": "object"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_query_region,
    )

    catalog.register(
        {
            "tool_id": "measure_geometry",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "几何测量与连通分析",
            "description_zh": "测量点距、输送段长度与方向、设备候选与反证，或检测拓扑交叉、反向与孤立段。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["action"],
                "properties": {
                    "project_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["distance", "conveyor", "candidates", "connections"]},
                    "p1": {"type": "array", "items": {"type": "number"}},
                    "p2": {"type": "array", "items": {"type": "number"}},
                    "conveyor_id": {"type": "string"},
                    "unit_m": {"type": "number"},
                    "layout": {"type": "object"},
                    "entities": {"type": "array"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_measure_geometry,
    )

    catalog.register(
        {
            "tool_id": "diff_layouts",
            "version": "1.0.0",
            "provider": "cad2sim.core",
            "kind": "standard",
            "title_zh": "对比两版图纸布局差异",
            "description_zh": "比较两版布局的输送段长度、端点偏移、等长反向、端口及阻断区变化，并标记受影响绑定。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["before_layout", "after_layout"],
                "properties": {
                    "before_layout": {"type": "object"},
                    "after_layout": {"type": "object"},
                    "item_pitch_m": {"type": "number"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_diff_layouts,
    )
