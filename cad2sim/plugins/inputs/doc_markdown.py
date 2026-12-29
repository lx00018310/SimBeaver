"""Built-in Markdown Spec Input Plugin -> ProcessIR & ParamsIR."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from cad2sim.runtime.contracts import InputPlugin, PluginManifest


class DocMarkdownPlugin(InputPlugin):
    manifest = PluginManifest(
        id="doc-markdown",
        name="Markdown Process Spec Parser",
        kind="input",
        version="0.1.0",
        entrypoint="cad2sim.plugins.inputs.doc_markdown:DocMarkdownPlugin",
        extensions=[".md", ".markdown", ".txt"],
        settings_schema={},
        builtin=True,
    )

    def ingest(self, source_path: Path, context: dict[str, Any] | None = None) -> dict[str, Any]:
        text = source_path.read_text(encoding="utf-8-sig")
        from cad2sim.core.ir import deep_merge
        out: dict[str, Any] = {}

        # Extract fenced yaml blocks labeled `cad2sim:process` or `cad2sim:params`
        pattern = re.compile(r"```yaml\s+cad2sim:(process|params)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
        for kind, block in pattern.findall(text):
            parsed = yaml.safe_load(block)
            if isinstance(parsed, dict):
                out[kind.lower()] = deep_merge(out.get(kind.lower(), {}), parsed)

        # Fallback: YAML frontmatter
        text = pattern.sub("", text)
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                fm = yaml.safe_load(parts[1])
                text = parts[2]
                if isinstance(fm, dict):
                    if "process" in fm:
                        out["process"] = deep_merge(fm["process"], out.get("process", {}))
                    if "params" in fm:
                        out["params"] = deep_merge(fm["params"], out.get("params", {}))
        if text.strip():
            from cad2sim.core.design import extract, extract_rules, infer_mode, process_for
            out["params"] = deep_merge(extract(text), out.get("params", {}))
            if "process" not in out and (mode := infer_mode(text)):
                out["process"] = process_for(mode)
                if rules:=extract_rules(text):
                    out["process"]["rules"]=rules
            out["notes"] = text
        return out
