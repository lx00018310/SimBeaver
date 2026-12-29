"""Plugin Registry with discovery, dependency checks, lifecycle states, and isolated execution."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import yaml

from cad2sim.core.validator import validate_document
from cad2sim.runtime.contracts import CAD2SIM_API_VERSION, BasePlugin, PluginError


def _parse_semver(version: str) -> tuple[int, int, int]:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", version.strip())
    if not m:
        raise PluginError(f"Invalid SemVer version: {version}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _check_api_range(api_range: str, current: str = CAD2SIM_API_VERSION) -> bool:
    cur = _parse_semver(current)
    for part in [p.strip() for p in api_range.split(",") if p.strip()]:
        m = re.match(r"^(>=|<=|>|<|==)\s*(\d+\.\d+\.\d+)$", part)
        if not m:
            return False
        op, ver_s = m.group(1), m.group(2)
        target = _parse_semver(ver_s)
        if op == ">=" and not (cur >= target):
            return False
        if op == "<=" and not (cur <= target):
            return False
        if op == ">" and not (cur > target):
            return False
        if op == "<" and not (cur < target):
            return False
        if op == "==" and not (cur == target):
            return False
    return True


class PluginRegistry:
    """Central registry managing built-in and explicitly trusted external plugins."""

    def __init__(self, api_version: str = CAD2SIM_API_VERSION) -> None:
        self.api_version = api_version
        self._plugins: dict[str, type[BasePlugin]] = {}
        self._enabled: dict[str, bool] = {}
        self._status: dict[str, str] = {}
        self._reasons: dict[str, str] = {}

    def register(
        self,
        plugin_cls: type[BasePlugin],
        enabled: bool = True,
        *,
        replace: bool = False,
    ) -> None:
        manifest = plugin_cls.manifest
        issues = validate_document("plugin", manifest.to_dict())
        if issues:
            raise PluginError(
                f"Invalid plugin manifest '{manifest.id}': {issues[0].path} {issues[0].message}"
            )
        if manifest.id in self._plugins and not replace:
            raise PluginError(f"Duplicate plugin id rejected: {manifest.id}")

        previous = self._plugins.get(manifest.id)
        self._plugins[manifest.id] = plugin_cls
        if cycles := self.detect_cycles():
            if previous is None:
                del self._plugins[manifest.id]
            else:
                self._plugins[manifest.id] = previous
            raise PluginError(f"Cyclic plugin dependencies detected: {cycles}")
        self._status.pop(manifest.id, None)
        self._enabled[manifest.id] = enabled
        self._refresh_status(manifest.id)

    def _refresh_status(self, plugin_id: str) -> None:
        if self._status.get(plugin_id) == "failed":
            return
        cls = self._plugins[plugin_id]
        manifest = cls.manifest
        if not self._enabled.get(plugin_id, True):
            self._status[plugin_id] = "disabled"
            self._reasons[plugin_id] = "Plugin is disabled"
            return
        if not _check_api_range(manifest.api_range, self.api_version):
            self._status[plugin_id] = "incompatible"
            self._reasons[plugin_id] = (
                f"Requires API {manifest.api_range}, current is {self.api_version}"
            )
            return
        try:
            ok, missing = cls.check_dependencies()
        except Exception as exc:
            self._status[plugin_id] = "failed"
            self._reasons[plugin_id] = f"Dependency probe failed: {exc}"
            return
        if not ok:
            self._status[plugin_id] = "missing_dependency"
            self._reasons[plugin_id] = "Missing dependencies: " + ", ".join(missing)
            return
        # Check plugin-to-plugin capability requirements
        missing_caps = []
        for req in manifest.requires:
            if not req.startswith("plugin:"):
                continue
            providers = self._providers(req[7:])
            if not any(self.plugin_status(p)["status"] == "ready" for p in providers):
                missing_caps.append(req)
        if missing_caps:
            self._status[plugin_id] = "missing_dependency"
            self._reasons[plugin_id] = "Missing required plugins: " + ", ".join(missing_caps)
            return
        self._status[plugin_id] = "ready"
        self._reasons[plugin_id] = ""

    def _providers(self, name):
        if name in self._plugins:
            return [name]
        return [pid for pid, cls in self._plugins.items() if name in cls.manifest.provides]

    def detect_cycles(self) -> list[list[str]]:
        """Return any cyclic plugin: dependency chains."""
        graph: dict[str, list[str]] = {}
        for pid, cls in self._plugins.items():
            deps = [
                r.removeprefix("plugin:")
                for r in cls.manifest.requires
                if r.startswith("plugin:")
            ]
            graph[pid] = [p for dep in deps for p in self._providers(dep)]
        cycles: list[list[str]] = []
        visited: set[str] = set()
        stack: list[str] = []

        def dfs(node: str) -> None:
            if node in stack:
                idx = stack.index(node)
                cycles.append(stack[idx:] + [node])
                return
            if node in visited or node not in graph:
                return
            visited.add(node)
            stack.append(node)
            for nxt in graph[node]:
                dfs(nxt)
            stack.pop()

        for pid in graph:
            dfs(pid)
        return cycles

    def load_external_manifest(self, plugins_yml: Path, *, allow_external: bool = False) -> int:
        """Load third-party plugins declared in plugins.yml only when explicitly trusted."""
        if not plugins_yml.exists():
            return 0
        if not allow_external:
            raise PluginError(
                "Refusing to auto-import untrusted external plugins.yml without explicit user approval"
            )
        raw = yaml.safe_load(plugins_yml.read_text(encoding="utf-8")) or {}
        from copy import deepcopy
        staged = deepcopy(self)
        loaded = 0
        for item in raw.get("plugins", []):
            ep = item.get("entrypoint", "")
            if ":" not in ep:
                raise PluginError(f"Invalid external plugin entrypoint: {ep}")
            mod_name, cls_name = ep.split(":", 1)
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name)
            staged.register(cls, enabled=bool(item.get("enabled", True)))
            loaded += 1
        self.__dict__.update(staged.__dict__)
        return loaded

    def plugin_status(self, plugin_id: str) -> dict[str, Any]:
        if plugin_id not in self._plugins:
            return {"id": plugin_id, "status": "not_installed", "reason": "Plugin not registered"}
        self._refresh_status(plugin_id)
        return {
            "id": plugin_id,
            "status": self._status[plugin_id],
            "reason": self._reasons[plugin_id],
            "enabled": self._enabled.get(plugin_id, True),
        }

    def get(self, plugin_id: str, settings: dict[str, Any] | None = None) -> BasePlugin:
        if plugin_id not in self._plugins:
            raise PluginError(f"Plugin not registered: {plugin_id}")
        self._refresh_status(plugin_id)
        status = self._status[plugin_id]
        if status == "disabled":
            raise PluginError(f"Plugin is disabled: {plugin_id}")
        if status != "ready":
            raise PluginError(f"Plugin '{plugin_id}' unavailable ({status}): {self._reasons[plugin_id]}")
        return self._plugins[plugin_id](settings=settings)

    def by_kind(self, kind: str, only_enabled: bool = True) -> list[BasePlugin]:
        out: list[BasePlugin] = []
        for pid, cls in self._plugins.items():
            if cls.manifest.kind != kind:
                continue
            self._refresh_status(pid)
            if only_enabled and self._status.get(pid) != "ready":
                continue
            out.append(cls())
        return out

    def detect_input_plugin(self, path: Path) -> str | None:
        ext = path.suffix.lower()
        for pid, cls in self._plugins.items():
            if cls.manifest.kind == "input":
                self._refresh_status(pid)
                if self._status.get(pid) == "ready" and ext in [e.lower() for e in cls.manifest.extensions]:
                    return pid
        return None

    def list_manifests(self) -> list[dict[str, Any]]:
        result = []
        for pid, cls in self._plugins.items():
            self._refresh_status(pid)
            d = cls.manifest.to_dict()
            d["enabled"] = self._enabled.get(pid, True)
            d["status"] = self._status.get(pid, "ready")
            if self._reasons.get(pid):
                d["reason"] = self._reasons[pid]
            result.append(d)
        return result

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        if plugin_id not in self._plugins:
            raise PluginError(f"Unknown plugin: {plugin_id}")
        self._status.pop(plugin_id, None)
        self._enabled[plugin_id] = enabled
        for pid in list(self._plugins):
            self._refresh_status(pid)

    def safe_call(self, plugin_id: str, fn_name: str, *args: Any, **kwargs: Any) -> Any:
        """Execute a plugin method inside an isolated error boundary."""
        try:
            plugin = self.get(plugin_id)
            fn = getattr(plugin, fn_name)
            return fn(*args, **kwargs)
        except PluginError:
            raise
        except Exception as exc:
            self._status[plugin_id] = "failed"
            self._reasons[plugin_id] = str(exc)
            raise PluginError(f"[{plugin_id}.{fn_name}] {exc}") from exc


def create_default_registry() -> PluginRegistry:
    """Create a registry pre-loaded with all built-in (dogfooded) plugins."""
    from cad2sim.plugins.engines.native import NativeEnginePlugin
    from cad2sim.plugins.engines.openflow3d import OpenFlow3DEnginePlugin
    from cad2sim.plugins.inputs.cad_dxf import CadDxfPlugin
    from cad2sim.plugins.inputs.doc_excel import DocExcelPlugin
    from cad2sim.plugins.inputs.doc_markdown import DocMarkdownPlugin
    from cad2sim.plugins.inputs.doc_pptx import DocPptxPlugin
    from cad2sim.plugins.inputs.preset_json import PresetJsonPlugin
    from cad2sim.plugins.middleware.conservation_guard import ConservationGuardPlugin
    from cad2sim.plugins.middleware.physics_validator import PhysicsValidatorPlugin
    from cad2sim.plugins.middleware.verification_gate import VerificationGatePlugin
    from cad2sim.plugins.outputs.compare_html import CompareHtmlPlugin
    from cad2sim.plugins.outputs.html_bundle import HtmlBundlePlugin
    from cad2sim.plugins.outputs.mcp_server import McpServerPlugin
    from cad2sim.plugins.outputs.report_html import ReportHtmlPlugin
    from cad2sim.plugins.outputs.web_25d import Web25dPlugin
    from cad2sim.plugins.strategies.fifo_default import ContinuousStrategy, FifoDefaultStrategy
    from cad2sim.plugins.strategies.palletizing_priority import PalletizingPriorityStrategy
    from cad2sim.plugins.strategies.policies import CompositePolicyStrategy

    reg = PluginRegistry()
    for cls in (
        CadDxfPlugin,
        DocExcelPlugin,
        DocMarkdownPlugin,
        DocPptxPlugin,
        PresetJsonPlugin,
        PhysicsValidatorPlugin,
        VerificationGatePlugin,
        ConservationGuardPlugin,
        FifoDefaultStrategy,
        ContinuousStrategy,
        PalletizingPriorityStrategy,
        CompositePolicyStrategy,
        NativeEnginePlugin,
        OpenFlow3DEnginePlugin,
        Web25dPlugin,
        HtmlBundlePlugin,
        CompareHtmlPlugin,
        ReportHtmlPlugin,
        McpServerPlugin,
    ):
        reg.register(cls)
    return reg
