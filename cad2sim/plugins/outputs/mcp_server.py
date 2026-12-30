"""Project-scoped MCP stdio transport sharing SimBeaver's unified validation path."""

import json
import sys
from pathlib import Path

from cad2sim.core.design import Design
from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


def tool(name, description, properties=None, required=()):
    schema = dict(
        type="object", properties=properties or {}, required=list(required), additionalProperties=False
    )
    return dict(name=name, description=description, inputSchema=schema)


STR = {"type": "string"}
OPTIONS = dict(profile=STR, strategy=STR)
DESIGN_SCHEMA = Design.model_json_schema()
DESIGN_SCHEMA["properties"].pop("intent")  # maintained by compile_process
# The patch schema is nested inside a tool argument. Inline its local definition so
# MCP clients resolve it without depending on a non-root $defs fragment.
DESIGN_SCHEMA["properties"]["marks"]["items"] = DESIGN_SCHEMA.pop("$defs")["Mark"]

MCP_TOOLS = [
    tool("list_plugins", "List registered plugins"),
    tool(
        "register_source",
        "Register a file already placed in this project's sources folder by the user. Pass filename only.",
        dict(filename=STR, role={"enum": ["primary", "diff_base", "reference"]}),
        ["filename"],
    ),
    tool(
        "parse_sources",
        "Read configured drawings, layer/block counts, notes and current assumptions. Creates a draft, never approves it.",
    ),
    tool(
        "inspect_entities",
        "Page through drawing objects with coordinates in mm after analysis.",
        dict(layer=STR, block=STR, offset={"type": "integer", "minimum": 0}),
    ),
    tool(
        "propose_design",
        "Stage requirements, CAD mapping, rules and parameters. For conveyor rules.operations use {name,after,seconds,parallel,pauses}, after is a segment ID or a 1-based position on a single path. Route SKU via rules.paths [{segments,skus}]. For dual_line, edit the reviewed rules. Present questions and inferred connections to the user for review. Supply complete changed sections.",
        {"patch": DESIGN_SCHEMA},
        ["patch"],
    ),
    tool(
        "confirm_design",
        "Only after explicit user approval, accept this exact reviewed revision.",
        dict(revision=STR),
        ["revision"],
    ),
    tool("verify_project", "Validate confirmed inputs, flows, routes and parameters", dict(profile=STR)),
    tool(
        "run_simulation",
        "Simulate a confirmed project. Strategies include fifo-default, palletizing-priority and continuous (dual line only).",
        OPTIONS,
    ),
    tool("compare_profiles", "Calculate KPI comparison for confirmed scenarios",
         dict(profile_names={"type": "array", "minItems": 1, "items": STR}, strategy=STR)),
    tool(
        "diff_cad",
        "Compare two registered CAD sources by their manifest paths",
        dict(old=STR, new=STR),
        ["old", "new"],
    ),
    tool(
        "export_project",
        "Write single-file offline HTML to project root or normalized playback to internal out dir for the effective run",
        {
            "target": {"enum": ["html-bundle", "web-25d", "report-html"]},
            "conflict_policy": {"enum": ["reject", "overwrite", "backup_and_replace"]},
        },
        ["target"],
    ),
]


class McpServerPlugin(OutputPlugin):
    manifest = PluginManifest(
        id="cad2sim-mcp",
        name="SimBeaver MCP",
        kind="output",
        version="2.0.0",
        entrypoint="cad2sim.plugins.outputs.mcp_server:McpServerPlugin",
        builtin=True,
    )

    def deliver(self, bundle, trace, out_dir):
        target = out_dir / "mcp_tools.json"
        tools = all_mcp_tools()
        target.write_text(json.dumps({"tools": tools}, indent=2), encoding="utf-8")
        return dict(ok=True, mcp_manifest=str(target), tool_count=len(tools))


def call(hub, name, args):
    from cad2sim.core.project_manager import ProjectManager
    from cad2sim.runtime.tools import ToolCatalog
    from cad2sim.runtime.tool_defs._common import error_response

    if isinstance(hub, ProjectManager):
        catalog, ctx = ToolCatalog(), {"pm": hub}
    else:
        catalog, ctx = ToolCatalog(hub.registry), {"hub": hub, "project_id": hub.ws.root.name}
    if name == "call_tool":
        if not isinstance(args, dict) or not isinstance(args.get("tool_id"), str) or set(args) - {"tool_id", "args"}:
            return error_response("failed", "请提供有效工具名与参数", "invalid_args")
        return catalog.call_tool(args["tool_id"], args.get("args"), ctx)
    return catalog.call_tool(name, args, ctx)


