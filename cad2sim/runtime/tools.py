"""Unified ToolCatalog runtime, category index, and domain aggregation entry point."""

from __future__ import annotations

from typing import Any, Callable

import jsonschema

from cad2sim.core.experiments import ExperimentError
from cad2sim.core.validator import validate_document
from cad2sim.core.workspace import DeliveryConflictError
from cad2sim.runtime.contracts import CAD2SIM_API_VERSION as CAD2SIM_API_VERSION, PluginError
from cad2sim.runtime.registry import PluginRegistry, create_default_registry


from cad2sim.runtime.tool_defs._common import (
    LEGACY_TOOL_ZH_METADATA as LEGACY_TOOL_ZH_METADATA,
    TOOL_CATEGORIES,
    ToolEntry,
    error_response,
    ok_response as ok_response,
    probe_environment as probe_environment,
)
from cad2sim.runtime.tool_defs import (
    CadHandlersMixin,
    DeliveryHandlersMixin,
    ExchangeHandlersMixin,
    GitOpsHandlersMixin,
    ModelingHandlersMixin,
    OptimizationHandlersMixin,
    ProjectHandlersMixin,
    QualityHandlersMixin,
    RecipesHandlersMixin,
    SimulationHandlersMixin,
    register_all,
)


class ToolCatalog(
    ProjectHandlersMixin,
    CadHandlersMixin,
    ModelingHandlersMixin,
    SimulationHandlersMixin,
    OptimizationHandlersMixin,
    QualityHandlersMixin,
    DeliveryHandlersMixin,
    RecipesHandlersMixin,
    ExchangeHandlersMixin,
    GitOpsHandlersMixin,
):
    """Single authoritative tool registry shared by MCP, CLI, and Recipes."""

    def __init__(self, registry: PluginRegistry | None = None) -> None:
        self.registry = registry or create_default_registry()
        self._tools: dict[str, ToolEntry] = {}
        self._alias_map: dict[str, str] = {}
        register_all(self)
        from cad2sim.runtime.workflows import register_workflows
        register_workflows(self)
        self._sync_plugin_tools()

    def register(self, descriptor: dict[str, Any], handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]) -> None:
        issues = validate_document("tool", descriptor)
        if issues:
            raise ValueError(f"Invalid tool descriptor '{descriptor.get('tool_id')}': {issues[0].path} {issues[0].message}")
        props = descriptor["input_schema"].get("properties", {})
        if "project_id" in props:
            props["project_id"].setdefault("minLength", 1)
        tid = descriptor["tool_id"]
        if tid in self._tools:
            raise ValueError(f"Duplicate tool_id: {tid}")
        entry = ToolEntry(descriptor=descriptor, handler=handler, aliases=list(descriptor.get("aliases", [])))
        self._tools[tid] = entry
        for alias in entry.aliases:
            self._alias_map[alias] = tid

    def _sync_plugin_tools(self) -> None:
        for pid, cls in self.registry._plugins.items():
            for desc in cls.get_tools():
                if desc["tool_id"] not in self._tools:
                    self.register(desc, lambda args, ctx, _pid=pid, _tid=desc["tool_id"]: self._call_plugin_tool(_pid, _tid, args, ctx))

    def _call_plugin_tool(self, plugin_id: str, tool_id: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        st = self.registry.plugin_status(plugin_id)
        if st["status"] != "ready":
            return error_response(
                "unsupported",
                f"工具 {tool_id} 依赖插件 {plugin_id}（当前状态：{st['status']}，原因：{st['reason']}）",
                "plugin_unavailable",
                target=plugin_id,
            )
        try:
            plugin = self.registry.get(plugin_id)
            return plugin.invoke_tool(tool_id, args, ctx)
        except Exception as exc:
            return error_response("failed", f"插件工具执行失败：{exc}", "plugin_tool_error", target=tool_id)

    def resolve_id(self, name: str) -> str | None:
        if name in self._tools:
            return name
        return self._alias_map.get(name)

    def _tool_availability(self, desc: dict[str, Any]) -> tuple[bool, str]:
        if tuple(map(int, desc.get("min_api_version", "0.0.0").split("."))) > tuple(map(int, self.registry.api_version.split("."))):
            return False, "工具需要更高版本的 API"
        for capability in desc.get("requires_capabilities", []):
            if not any(self.registry.plugin_status(p)["status"] == "ready" for p in self.registry._providers(capability.removeprefix("plugin:"))):
                return False, f"缺少能力 {capability}"
        provider = desc.get("provider", "")
        if provider in self.registry._plugins:
            st = self.registry.plugin_status(provider)
            if st["status"] != "ready":
                return False, st["reason"] or st["status"]
        return True, ""

    def list_tools(self) -> list[dict[str, Any]]:
        out = []
        for tid in sorted(self._tools):
            desc = dict(self._tools[tid].descriptor)
            avail, reason = self._tool_availability(desc)
            desc["available"] = avail
            if reason:
                desc["unavailable_reason"] = reason
            out.append(desc)
        return out

    def find_tools(self, query: str = "", *, kind: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
        q = query.strip().lower()
        results = []
        for desc in self.list_tools():
            if kind and desc["kind"] != kind:
                continue
            if scope and desc["scope"] != scope:
                continue
            if q:
                haystack = " ".join(
                    [
                        desc["tool_id"],
                        desc["title_zh"],
                        desc["description_zh"],
                        " ".join(desc.get("aliases", [])),
                        " ".join(desc.get("applicable_when", [])),
                    ]
                ).lower()
                if not any(tok in haystack for tok in q.split()):
                    continue
            results.append(desc)
        return results

    def describe_tool(self, tool_id: str) -> dict[str, Any] | None:
        resolved = self.resolve_id(tool_id)
        if not resolved:
            return None
        desc = dict(self._tools[resolved].descriptor)
        avail, reason = self._tool_availability(desc)
        desc["available"] = avail
        if reason:
            desc["unavailable_reason"] = reason
        return desc

    def call_tool(self, tool_id: str, args: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        resolved = self.resolve_id(tool_id)
        if not resolved:
            return error_response("unsupported", f"未知工具：{tool_id}", "unknown_tool", target=tool_id)
        entry = self._tools[resolved]
        avail, reason = self._tool_availability(entry.descriptor)
        if not avail:
            return error_response("unsupported", f"工具 {resolved} 当前不可用：{reason}", "tool_unavailable", target=resolved)

        if args is not None and not isinstance(args, dict):
            return error_response("failed", "工具参数必须是 JSON 对象", "invalid_args", target=resolved)
        payload = dict(args or {})
        try:
            jsonschema.validate(payload, entry.descriptor["input_schema"])
        except jsonschema.ValidationError as exc:
            return error_response("failed", f"参数校验失败：{exc.message}", "invalid_args", target=resolved)

        try:
            context = ctx or {}
            if context.get("project_id") and payload.get("project_id", context["project_id"]) != context["project_id"]:
                raise ValueError("项目编号与调用上下文不一致")
            if context.get("hub") and payload.get("project_id", context["hub"].ws.root.name) != context["hub"].ws.root.name:
                raise ValueError("项目编号与当前工程不一致")
            result = entry.handler(payload, context)
            if result.get("status") == "ok":
                jsonschema.validate(result["data"], entry.descriptor["output_schema"])
            return result
        except DeliveryConflictError as exc:
            return error_response("conflict", str(exc), "delivery_conflict", target=exc.filename, data=exc.to_dict())
        except ExperimentError as exc:
            return error_response(exc.status, str(exc), exc.code, target=resolved, data=exc.data)
        except (ValueError, KeyError, OSError, PluginError, TypeError, AttributeError, IndexError, RuntimeError, EOFError, jsonschema.ValidationError) as exc:
            return error_response("failed", str(exc), "tool_error", target=resolved)

    def list_tools_grouped(self) -> dict[str, Any]:
        """Return all registered tools grouped by the 11 functional domains."""
        by_id = {d["tool_id"]: d for d in self.list_tools()}
        seen: set[str] = set()
        categories: list[dict[str, Any]] = []

        def _pack(desc: dict[str, Any]) -> dict[str, Any]:
            item = {
                "tool_id": desc["tool_id"],
                "title_zh": desc["title_zh"],
                "description_zh": desc["description_zh"],
                "kind": desc["kind"],
                "scope": desc["scope"],
                "side_effect": desc["side_effect"],
                "required": list(desc.get("input_schema", {}).get("required", [])),
                "available": desc.get("available", True),
            }
            if desc.get("unavailable_reason"):
                item["unavailable_reason"] = desc["unavailable_reason"]
            return item

        for idx, cat in enumerate(TOOL_CATEGORIES, start=1):
            items = []
            for tid in cat["tools"]:
                if tid in by_id:
                    items.append(_pack(by_id[tid]))
                    seen.add(tid)
            categories.append(
                {
                    "index": idx,
                    "id": cat["id"],
                    "title_zh": cat["title_zh"],
                    "guidance_zh": cat["guidance_zh"],
                    "count": len(items),
                    "tools": items,
                }
            )
        extras = [_pack(by_id[tid]) for tid in sorted(by_id) if tid not in seen]
        if extras:
            categories.append(
                {
                    "index": len(categories) + 1,
                    "id": "other",
                    "title_zh": "其他扩展工具",
                    "guidance_zh": "由外部插件动态注册的工具。",
                    "count": len(extras),
                    "tools": extras,
                }
            )
        return {"total": len(by_id), "categories": categories}

    def generate_tools_markdown(self) -> str:
        """Auto-generate docs/TOOLS.md directly from registered tool metadata."""
        grouped = self.list_tools_grouped()
        lines = [
            "# SimBeaver 工具目录（由已注册元数据自动生成）",
            "",
            f"> 本文件由 `cad2sim/runtime/tools.py` 与 `scripts/gen_tools_doc.py` 自动生成（共 **{grouped['total']}** 个已注册工具，按 **{len(grouped['categories'])}** 大功能域归类），禁止手抄第二套参数定义。",
            "",
            "## 快速导航",
            "",
            "| 编号 | 功能域 | 工具数 | AI 选用指引 |",
            "|---|---|---|---|",
        ]
        for cat in grouped["categories"]:
            lines.append(
                f"| {cat['index']} | **{cat['title_zh']}** | {cat['count']} | {cat['guidance_zh']} |"
            )
        lines.append("")
        for cat in grouped["categories"]:
            lines.append(f"## {cat['index']}. {cat['title_zh']}（{cat['count']}）")
            lines.append("")
            lines.append(f"> **AI 选用指引**：{cat['guidance_zh']}")  
            lines.append("")
            lines.append("| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |")
            lines.append("|---|---|---|---|---|---|---|")
            for item in cat["tools"]:
                st = "可用" if item.get("available", True) else f"不可用({item.get('unavailable_reason', '')})"
                req = ", ".join(f"`{r}`" for r in item["required"]) if item["required"] else "—"
                lines.append(
                    f"| `{item['tool_id']}` | {item['title_zh']} | `{item['scope']}` | `{item['side_effect']}` | {req} | {st} | {item['description_zh']} |"
                )
            lines.append("")
        return "\n".join(lines)
