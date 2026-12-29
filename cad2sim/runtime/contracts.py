"""Standard plugin contracts for CAD2Sim's Two-Sided Plugin Hub."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


CAD2SIM_API_VERSION = "0.2.0"


class PluginError(RuntimeError):
    """Raised when a plugin fails inside its isolated error boundary."""


@dataclass
class PluginManifest:
    id: str
    name: str
    kind: str  # "input" | "middleware" | "strategy" | "output" | "engine" | "check" | "composite"
    version: str = "0.1.0"
    entrypoint: str = ""
    extensions: list[str] = field(default_factory=list)
    settings_schema: dict[str, Any] = field(default_factory=dict)
    builtin: bool = True
    api_range: str = ">=0.1.0,<2.0.0"
    provides: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    trusted: bool = True
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "version": self.version,
            "entrypoint": self.entrypoint,
            "extensions": list(self.extensions),
            "settings_schema": dict(self.settings_schema),
            "builtin": self.builtin,
            "api_range": self.api_range,
            "provides": list(self.provides),
            "requires": list(self.requires),
            "tools": list(self.tools),
            "trusted": self.trusted,
        }
        if self.description:
            data["description"] = self.description
        return data


class BasePlugin:
    manifest: PluginManifest

    def invoke_tool(self, tool_id, args, ctx):
        raise PluginError(f"Plugin does not implement tool: {tool_id}")

    def __init__(self, settings: dict[str, Any] | None = None):
        self.settings = settings or {}

    @classmethod
    def check_dependencies(cls) -> tuple[bool, list[str]]:
        """Return (ok, missing_items) without mutating global state."""
        return True, []

    @classmethod
    def get_tools(cls) -> list[dict[str, Any]]:
        """Optional tool descriptors provided by this plugin."""
        return []


class InputPlugin(BasePlugin):
    """Translates heterogeneous engineering files into Canonical IR patches."""

    def ingest(self, source_path: Path, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return dict with optional keys: 'layout', 'process', 'params'."""
        raise NotImplementedError


class MiddlewarePlugin(BasePlugin):
    """Interception hooks executed before/after simulation."""

    def before_simulate(self, bundle: dict[str, Any]) -> dict[str, Any]:
        """Inspect/validate/enrich {'layout', 'process', 'params'}; return gate report."""
        return {"ok": True, "issues": [], "artifacts": {}}

    def after_simulate(self, bundle: dict[str, Any], trace: dict[str, Any]) -> dict[str, Any]:
        """Audit simulation trace (conservation, capacity bounds); return gate report."""
        return {"ok": True, "issues": [], "artifacts": {}}


class StrategyPlugin(BasePlugin):
    """Pluggable scheduling/routing policy consumed by the DES kernel.

    All hooks receive read-only state snapshots and feasible candidate lists; the kernel
    validates returned choices and enforces physical constraints, clocks, and conservation.
    """

    supported_engines: tuple[str, ...] = ("dual_line_shipping", "dual_line", "palletizing", "conveyor", "agv")
    supported_hooks: tuple[str, ...] = ("admission", "palletizer")
    deterministic: bool = True
    failure_behavior: str = "fail_attempt_no_fallback"

    @classmethod
    def strategy_capabilities(cls) -> dict[str, Any]:
        return {
            "id": cls.manifest.id,
            "name": cls.manifest.name,
            "version": cls.manifest.version,
            "supported_engines": list(cls.supported_engines),
            "supported_hooks": list(cls.supported_hooks),
            "parameters_schema": dict(cls.manifest.settings_schema or {}),
            "deterministic": bool(cls.deterministic),
            "failure_behavior": cls.failure_behavior,
            "builtin": bool(cls.manifest.builtin),
            "trusted": bool(cls.manifest.trusted),
        }

    def check_support(
        self,
        layout: dict[str, Any],
        process: dict[str, Any],
        params: dict[str, Any],
    ) -> tuple[bool, str]:
        """Explicitly declare whether this strategy supports the given scenario/topology."""
        return True, ""

    def rank_orders(self, orders: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
        return list(orders)

    def choose_palletizer(
        self,
        sku: str,
        palletizers: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> str | None:
        return palletizers[0]["id"] if palletizers else None

    def get_hook_policies(self) -> dict[str, Any]:
        """Return optional declarative decision policies for dual-line & AGV hooks."""
        return {}


class OutputPlugin(BasePlugin):
    """Transforms Canonical IR + TraceIR into a deliverable artifact or service."""

    def deliver(
        self,
        bundle: dict[str, Any],
        trace: dict[str, Any],
        out_dir: Path,
    ) -> dict[str, Any]:
        raise NotImplementedError


class EnginePlugin(BasePlugin):
    """Pluggable simulation engine adapter with explicit capability declaration."""

    def capabilities(self) -> dict[str, Any]:
        raise NotImplementedError

    def compile_scenario(self, bundle: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def simulate(self, compiled: dict[str, Any], options: dict[str, Any] | None = None) -> dict[str, Any]:
        raise NotImplementedError
