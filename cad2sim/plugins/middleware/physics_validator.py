"""Validate the effective input, including the actual flow and directed network."""

from cad2sim.core.ir import compute_conveyor_capacities
from cad2sim.core.validator import validate_document
from cad2sim.kernel.topology import check_params, compile_routes
from cad2sim.quality.geometry import check_binding, check_layout
from cad2sim.runtime.contracts import MiddlewarePlugin, PluginManifest


class PhysicsValidatorPlugin(MiddlewarePlugin):
    manifest = PluginManifest(
        id="physics-validator",
        name="Physics & Schema Validator",
        kind="middleware",
        version="2.0.0",
        builtin=True,
        entrypoint="cad2sim.plugins.middleware.physics_validator:PhysicsValidatorPlugin",
    )

    def before_simulate(self, bundle):
        issues = []
        artifacts = {}

        def issue(path, msg):
            issues.append(dict(path=path, message=msg, severity="error"))

        for kind in ("layout", "process", "params"):
            doc = bundle.get(kind)
            if not doc:
                issue(
                    kind,
                    {
                        "layout": "请导入图纸或标准模型",
                        "process": "请确认工艺流程",
                        "params": "请补充工况参数",
                    }[kind],
                )
                continue
            for err in validate_document(kind, doc):
                issue(kind + "." + err.path, err.message)
        if not issues:
            params = bundle["params"]
            try:
                if bundle.get("geometry_check") and not bundle.get("cad"):
                    geometry = check_binding(bundle["layout"], bundle["geometry_check"])
                else:
                    geometry = check_layout(bundle["layout"], bundle.get("cad"))
                artifacts["geometry_check"] = geometry
                from cad2sim.plugins.strategies.policies import check_rule_hook_support
                supported, reason = check_rule_hook_support(bundle["process"])
                if not supported:
                    issue("process.rules", reason)
                topology = compile_routes(bundle["layout"], bundle["process"], params)
                artifacts["topology"] = topology
                check_params(topology["mode"], params)
                if topology["mode"] != "agv":
                    artifacts["conveyor_capacities"] = compute_conveyor_capacities(
                        bundle["layout"], params["physical"]["item_pitch_m"]
                    )
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                issue("process", str(exc))
        return dict(ok=not issues, issues=issues, artifacts=artifacts)
