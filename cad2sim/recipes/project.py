"""Project-scoped, read-only recipes. Only explicit tool calls, never Python or shell."""

from __future__ import annotations

import copy
import re

from cad2sim.core import changes, model
from cad2sim.core.validator import validate_document
from cad2sim.recipes.runner import RecipeRunner

READERS = {
    "audit_run",
    "audit_exchange",
    "diagnose_run",
    "get_events",
    "inspect_issue",
    "trace_load",
    "explain_wait",
    "run_checks",
    "get_context",
    "list_runs",
    "list_requirements",
    "inspect_drawing",
    "query_region",
    "measure_geometry",
    "engine_capabilities",
    "list_checks",
}


def _references(value, params, previous):
    if isinstance(value, list):
        for item in value:
            _references(item, params, previous)
    elif isinstance(value, dict):
        for item in value.values():
            _references(item, params, previous)
    elif isinstance(value, str) and "${" in value:
        match = re.fullmatch(r"\$\{([A-Za-z0-9_.-]+)\}", value.strip())
        path = match[1].split(".") if match else []
        if len(path) == 2 and path[0] == "params" and path[1] in params:
            return
        if len(path) >= 3 and path[0] == "steps" and path[1] in previous and path[2] == "data":
            return
        raise ValueError(f"未知参数或非前序步骤引用 {value}")


def validate(catalog, recipe):
    errors = validate_document("recipe", recipe)
    if errors:
        raise ValueError(f"配方格式错误 {errors[0].path} {errors[0].message}")
    if recipe["recipe_id"] in RecipeRunner(catalog).recipes:
        raise ValueError("项目配方不能覆盖内建配方")
    if recipe.get("state", "project_local") != "project_local":
        raise ValueError("项目配方不能自行发布")
    if not len(recipe["steps"]) <= recipe["max_iterations"] <= 30:
        raise ValueError("步骤数超过配方预算或项目上限 30")
    if "project_id" in recipe["parameters"]:
        raise ValueError("配方工程由调用方绑定")
    previous = set()
    dependencies = set()
    for step in recipe["steps"]:
        name = step["tool_id"]
        desc = catalog.describe_tool(name)
        if name not in READERS or not desc or desc["side_effect"] != "read_only":
            raise ValueError(f"项目配方只允许内建只读查询与审查，拒绝 {name}")
        if step["step_id"] in previous or step.get("on_failure", "stop") != "stop" or step.get("when"):
            raise ValueError("私有配方要求唯一步骤名，顺序执行且出错停止")
        args = step["args"]
        schema = desc["input_schema"]
        if (
            "project_id" in args
            or set(args) - set(schema["properties"])
            or set(schema.get("required", [])) - set(args)
        ):
            raise ValueError(f"{name} 参数名、必填项或工程不符")
        if name == "run_checks" and (not args.get("run_id") or "events" in args):
            raise ValueError("审查必须绑定工程运行，不得内嵌事件")
        _references(args, recipe["parameters"], previous)
        for key, value in args.items():
            if isinstance(value, str) and value.strip().startswith("${params."):
                param = recipe["parameters"][value.strip()[9:-1]]
                target = schema["properties"][key].get("type")
                if target and param["type"] != target and (param["type"], target) != ("integer", "number"):
                    raise ValueError(f"{name}.{key} 引用参数类型不符")
        dependencies.add(name)
        previous.add(step["step_id"])
    for output in recipe.get("outputs", []):
        _references("${" + output + "}", recipe["parameters"], previous)
    if set(recipe.get("requires_tools", dependencies)) != dependencies:
        raise ValueError("声明依赖与步骤不一致")
    return dict(recipe, state="project_local", requires_tools=sorted(dependencies))


def select(catalog, hub, name, version=None, *, preview=False):
    store = changes.recipe_store(hub.ws)
    active = store["active"].get(name)
    version = version or active
    entry = store["versions"].get(f"{name}@{version}")
    if not entry or (not preview and (not active or not entry.get("verified"))):
        raise ValueError("没有已启用或经验证的指定版本，请先验证并启用")
    if model.digest(entry["recipe"]) != entry["digest"]:
        raise ValueError("配方摘要不一致")
    return validate(catalog, entry["recipe"])


def execute(catalog, hub, recipe, params):
    runner = RecipeRunner(catalog)
    runner.recipes[recipe["recipe_id"]] = recipe
    result = runner.run(recipe["recipe_id"], params, {"hub": hub, "project_id": hub.ws.root.name})
    result["recipe_digest"] = model.digest(recipe)
    return result


