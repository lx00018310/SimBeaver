"""Project-scoped MCP stdio transport sharing CAD2Sim's unified validation path."""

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
        dict(filename=STR),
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
    tool("compare_profiles", "Calculate KPI comparison for confirmed scenarios"),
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
        name="CAD2Sim MCP",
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
    import jsonschema

    from cad2sim.core.project_manager import ProjectManager
    from cad2sim.kernel.bench import compare_profiles
    from cad2sim.runtime.tools import ToolCatalog

    spec = next((t for t in all_mcp_tools() if t["name"] == name), None)
    if not spec:
        raise ValueError("未知工具 " + name)
    jsonschema.validate(args, spec["inputSchema"])

    # Multi-project workspace mode (blank startup with ProjectManager)
    if isinstance(hub, ProjectManager):
        catalog = ToolCatalog()
        ctx = {"pm": hub}
        if args.get("project_id") and name not in ("project_init", "project_restore"):
            ctx["project_id"] = args["project_id"]
        if name == "call_tool":
            return catalog.call_tool(args["tool_id"], args.get("args") or {}, ctx)
        return catalog.call_tool(name, args, ctx)

    if args.get("project_id", hub.ws.root.name) != hub.ws.root.name:
        raise ValueError("项目编号与当前工程不一致")
    if any(t["name"] == name for t in MCP_TOOLS) and not (name == "run_simulation" and set(args) - {"profile", "strategy"}):
        return legacy_call(hub, name, args)
    catalog = ToolCatalog(hub.registry)
    ctx = {"hub": hub, "project_id": hub.ws.root.name}
    if name == "call_tool":
        return catalog.call_tool(args["tool_id"], args.get("args") or {}, ctx)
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
        return ProjectManager(ws.root.parent).upload_source(ws.root.name, path.name, path.read_bytes())
    if name == "inspect_entities":
        cad = hub.ws.read_ir("cad") or {}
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
    if name == "run_simulation":
        trace = hub.simulate(args.get("profile"), args.get("strategy"))
        return dict(
            kpis=trace["kpis"],
            geometry_check=trace["geometry_check"],
            duration_s=trace["duration_s"],
            replay_s=trace["replay_s"],
            batches=trace["dispatch"].get("batches", []),
            agv_trips=trace["dispatch"].get("agv_trips", {}),
        )
    if name == "compare_profiles":
        return compare_profiles(hub.ws, hub.registry)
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


def all_mcp_tools():
    from cad2sim.runtime.tools import ToolCatalog

    catalog = ToolCatalog()
    existing = {t["name"] for t in MCP_TOOLS}
    extra = [
        tool(
            "call_tool",
            "Invoke any registered CAD2Sim tool by tool_id with JSON arguments.",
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
    if "id" not in req:
        return None
    reply = dict(jsonrpc="2.0", id=req["id"])
    method, params = req.get("method"), req.get("params", {})
    if method == "initialize":
        version = params.get("protocolVersion")
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        reply["result"] = dict(
            protocolVersion=version if version in versions else versions[-1],
            capabilities=dict(tools={}),
            serverInfo=dict(name="cad2sim", version="2.1.0"),
        )
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = dict(tools=all_mcp_tools())
    elif method == "tools/call":
        try:
            data = call(hub, params["name"], params.get("arguments") or {})
            content = json.dumps(data, ensure_ascii=False)
            failed = False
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
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        try:
            reply = handle(hub, json.loads(line))
        except (ValueError, TypeError, KeyError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON-RPC"}}
        if reply:
            print(json.dumps(reply, ensure_ascii=False), flush=True)
