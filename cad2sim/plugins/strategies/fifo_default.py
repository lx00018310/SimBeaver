"""Order dispatch strategies."""

from __future__ import annotations

from typing import Any

from cad2sim.runtime.contracts import PluginManifest, StrategyPlugin


class FifoDefaultStrategy(StrategyPlugin):
    manifest = PluginManifest(
        id="fifo-default",
        name="FIFO Default Strategy",
        kind="strategy",
        version="0.1.0",
        entrypoint="cad2sim.plugins.strategies.fifo_default:FifoDefaultStrategy",
        builtin=True,
    )

    def rank_orders(self, orders: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
        return sorted(orders, key=lambda o: (o.get("release_minute", 0.0), o.get("order_id", "")))

    def choose_palletizer(
        self,
        sku: str,
        palletizers: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> str | None:
        if not palletizers:
            return None
        return min(palletizers, key=lambda p: p["queue_boxes"])["id"]


class ContinuousStrategy(FifoDefaultStrategy):
    """The dual-line scheduler compares spread and compact SKU assignments."""
    supported_engines = ("dual_line", "dual_line_shipping")
    manifest = PluginManifest(
        id="continuous",name="拆垛连续作业优先",kind="strategy",version="1.0.0",
        entrypoint="cad2sim.plugins.strategies.fifo_default:ContinuousStrategy",builtin=True,
    )
