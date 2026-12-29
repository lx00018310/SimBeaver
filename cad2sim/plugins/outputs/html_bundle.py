"""Built-in Single-File All-in-One Offline HTML Deliverable Plugin."""

from __future__ import annotations

import html
import json

from cad2sim.plugins.middleware.verification_gate import VerificationGatePlugin
from pathlib import Path
from typing import Any

from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


class HtmlBundlePlugin(OutputPlugin):
    manifest = PluginManifest(
        id="html-bundle",
        name="Single-File All-in-One Offline HTML Simulation Deliverable",
        kind="output",
        version="2.0.0",
        entrypoint="cad2sim.plugins.outputs.html_bundle:HtmlBundlePlugin",
        builtin=True,
    )

    def deliver(self, bundle: dict[str, Any], trace: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        static_dir = Path(__file__).resolve().parents[2] / "gui" / "static"
        html_src = (static_dir / "viewer_25d.html").read_text(encoding="utf-8")
        renderer_js = (static_dir / "generic_25d.js").read_text(encoding="utf-8")

        proj = bundle["project"]
        embedded = {
            "standalone": True,
            "warnings": bundle.get("warnings", []),
            "project": proj,
            "sources": bundle.get("sources", []),
            "layout": bundle["layout"],
            "underlay": bundle.get("underlay"),
            "geometry_check": trace["geometry_check"],
            "process": bundle["process"],
            "params": bundle["params"],
            "ledger": bundle.get("ledger", {"requirements": [], "questions": []}),
            "trace": trace,
            "profiles": bundle.get("profiles", [trace.get("profile", "baseline")]),
            "profile_comparison": bundle.get("profile_comparison", []),
            "cad_diff": bundle.get("cad_diff"),
        }
        inject_renderer = f"<script>\n{renderer_js}\n</script>"
        data = json.dumps(embedded, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        inject_data = f"<script>window.__CAD2SIM_DATA__ = {data};</script>"
        bundled = html_src.replace("<!--__RENDERER_25D__-->", inject_renderer).replace(
            "<!--__DATA_BOOTSTRAP__-->", inject_data
        )

        sheet = html.escape(VerificationGatePlugin.render(bundle), quote=True)
        bundled = bundled.replace("<!--__VERIFICATION_SHEET__-->", (
            '<details><summary style="cursor:pointer">查看布局、容量与参数来源核验表</summary>'
            f'<iframe sandbox title="布局与参数核验" style="width:100%;height:65vh;border:0" srcdoc="{sheet}"></iframe></details>'
        ), 1)
        target = out_dir / "cad2sim_offline.html"
        target.write_text(bundled, encoding="utf-8")
        return {"ok": True, "html_path": str(target), "size_kb": round(target.stat().st_size / 1024.0, 1)}
