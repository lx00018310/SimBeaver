"""CAD2Sim Command-Line Interface for AI Agents (CLI / stdio MCP)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from cad2sim.core.workspace import ProjectWorkspace
from cad2sim.kernel.bench import compare_profiles, run_monte_carlo
from cad2sim.pipeline import Cad2SimHub
from cad2sim.runtime.contracts import PluginError


def _default_workspace_dir() -> Path:
    """Resolve default workspace root: CAD2SIM_WORKSPACE_DIR > repo workspaces/ > cwd/workspaces."""
    env_dir = os.environ.get("CAD2SIM_WORKSPACE_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    pkg_root = Path(__file__).resolve().parents[1]
    if (pkg_root / "pyproject.toml").is_file() and (pkg_root / "cad2sim").is_dir():
        return (pkg_root / "workspaces").resolve()
    return (Path.cwd() / "workspaces").resolve()


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cad2sim",
        description="CAD2Sim — 面向 AI Agent 的本地物流仿真工具包（主入口：doctor / tool / mcp）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # Primary AI Agent entrypoints
    p_doc = sub.add_parser("doctor", help="检查 Python、Node.js、DWG 解码器与引擎就绪状态")
    p_doc.add_argument("--dir", default=None)

    p_tool = sub.add_parser("tool", help="列出、搜索、查看契约或调用全部 CAD2Sim 统一工具")
    p_tool.add_argument("action", choices=["list", "find", "describe", "call"])
    p_tool.add_argument("target", nargs="?", default="")
    p_tool.add_argument("--dir", default=None, help="工作区或单工程目录（默认指向仓内 workspaces/）")
    p_tool.add_argument("--args", default="{}")

    p_mcp = sub.add_parser("mcp", help="启动面向 AI Agent 的 stdio JSON-RPC MCP 服务")
    p_mcp.add_argument("--dir", default=None, help="工作区或单工程目录（默认指向仓内 workspaces/）")

    # Backward-compatible project-level shortcut subcommands
    p_init = sub.add_parser("init", help="[兼容] 初始化单工程目录")
    p_init.add_argument("dir", default=".", nargs="?")
    p_init.add_argument("--preset", default="")

    p_plug = sub.add_parser("plugins", help="[兼容] 列出已注册插件")
    p_plug.add_argument("--dir", default=".")

    p_parse = sub.add_parser("parse", help="[兼容] 解析工程全部已登记资料")
    p_parse.add_argument("--dir", default=".")

    for cmd in ("add", "plan", "confirm", "inspect"):
        extra = sub.add_parser(cmd, help=f"[兼容] 单工程快捷命令 {cmd}")
        extra.add_argument("--dir", default=".")
        if cmd == "add":
            extra.add_argument("files", nargs="+", type=Path)
        if cmd == "plan":
            extra.add_argument("--text")
            extra.add_argument("--patch", type=Path)
        if cmd == "confirm":
            extra.add_argument("--revision", required=True)
        if cmd == "inspect":
            extra.add_argument("--layer")
            extra.add_argument("--block")
            extra.add_argument("--offset", type=int, default=0)

    p_ver = sub.add_parser("verify", help="[兼容] 运行物理校验与核验门禁")
    p_ver.add_argument("--dir", default=".")
    p_ver.add_argument("--profile", default=None)

    p_diff = sub.add_parser("diff", help="[兼容] 对比两份 CAD DXF 布局")
    p_diff.add_argument("old_dxf")
    p_diff.add_argument("new_dxf")
    p_diff.add_argument("--pitch", type=float, default=0.4)

    p_run = sub.add_parser("run", help="[兼容] 运行确定性仿真")
    p_run.add_argument("--dir", default=".")
    p_run.add_argument("--profile", default=None)
    p_run.add_argument("--strategy", default=None)

    p_bench = sub.add_parser("bench", help="[兼容] 对比多工况方案或运行蒙特卡洛")
    p_bench.add_argument("--dir", default=".")
    p_bench.add_argument("--strategy", default=None)
    p_bench.add_argument("--monte-carlo", type=int, default=0)

    p_exp = sub.add_parser(
        "export", help="[兼容] 导出仿真结果（推荐 html-bundle 单文件全结果离线 HTML；亦支持 web-25d / report-html / cad2sim-mcp）"
    )
    p_exp.add_argument("--dir", default=".")
    p_exp.add_argument("--target", default="html-bundle")
    p_exp.add_argument("--profile", default=None)
    p_exp.add_argument("--run-id", default=None)

    args = parser.parse_args(argv)

    if args.cmd == "doctor":
        from cad2sim.runtime.tools import ToolCatalog

        res = ToolCatalog().call_tool("check_environment", {})
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "tool":
        from cad2sim.runtime.tools import ToolCatalog

        if args.action == "list":
            res = ToolCatalog().list_tools_grouped()
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.action == "find":
            res = ToolCatalog().call_tool("find_tools", {"query": args.target}, {})
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "ok" else 1
        if args.action == "describe":
            res = ToolCatalog().call_tool("describe_tool", {"tool_id": args.target}, {})
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "ok" else 1

        from cad2sim.core.project_manager import ProjectManager

        readonly_meta_tools = {
            "check_environment",
            "find_tools",
            "describe_tool",
            "list_plugins",
            "engine_capabilities",
            "list_checks",
            "list_strategies",
            "validate_strategy",
            "list_capabilities",
            "list_recipes",
        }
        call_args = json.loads(args.args)
        if args.target in readonly_meta_tools and not args.dir:
            catalog = ToolCatalog()
            ctx: dict[str, object] = {}
        else:
            target_path = Path(args.dir).expanduser().resolve() if args.dir else _default_workspace_dir()
            if (target_path / "cad2sim.yml").exists():
                hub = Cad2SimHub(target_path)
                catalog = ToolCatalog(hub.registry)
                ctx = {"hub": hub, "project_id": hub.ws.root.name}
            else:
                catalog = ToolCatalog()
                ctx = {"pm": ProjectManager(target_path)}
        res = catalog.call_tool(args.target, call_args, ctx)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" else 1

    if args.cmd == "mcp":
        from cad2sim.plugins.outputs.mcp_server import serve_stdio

        target_path = Path(args.dir).expanduser().resolve() if args.dir else _default_workspace_dir()
        serve_stdio(target_path)
        return 0

    if args.cmd == "init":
        ws = ProjectWorkspace(args.dir)
        ws.ensure_dirs()
        m = ws.load_manifest()
        m["preset"] = args.preset
        ws.save_manifest(m)
        print(json.dumps({"ok": True, "project": str(ws.root), "preset": args.preset}, ensure_ascii=False))
        return 0

    if args.cmd == "diff":
        hub = Cad2SimHub(".")
        res = hub.compute_cad_diff(Path(args.old_dxf), Path(args.new_dxf), item_pitch_m=args.pitch)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    hub = Cad2SimHub(args.dir)

    if args.cmd == "add":
        from cad2sim.core.project_manager import ProjectManager

        pm = ProjectManager(hub.ws.root.parent)
        result = [pm.upload_source(hub.ws.root.name, f.name, f.read_bytes()) for f in args.files]
        print(json.dumps(result, ensure_ascii=False))
    elif args.cmd == "plan":
        patch = json.loads(args.patch.read_text(encoding="utf-8-sig")) if args.patch else {}
        if args.text:
            patch["text"] = args.text
        print(json.dumps(hub.propose(patch), ensure_ascii=False, indent=2))
    elif args.cmd == "confirm":
        print(json.dumps(hub.confirm(args.revision), ensure_ascii=False))
    elif args.cmd == "inspect":
        from cad2sim.plugins.outputs.mcp_server import call

        result = call(
            hub,
            "inspect_entities",
            {k: getattr(args, k) for k in ("layer", "block", "offset") if getattr(args, k) is not None},
        )
        print(json.dumps(result, ensure_ascii=False))
    elif args.cmd == "plugins":
        print(json.dumps(hub.registry.list_manifests(), ensure_ascii=False, indent=2))
    elif args.cmd == "parse":
        print(json.dumps(hub.ingest_all(), ensure_ascii=False, indent=2))
    elif args.cmd == "verify":
        verification = hub.verify(args.profile)
        print(json.dumps(verification, ensure_ascii=False, indent=2))
        return 0 if verification["ok"] else 1
    elif args.cmd == "run":
        trace = hub.simulate(args.profile, args.strategy)
        print(
            json.dumps(
                {
                    "profile": trace["profile"],
                    "strategy": trace["strategy"],
                    "duration_s": trace["duration_s"],
                    "replay_s": trace["replay_s"],
                    "batches": trace["dispatch"].get("batches", []),
                    "kpis": trace["kpis"],
                    "geometry_check": trace["geometry_check"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.cmd == "bench":
        if not hub.verify()["ok"]:
            raise ValueError("请先校验并确认模型")
        if args.monte_carlo > 0:
            strat = hub.registry.get(args.strategy or "palletizing-priority")
            res = run_monte_carlo(
                hub.ws.read_ir("layout"),
                hub.ws.read_ir("process"),
                hub.ws.resolve_params(),
                strat,
                trials=args.monte_carlo,
            )
            res["geometry_check"] = hub.geometry_check(hub.ws.read_ir("layout"))
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(
                json.dumps(
                    compare_profiles(hub.ws, hub.registry, strategy_id=args.strategy),
                    ensure_ascii=False,
                    indent=2,
                )
            )
    elif args.cmd == "export":
        print(json.dumps(hub.deliver(args.target, args.profile, run_id=args.run_id), ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return _main(argv)
    except (OSError, PluginError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