def legacy_call(hub, name, args):
    from cad2sim.kernel.bench import compare_profiles

    if name == "list_plugins":
        return hub.registry.list_manifests()
    if name == "register_source":
        from cad2sim.core.project_manager import ProjectManager

        ws = hub.ws
        path = (ws.sources_dir / args["filename"]).resolve()
        if path.parent != ws.sources_dir or path.name != args["filename"] or not ws.manifest_path.is_file():
            raise ValueError("请先在已初始化项目的 sources 放入文件")
        return ProjectManager(ws.root.parent).upload_source(ws.root.name, path.name, path.read_bytes(), role=args.get("role", "primary"))
    if name == "inspect_entities":
        from cad2sim.core.model import inspection_cad
        cad = inspection_cad(hub.ws)
        rows = [
            e
            for e in cad.get("entities", [])
            if all(e.get(k) == args[v] for k, v in (("layer", "layer"), ("name", "block")) if v in args)
        ]
        offset = args.get("offset", 0)
        return dict(total=len(rows), entities=rows[offset : offset + 100])
    if name in ("parse_sources", "propose_design"):
        return hub.propose(args.get("patch"))
    if name == "confirm_design":
        return hub.confirm(args["revision"])
    if name == "verify_project":
        return hub.verify(args.get("profile"))
    if name == "compare_profiles":
        return compare_profiles(hub.ws, hub.registry, args.get("profile_names"), args.get("strategy"))
    if name == "diff_cad":
        paths = {
            s["path"]: (hub.ws.root / s["path"]).resolve()
            for s in hub.ws.load_manifest()["sources"]
            if s["plugin"] == "cad-dxf"
        }
        return hub.compute_cad_diff(paths[args["old"]], paths[args["new"]])
    if name == "export_project":
        return hub.deliver(args["target"], conflict_policy=args.get("conflict_policy", "reject"))
    raise ValueError("未知旧接口")


def all_mcp_tools(registry=None):
    from cad2sim.runtime.tools import ToolCatalog

    catalog = ToolCatalog(registry)
    existing = {t["name"] for t in MCP_TOOLS}
    extra = [
        tool(
            "call_tool",
            "Invoke any registered SimBeaver (cad2sim) tool by tool_id with JSON arguments.",
            dict(tool_id=STR, args={"type": "object"}),
            ["tool_id"],
        )
    ]
    for desc in catalog.list_tools():
        if desc["tool_id"] not in existing:
            extra.append(
                dict(
                    name=desc["tool_id"],
                    description=f"{desc['title_zh']}：{desc['description_zh']}",
                    inputSchema=desc["input_schema"],
                )
            )
    catalog_by_id = {d["tool_id"]: d for d in catalog.list_tools()}
    bridged = []
    for t in MCP_TOOLS:
        desc = catalog_by_id.get(t["name"])
        if desc:
            bridged.append(
                dict(
                    t,
                    description=f"{desc['title_zh']}：{desc['description_zh']}",
                    inputSchema=desc["input_schema"],
                )
            )
        else:
            bridged.append(dict(t))
    return bridged + extra


def handle(hub, req):
    if not isinstance(req, dict) or not isinstance(req.get("method"), str):
        return dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="Invalid Request"))
    if "id" not in req:
        return None
    reply = dict(jsonrpc="2.0", id=req["id"])
    method, params = req.get("method"), req.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return dict(reply, error=dict(code=-32602, message="Invalid params"))
    if method == "initialize":
        version = params.get("protocolVersion")
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        reply["result"] = dict(
            protocolVersion=version if version in versions else versions[-1],
            capabilities=dict(tools={}),
            serverInfo=dict(name="SimBeaver", version="2.1.0"),
        )
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = dict(tools=all_mcp_tools(getattr(hub, "registry", None)))
    elif method == "tools/call":
        try:
            data = call(hub, params["name"], params.get("arguments", {}))
            content = json.dumps(data, ensure_ascii=False)
            failed = data["status"] == "failed"
        except Exception as exc:
            content = str(exc)
            failed = True
        reply["result"] = dict(content=[dict(type="text", text=content)], isError=failed)
    else:
        reply["error"] = dict(code=-32601, message="Method not found")
    return reply


def serve_stdio(project_dir: Path):
    from cad2sim.core.project_manager import ProjectManager
    from cad2sim.pipeline import Cad2SimHub

    if (project_dir / "cad2sim.yml").is_file():
        hub = Cad2SimHub(project_dir)
    else:
        hub = ProjectManager(project_dir)
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(hub, json.loads(line))
        except (ValueError, TypeError, KeyError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON-RPC"}}
        if reply:
            print(json.dumps(reply, ensure_ascii=False), flush=True)