def tools(catalog, register):
    from cad2sim.core.validator import load_schema
    from cad2sim.runtime.tools import error_response, ok_response

    string = {"type": "string", "minLength": 1}
    identity = {"recipe_id": string, "version": string}

    def extract(hub, args):
        # Keep the sequence and argument types only. Never copy literal values, paths or IDs.
        parameters, steps, seen, reports = {}, [], {}, {}
        for index, call in enumerate(args["calls"], 1):
            name = call["name"]
            if name not in READERS:
                raise ValueError(f"不可提取有副作用或未知的步骤 {name}")
            schema = catalog.describe_tool(name)["input_schema"]["properties"]
            bindings = {}
            for key, value in call["arguments"].items():
                if key == "project_id":
                    if value != hub.ws.root.name:
                        raise ValueError("调用记录来自其他工程")
                    continue
                if key not in schema or not isinstance(schema[key].get("type"), str):
                    raise ValueError(f"无法确定参数类型 {key}")
                if name == "inspect_issue" and key == "checks_report":
                    ref = reports.get((call["arguments"].get("run_id"), model.digest(value)))
                    if ref:
                        bindings[key] = ref
                        continue
                identity = (key, model.digest(value), schema[key]["type"])
                if identity not in seen:
                    param = key if key not in parameters else f"step{index}_{key}"
                    parameters[param] = {"type": schema[key]["type"], "required": True}
                    seen[identity] = param
                bindings[key] = "${params." + seen[identity] + "}"
            steps.append({"step_id": f"step{index}", "tool_id": name, "args": bindings})
            result = call.get("result", {})
            data = result.get("data")
            run_id = call["arguments"].get("run_id")
            if (name in ("run_checks", "audit_run") and result.get("status") == "ok"
                    and run_id and result.get("run_id", run_id) == run_id
                    and isinstance(data, dict) and isinstance(data.get("checks"), list)):
                ref = "${steps.step" + str(index) + ".data}"
                reports[run_id, model.digest(data)] = ref
                reports[run_id, model.digest(result)] = ref
        recipe = {
            "recipe_id": args["recipe_id"],
            "version": args["version"],
            "title_zh": "参数化审查组合",
            "parameters": parameters,
            "steps": steps,
            "max_iterations": len(steps),
        }
        return ok_response("已移除调用记录的所有参数值，需重新绑定并试用", validate(catalog, recipe))

    def listing(hub, args):
        store = changes.recipe_store(hub.ws)
        return ok_response("工程私有配方与启用版本", store)

    def save(hub, args):
        recipe = validate(catalog, copy.deepcopy(args["recipe"]))
        data = changes.save_recipe(hub.ws, args["catalog_revision"], recipe)
        return ok_response("已保存未启用的工程配方", data)

    def disable(hub, args):
        revision = changes.disable_recipe(
            hub.ws, args["catalog_revision"], args["recipe_id"], args["review_note"]
        )
        return ok_response("已停用，保留历史版本", {"catalog_revision": revision})

    register(
        "disable_recipe",
        "停用工程配方",
        "停用后禁止默认执行及指定版本执行。重新启用需再次试用。",
        {"recipe_id": string, "catalog_revision": string, "review_note": string},
        ["recipe_id", "catalog_revision", "review_note"],
        disable,
        effect="confirm_revision",
    )

    def review(hub, args):
        name, version = args["recipe_id"], args["version"]
        recipe = select(catalog, hub, name, version, preview=True)
        result = execute(catalog, hub, recipe, args["params"])
        if result["status"] != "ok":
            return error_response("failed", "验证未通过，未更改启用版本", "recipe_test_failed", data=result)
        if args.get("activate"):
            if not args.get("review_note", "").strip() or not args.get("catalog_revision"):
                raise ValueError("启用或回退需提供评审理由和目录版本")
            result["catalog_revision"] = changes.activate_recipe(
                hub.ws, args["catalog_revision"], recipe, args["review_note"], args["params"]
            )
        return ok_response("验证通过，已启用" if args.get("activate") else "试用通过，未启用", result)

    call = {
        "type": "object",
        "required": ["name", "arguments"],
        "additionalProperties": False,
        "properties": {"name": string, "arguments": {"type": "object"},
                       "result": {"type": "object", "description": "可选的审查返回信封，后续 inspect_issue 匹配同一运行的信封或 data 时提取步骤引用"}},
    }
    register(
        "extract_recipe",
        "提取可复用步骤",
        "将只读调用记录转换为无原始参数值的声明式候选，返回预览。",
        dict(identity, calls={"type": "array", "items": call, "minItems": 1, "maxItems": 30}),
        ["recipe_id", "version", "calls"],
        extract,
    )
    register("project_recipes", "查看工程配方", "读取工程私有版本、启用记录和目录版本。", {}, [], listing)
    register(
        "save_recipe",
        "沉淀项目配方",
        "保存参数化查询或复核组合，版本不可覆盖，默认不启用。",
        {"catalog_revision": string, "recipe": load_schema("recipe")},
        ["catalog_revision", "recipe"],
        save,
        effect="write_draft",
    )
    register(
        "review_recipe",
        "验证、启用或回退配方",
        "用指定参数试用私有版本，通过并显式评审后才能切换。",
        dict(
            identity,
            params={"type": "object"},
            activate={"type": "boolean"},
            review_note=string,
            catalog_revision=string,
        ),
        ["recipe_id", "version", "params"],
        review,
        effect="confirm_revision",
    )
