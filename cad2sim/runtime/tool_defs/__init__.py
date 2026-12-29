"""Domain-organized tool definitions and handler mixins for ToolCatalog."""

from __future__ import annotations

from cad2sim.runtime.tool_defs import (
    cad,
    delivery,
    exchange,
    git_ops,
    modeling,
    optimization,
    project,
    quality,
    recipes,
    simulation,
)
from cad2sim.runtime.tool_defs.cad import CadHandlersMixin
from cad2sim.runtime.tool_defs.delivery import DeliveryHandlersMixin
from cad2sim.runtime.tool_defs.exchange import ExchangeHandlersMixin
from cad2sim.runtime.tool_defs.git_ops import GitOpsHandlersMixin
from cad2sim.runtime.tool_defs.modeling import ModelingHandlersMixin
from cad2sim.runtime.tool_defs.optimization import OptimizationHandlersMixin
from cad2sim.runtime.tool_defs.project import ProjectHandlersMixin
from cad2sim.runtime.tool_defs.quality import QualityHandlersMixin
from cad2sim.runtime.tool_defs.recipes import RecipesHandlersMixin
from cad2sim.runtime.tool_defs.simulation import SimulationHandlersMixin

ALL_HANDLER_MIXINS = (
    ProjectHandlersMixin,
    CadHandlersMixin,
    ModelingHandlersMixin,
    SimulationHandlersMixin,
    OptimizationHandlersMixin,
    QualityHandlersMixin,
    DeliveryHandlersMixin,
    RecipesHandlersMixin,
    ExchangeHandlersMixin,
    GitOpsHandlersMixin,
)


def register_all(catalog) -> None:
    """Register all domain tool definitions on the given ToolCatalog."""
    git_ops.register(catalog)
    exchange.register(catalog)
    cad.register(catalog)
    modeling.register(catalog)
    quality.register(catalog)
    recipes.register(catalog)
    simulation.register(catalog)
    optimization.register(catalog)
    delivery.register(catalog)
    project.register(catalog)


__all__ = [
    "ALL_HANDLER_MIXINS",
    "CadHandlersMixin",
    "DeliveryHandlersMixin",
    "ExchangeHandlersMixin",
    "GitOpsHandlersMixin",
    "ModelingHandlersMixin",
    "OptimizationHandlersMixin",
    "ProjectHandlersMixin",
    "QualityHandlersMixin",
    "RecipesHandlersMixin",
    "SimulationHandlersMixin",
    "register_all",
]
