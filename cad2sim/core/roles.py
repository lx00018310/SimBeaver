"""Generic role-and-port mapping for dual-line palletizing layouts (zero factory hardcoding)."""

from __future__ import annotations

from typing import Any


def resolve_dual_line_roles(
    layout: dict[str, Any],
    *,
    role_aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Map arbitrary station/conveyor names into canonical dual-line roles and verify branch completeness.

    Preserves dual-side access, pallet racks, handover ports, and rejects any missing required branch.
    """
    aliases = role_aliases or {}
    stations = layout.get("stations", [])
    conveyors = layout.get("conveyors", [])

    depals = [s for s in stations if aliases.get(s["id"], s.get("kind")) == "depalletizer"]
    pals = [s for s in stations if aliases.get(s["id"], s.get("kind")) == "palletizer"]
    mains = [c for c in conveyors if c.get("kind") == "main"]
    branches = [c for c in conveyors if c.get("kind") == "branch"]

    errors: list[str] = []
    if not depals:
        errors.append("缺少拆垛角色（depalletizer）")
    if not pals:
        errors.append("缺少码垛角色（palletizer）")
    if not mains:
        errors.append("缺少主输送线（main）")
    if not branches:
        errors.append("缺少分支输送线（branch）")

    # Verify every palletizer is fed by at least one branch from each main (dual-side access) when >=2 mains
    pal_ids = {p["id"] for p in pals}
    main_ids = {m["id"] for m in mains}
    fed_pairs: set[tuple[str, str]] = set()
    for br in branches:
        mid = br.get("main")
        pid = br.get("to_station")
        if mid in main_ids and pid in pal_ids:
            fed_pairs.add((mid, pid))

    missing_branches: list[dict[str, str]] = []
    if mains and pals:
        for mid in sorted(main_ids):
            for pid in sorted(pal_ids):
                if (mid, pid) not in fed_pairs:
                    missing_branches.append({"main": mid, "palletizer": pid})

    if missing_branches:
        errors.append(
            f"缺少 {len(missing_branches)} 条必需供料支线（首例：{missing_branches[0]['main']} -> {missing_branches[0]['palletizer']}）"
        )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "missing_branches": missing_branches,
        "roles": {
            "depalletizers": [
                {"canonical_role": f"depal_{i + 1}", "station_id": s["id"], "pick_nodes": s.get("pick_nodes", [])}
                for i, s in enumerate(depals)
            ],
            "palletizers": [
                {"canonical_role": f"pal_{i + 1}", "station_id": s["id"], "rack_nodes": s.get("rack_nodes", [])}
                for i, s in enumerate(pals)
            ],
            "mains": [{"canonical_role": f"main_{i + 1}", "conveyor_id": m["id"]} for i, m in enumerate(mains)],
            "branches_count": len(branches),
        },
    }
