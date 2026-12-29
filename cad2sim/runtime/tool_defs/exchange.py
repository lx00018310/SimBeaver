"""Tool definitions for single-vehicle multi-line exchange simulation."""

from __future__ import annotations

from cad2sim.runtime.tool_defs._common import register_mcp_bridge_tools


class ExchangeHandlersMixin:
    pass


def register(catalog) -> None:
    register_mcp_bridge_tools(catalog, allowed_names={"simulate_exchange", "audit_exchange", "export_exchange"})
