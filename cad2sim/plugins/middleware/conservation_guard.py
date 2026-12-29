"""Built-in Post-Simulation Conservation & Sanity Audit Middleware."""

from __future__ import annotations

from typing import Any

from cad2sim.runtime.contracts import MiddlewarePlugin, PluginManifest


class ConservationGuardPlugin(MiddlewarePlugin):
    manifest = PluginManifest(
        id="conservation-guard",
        name="Material Conservation & Bound Guard",
        kind="middleware",
        version="0.1.0",
        entrypoint="cad2sim.plugins.middleware.conservation_guard:ConservationGuardPlugin",
        builtin=True,
    )

    def after_simulate(self, bundle: dict[str, Any], trace: dict[str, Any]) -> dict[str, Any]:
        issues: list[dict[str, str]] = []
        kpis = trace.get("kpis", {})
        delivered = int(kpis.get("delivered_boxes", 0))
        target = int(kpis.get("target_boxes", 0))
        in_transit = int(kpis.get("in_transit_boxes", 0))
        remaining = int(kpis.get("remaining_boxes", 0))

        if not kpis.get("conservation_ok") or delivered + in_transit + remaining != target:
            issues.append(
                {
                    "path": "trace.kpis.conservation",
                    "message": f"Conservation mismatch: delivered({delivered}) + in_transit({in_transit}) + remaining({remaining}) != target({target})",
                    "severity": "error",
                }
            )

        from collections import Counter

        by_line = Counter(m[4] for m in trace["movements"])
        if any(by_line[i] > line["boxes"] for i, line in enumerate(trace["lines"])):
            issues.append(dict(path="trace.lines", message="订单行超发", severity="error"))
        if any(
            min(f["delivered"], f["in_transit"], f["remaining"]) < 0
            or f["delivered"] + f["in_transit"] + f["remaining"] != target
            for f in trace["frames"]
        ):
            issues.append(dict(path="trace.frames", message="抽样时刻不守恒", severity="error"))
        for vehicle in trace["vehicles"]:
            if any(a["end"] > b["start"] + 1e-6 for a, b in zip(vehicle["trips"], vehicle["trips"][1:])):
                issues.append(dict(path=vehicle["id"], message="车辆任务重叠", severity="error"))
        for key in ("agv_utilization", "palletizer_utilization", "depalletizer_utilization"):
            val = float(kpis.get(key, 0.0))
            if not (-1e-6 <= val <= 1.0 + 1e-6):
                issues.append(
                    {"path": f"trace.kpis.{key}", "message": f"Out of [0,1]: {val}", "severity": "error"}
                )

        ok = not any(i["severity"] == "error" for i in issues)
        kpis["conservation_ok"] = ok
        return {"ok": ok, "issues": issues, "artifacts": {"conservation_ok": ok}}
