"""Palletizing-Priority Strategy Plugin (high-throughput continuous palletizing policy)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from cad2sim.runtime.contracts import PluginManifest, StrategyPlugin


class PalletizingPriorityStrategy(StrategyPlugin):
    interleave = True
    manifest = PluginManifest(
        id="palletizing-priority",
        name="Palletizing-First SKU-Overlap Strategy",
        kind="strategy",
        version="0.1.0",
        entrypoint="cad2sim.plugins.strategies.palletizing_priority:PalletizingPriorityStrategy",
        builtin=True,
    )

    def rank_orders(self, orders: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
        """Prioritize orders with high SKU overlap across active robots, then larger box volume."""
        sku_freq = Counter(o["sku"] for o in orders)
        ranked = sorted(orders, key=lambda o: (o.get("release_minute",0),
                        -sku_freq[o["sku"]], o["sku"], -int(o["boxes"])))
        # Limit SKU sharing to a wave of open orders. Global SKU order otherwise
        # repeatedly evicts unfinished pallets when the plant has few docks.
        width = len({r["pal"] for r in context.get("routes",[]) if "pal" in r})
        if not width:
            return ranked
        position = {}
        for row in ranked:
            position.setdefault(row["order_id"],len(position))
        return sorted(ranked,key=lambda row: position[row["order_id"]]//width)

    def choose_palletizer(
        self,
        sku: str,
        palletizers: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> str | None:
        """Prefer palletizers already matching the SKU or closest to starvation (lowest buffer)."""
        if not palletizers:
            return None
        return min(
            palletizers,
            key=lambda p: (
                p["queue_boxes"],
                0 if p.get("active_sku") == sku else 1,
                p["busy_until"],
            ),
        )["id"]
