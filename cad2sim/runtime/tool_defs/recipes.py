"""Tool definitions and handlers for reusable capabilities and recipes."""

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


from cad2sim.runtime.tool_defs._common import error_response, ok_response, register_mcp_bridge_tools


class RecipesHandlersMixin:
    def _handle_list_recipes(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import RecipeRunner

        runner = RecipeRunner(self)
        items = runner.list_recipes()
        return ok_response(f"共 {len(items)} 个已发布声明式配方", {"recipes": items})

    def _handle_run_recipe(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import RecipeRunner

        runner = RecipeRunner(self)
        params = dict(args.get("params") or {})
        if args["recipe_id"] not in runner.recipes:
            from cad2sim.recipes import project
            hub = self._resolve_hub(args, ctx)
            recipe = project.select(self, hub, args["recipe_id"], args.get("version"))
            res = project.execute(self, hub, recipe, params)
            if res["status"] != "ok":
                return error_response("failed", "项目配方执行失败", "recipe_failed", data=res)
            return ok_response("项目配方执行完成", res)
        if args.get("version") and args["version"] != runner.recipes[args["recipe_id"]]["version"]:
            raise ValueError("指定内建版本不可用")
        if args.get("project_id") and params.get("project_id", args["project_id"]) != args["project_id"]:
            raise ValueError("配方与目标工程不一致")
        if args.get("project_id") and "project_id" not in params:
            params["project_id"] = args["project_id"]
        res = runner.run(args["recipe_id"], params=params, ctx=ctx)
        if res["status"] == "unsupported":
            return error_response("unsupported", res.get("error", "配方不可用"), "recipe_unsupported", target=args["recipe_id"], data=res)
        if res["status"] == "failed":
            return error_response("failed", res.get("error") or f"配方步骤失败：{res.get('failed_step')}", "recipe_failed", target=args["recipe_id"], data=res)
        if res["status"] == "unverified":
            return error_response("needs_input", "配方缺少充分证据", "recipe_unverified", data=res)
        return ok_response(f"配方 {args['recipe_id']} 执行完成", res)

    def _handle_list_capabilities(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        from cad2sim.recipes.runner import CapabilityCatalog

        cap = CapabilityCatalog()
        items = cap.list_capabilities(state=args.get("state"), kind=args.get("kind"))
        return ok_response(
            f"共 {len(items)} 项通用能力卡",
            {
                "catalog_version": cap.catalog_version,
                "capabilities": items,
                "non_promoted_private_rules": cap.non_promoted_private_rules,
            },
        )

def register(catalog) -> None:
    register_mcp_bridge_tools(catalog, allowed_names={"extract_recipe", "project_recipes", "save_recipe", "review_recipe", "disable_recipe"})
    catalog.register(
        {
            "tool_id": "list_recipes",
            "version": "1.0.0",
            "provider": "cad2sim.recipes",
            "kind": "composite",
            "title_zh": "列出声明式组合配方",
            "description_zh": "返回已通过契约验证且不含客户数据的声明式组合工具清单。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_recipes,
    )

    catalog.register(
        {
            "tool_id": "run_recipe",
            "version": "1.0.0",
            "provider": "cad2sim.recipes",
            "kind": "composite",
            "title_zh": "执行声明式组合配方",
            "description_zh": "按声明式步骤与参数上限调用既有工具链，失败时精确归因到子步骤与子工具。",
            "scope": "project",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "required": ["recipe_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "recipe_id": {"type": "string"},
                    "version": {"type": "string"},
                    "params": {"type": "object"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_run_recipe,
    )

    catalog.register(
        {
            "tool_id": "list_capabilities",
            "version": "1.0.0",
            "provider": "cad2sim.recipes",
            "kind": "standard",
            "title_zh": "列出已沉淀通用能力卡",
            "description_zh": "查询通用能力目录（含版本、适用范围、校验夹具）以及明确不推广的私有规则边界。",
            "scope": "workspace",
            "side_effect": "read_only",
            "input_schema": {
                "type": "object",
                "properties": {
                    "state": {"type": "string"},
                    "kind": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "output_schema": {"type": "object"},
        },
        catalog._handle_list_capabilities,
    )

