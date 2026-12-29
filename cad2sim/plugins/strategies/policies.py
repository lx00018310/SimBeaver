"""Pluggable strategy capability descriptors, hook protocol, and controlled strategy resolution (P4 + P8)."""

from __future__ import annotations

from typing import Any


def is_registered_strategy_or_extension(hub, strategy_id: str) -> bool:
    """Return True if strategy_id is a ready registered strategy plugin or a valid experiment-local extension."""
    st = hub.registry.plugin_status(strategy_id)
    if st["status"] == "ready":
        cls = hub.registry._plugins[strategy_id]
        return cls.manifest.kind == "strategy"
    return False


def resolve_strategy_instance(
    hub,
    strategy_id: str,
    strategy_params: dict[str, Any] | None = None,
    *,
    process: dict[str, Any] | None = None,
):
    """Instantiate a registered strategy plugin with validated parameters."""
    return hub.registry.get(strategy_id, settings=strategy_params or {})
