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
        text = source_path.read_text(encoding="utf-8")
        out: dict[str, Any] = {}

        # Extract fenced yaml blocks labeled `cad2sim:process` or `cad2sim:params`
        pattern = re.compile(r"```yaml\s+cad2sim:(process|params)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
        for kind, block in pattern.findall(text):
            parsed = yaml.safe_load(block)
            if isinstance(parsed, dict):
                out[kind.lower()] = parsed

        # Fallback: YAML frontmatter
        if not out and text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                fm = yaml.safe_load(parts[1])
                if isinstance(fm, dict):
                    if "process" in fm:
                        out["process"] = fm["process"]
                    if "params" in fm:
                        out["params"] = fm["params"]
        if not out:
            from cad2sim.core.design import extract, extract_rules, infer_mode, process_for
            out["params"] = extract(text)
            if mode := infer_mode(text):
                out["process"] = process_for(mode)
                if rules:=extract_rules(text):
                    out["process"]["rules"]=rules
            out["notes"] = text
        return out
