"""Built-in Web 2.5D Output Plugin — prepares interactive playback payload."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


class Web25dPlugin(OutputPlugin):
    manifest = PluginManifest(
        id="web-25d",
        name="Interactive 2.5D Web Player",
        kind="output",
        version="0.1.0",
        entrypoint="cad2sim.plugins.outputs.web_25d:Web25dPlugin",
        builtin=True,
    )

    def deliver(self, bundle: dict[str, Any], trace: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        payload_path = out_dir / "playback_payload.json"
        payload = {
            "layout": bundle["layout"],
            "underlay": bundle.get("underlay"),
            "geometry_check": trace["geometry_check"],
            "process": bundle["process"],
            "params": bundle["params"],
            "trace": trace,
        }
        payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return {"ok": True, "payload_path": str(payload_path)}
