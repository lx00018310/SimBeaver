"""Common model-space checks for native and third-party simulation boundaries."""

from itertools import pairwise
from math import dist, isfinite

from cad2sim.core.model import digest
from cad2sim.quality.cad_overlay import EPS_MM, _covered


def _xy(item):
    return (item["x"], item["y"])


def _inside(p, bounds):
    return all(
        isfinite(value)
        and bounds[axis + "_min"] - EPS_MM <= value <= bounds[axis + "_max"] + EPS_MM
        for axis, value in zip("xy", p)
    )


def _points(layout):
    for s in layout["stations"]:
        yield s["id"], _xy(s)
        for field in ("racks", "infeed_slots", "infeed_belt", "empty_belt"):
            for point in s.get(field, []):
                yield s["id"] + "." + field, point
        for field in ("stand", "out_pt", "b_slot", "empty_slot"):
            if s.get(field):
                yield s["id"] + "." + field, s[field]
    for belt in layout["conveyors"]:
        for p in (belt["start"], belt["end"], *belt.get("diverters", [])):
            yield belt["id"], p
    for node in layout["road_network"]["nodes"] + layout.get("vision_portals", []):
        yield node["id"], _xy(node)
    for key in ("columns", "turn_markers"):
        for p in layout.get(key, []):
            yield key, p
    for zone in layout.get("zones", []):
        for which in ("min", "max"):
            yield zone["id"], (zone["x_" + which], zone["y_" + which])
        for key in ("slots", "bays"):
            for point in zone.get(key, []):
                yield zone["id"], point[:2]


def _network(layout):
    network = layout["road_network"]
    nodes = {n["id"]: _xy(n) for n in network["nodes"]}
    edges = set()
    for edge in network["edges"]:
        a, b = edge["from"], edge["to"]
        if a not in nodes or b not in nodes:
            raise ValueError(f"路段引用未知节点 {a} → {b}")
        edges.add((a, b))
        if edge.get("bidirectional"):
            edges.add((b, a))
    return nodes, edges


def check_layout(layout, cad=None):
    """Bind the checked geometry to the exact ingested layout, including overrides."""
    cad = cad or {}
    if not layout:
        raise ValueError("没有可核对的布局")
    bounds = layout["bounds"]
    if any(
        not isfinite(bounds[k]) for k in ("x_min", "x_max", "y_min", "y_max")
    ) or any(bounds[ax + "_min"] > bounds[ax + "_max"] for ax in "xy"):
        raise ValueError("模型范围无效")
    if cad and (
        not cad.get("unit_mm")
        or cad["unit_mm"] <= 0
        or not isfinite(cad["unit_mm"])
        or layout["unit_m"] != 0.001
    ):
        raise ValueError("图纸单位未确认或模型未转换为毫米")
    if not isfinite(layout["unit_m"]) or layout["unit_m"] <= 0:
        raise ValueError("布局单位无效")
    for key in ("stations", "conveyors"):
        ids = [item["id"] for item in layout[key]]
        if len(ids) != len(set(ids)):
            raise ValueError("几何对象编号重复")
    for name, p in _points(layout):
        if not _inside(p, bounds):
            raise ValueError(f"几何越界 {name} {p}，请核对图纸坐标、单位和范围")
    nodes, edges = _network(layout)
    if len(nodes) != len(layout["road_network"]["nodes"]):
        raise ValueError("路网节点编号重复")
    for belt in layout["conveyors"]:
        length = dist(belt["start"], belt["end"]) * layout["unit_m"]
        if (
            not length
            or not isfinite(belt["length_m"])
            or abs(length - belt["length_m"]) > 0.000501
        ):
            raise ValueError(f"输送段 {belt['id']} 与几何长度不一致")
    entities = {e["id"]: e for e in cad.get("entities", []) if not e.get("manual")}
    if cad and not entities:
        raise ValueError("缺少原图几何证据")
    manual = {e["id"]: e for e in cad.get("entities", []) if e.get("manual")}
    manual_roads = [
        seg
        for e in manual.values()
        if e.get("role") in ("lane", "two_way")
        for seg in pairwise(e["points"])
    ]
    centerlines = []
    for e in entities.values():
        if e.get("role") in ("lane", "two_way") or (
            layout.get("annotation") and e["type"] in ("LINE", "LWPOLYLINE", "POLYLINE")
        ):
            centerlines.extend(pairwise(e["points"]))
    bound_ids = []
    bound_racks = set()
    covered_belts = []
    covered_edges = []
    # A terminal can share its junction's XY. Older models omit cost_units,
    # in which case the router uses the physical (zero) distance.
    terminals = {
        n["id"]
        for n in layout["road_network"]["nodes"]
        if n.get("leaf") or n.get("home")
    }
    aliases = set()
    for edge in layout["road_network"]["edges"]:
        a, b = edge["from"], edge["to"]
        if nodes[a] != nodes[b]:
            continue
        if (
            a == b
            or not terminals.intersection((a, b))
            or edge.get("cost_units", 0) != 0
        ):
            raise ValueError(f"路段 {a} → {b} 长度为零")
        aliases.add((a, b))
        if edge.get("bidirectional"):
            aliases.add((b, a))
    if entities:
        xs, ys = zip(*(p for e in entities.values() for p in e["points"]))
        limits = {
            "x_min": min(xs),
            "x_max": max(xs),
            "y_min": min(ys),
            "y_max": max(ys),
        }

        def match_center(label, point, entity):
            if not entity:
                raise ValueError(f"{label} 缺少绑定图元")
            # Bound annotations can use integer mm per coordinate.
            tol = 0.501 if layout.get("annotation") else EPS_MM
            for v, coords in zip(point, zip(*entity["points"]), strict=True):
                if abs(v - (min(coords) + max(coords)) / 2) > tol:
                    raise ValueError(f"{label} 偏离绑定图元 {entity['id']}")

        for s in layout["stations"]:
            if not _inside(_xy(s), limits):
                raise ValueError(f"工位 {s['id']} 超出原图范围")
            e = entities.get(s.get("entity")) or manual.get(s.get("entity"))
            if not e and (s.get("entity") or not layout.get("annotation")):
                raise ValueError(f"工位 {s['id']} 缺少图元绑定或确认标注")
            if e:
                match_center(f"工位 {s['id']}", _xy(s), e)
                if e["type"] not in ("TEXT", "MTEXT", "POINT"):
                    bound_ids.append(s["id"])
            if "rack_entities" in s:
                if len(s["rack_entities"]) != len(s.get("racks", [])):
                    raise ValueError(f"工位 {s['id']} 托位绑定数量错误")
                for rack, ref in zip(s["racks"], s["rack_entities"]):
                    if ref in bound_racks:
                        raise ValueError(f"托位图元重复绑定 {ref}")
                    match_center(f"工位 {s['id']} 托位", rack, entities.get(ref))
                    bound_racks.add(ref)
        for c in layout["conveyors"]:
            a, b = c["start"], c["end"]
            if not all(_inside(p, limits) for p in (a, b)):
                raise ValueError(f"输送段 {c['id']} 超出原图范围")
            e = entities.get(c.get("entity"))
            if not e and c.get("entity") in manual:
                if not _covered(a, b, pairwise(manual[c["entity"]]["points"])):
                    raise ValueError(f"输送段 {c['id']} 偏离人工标注")
                continue
            if not e and (c.get("entity") or not layout.get("annotation")):
                raise ValueError(f"输送段 {c['id']} 缺少图元绑定或确认标注")
            if e:
                if not _covered(a, b, pairwise(e["points"])):
                    raise ValueError(f"输送段 {c['id']} 偏离绑定图元 {e['id']}")
                covered_belts.append(c["id"])
            elif _covered(a, b, centerlines):
                covered_belts.append(c["id"])
        from cad2sim.plugins.inputs.cad_dxf import _point_to_segment_projection
        snap = (cad.get("topology_diagnostics") or {}).get("snap_mm", 0)

        def road_covered(a, b, lines):
            if _covered(a, b, lines):
                return True
            return snap > 0 and any(
                all(_point_to_segment_projection(p, u, v)[0] <= snap + 1e-6 for p in (a, b))
                for u, v in lines
            )

        for a, b in edges:
            if not all(_inside(p, limits) for p in (nodes[a], nodes[b])):
                raise ValueError(f"路段 {a} → {b} 超出原图范围")
            if (a, b) in aliases:
                continue
            if road_covered(nodes[a], nodes[b], centerlines):
                covered_edges.append([a, b])
            elif not layout.get("annotation") and not road_covered(
                nodes[a], nodes[b], manual_roads
            ):
                raise ValueError(f"路段 {a} → {b} 没有连续原图依据")
    verified = len(covered_belts) + len(covered_edges)
    return {
        "layout_key": digest(layout),
        "drawing": cad.get("sha256"),
        "unit_mm": cad.get("unit_mm"),
        "unit_m": layout["unit_m"],
        "basis": "annotation"
        if cad and layout.get("annotation")
        else "cad"
        if cad
        else "model_only",
        "stations": len(layout["stations"]),
        "bound_stations": len(bound_ids),
        "bound_racks": len(bound_racks),
        "bound_ids": bound_ids,
        "covered_belts": covered_belts,
        "covered_edges": sorted(covered_edges),
        "coincident_transfers": len(aliases),
        "verified_segments": verified,
        "estimated_segments": len(edges)
        - len(aliases)
        + len(layout["conveyors"])
        - verified,
        "diagnostic": cad.get("diagnostic", ""),
    }


def check_binding(layout, report):
    if not report or report.get("layout_key") != digest(layout):
        raise ValueError("布局与几何核验记录不一致，请重新解析并运行")
    return report


class ConveyorStepError(ValueError):
    """Keep step errors reportable alongside other independent route failures."""


def _check_steps(expected, actual):
    # The player interpolates steps, so a correct route outline alone is insufficient.
    steps = []
    for i, segment in enumerate(expected["segments"]):
        start, end = expected["points"][i : i + 2]
        steps.append([start, end])
        for op in expected["operations"]:
            if op["after"] == segment:
                steps.append([end, end, op["name"]])
    if steps != [step[2:] for step in actual.get("steps", [])]:
        raise ConveyorStepError("输送回放分段偏离封存路线或工位")


def check_native(layout, process, params, trace):
    """Replay must use the same directed roads and conveyor points as the model."""
    from cad2sim.kernel.topology import compile_routes

    expected = compile_routes(layout, process, params)
    actual = trace["topology"]
    if expected["mode"] != actual.get("mode"):
        raise ValueError("轨迹模式与封存工艺不一致")
    for key in ("origin", "destination", "docks"):
        if expected.get(key) != actual.get(key):
            raise ValueError("回放接驳点与工艺布局不一致")
    if len(expected["routes"]) != len(actual["routes"]):
        raise ValueError("回放路线数量不一致")
    for a, b in zip(expected["routes"], actual["routes"]):
        for key in (
            "points",
            "segments",
            "operations",
            "main",
            "branch",
            "depal",
            "pal",
            "length_m",
        ):
            if digest(a.get(key)) != digest(b.get(key)):
                raise ValueError(f"回放路线偏离模型 {key}")
        if expected["mode"] == "conveyor":
            _check_steps(a, b)
    for row in trace.get("movements", []):
        index = row[3]
        if (expected["mode"] == "agv" and index != -1) or (
            expected["mode"] != "agv" and not (0 <= index < len(expected["routes"]))
        ):
            raise ValueError("物料轨迹引用未知路径")
    nodes, edges = _network(layout)
    count = 0
    for vehicle in trace.get("vehicles", []):
        previous = vehicle["home"]
        if previous not in nodes:
            raise ValueError("车辆初始位置不在路网内")
        for trip in vehicle["trips"]:
            for key in ("empty", "loaded"):
                path = trip[key]
                if (
                    not path
                    or previous != path[0]
                    or any(edge not in edges for edge in pairwise(path))
                ):
                    raise ValueError(f"车辆 {vehicle['id']} 的 {key} 路径跳点或逆行")
                previous = path[-1]
            count += 1
    return {"routes": len(actual["routes"]), "checked_trips": count}


def check_openflow(layout, scenario, process):
    """Cross-check the engine output independently in metres on the X/-Z plane."""
    belts = {"belt_" + b["id"]: b for b in layout["conveyors"]}
    end = None
    stations = 0
    operations = process.get("rules", {}).get("operations", [])
    expected_stations = []

    def match(p, xy):
        if (
            not xy
            or len(p) != 3
            or not all(map(isfinite, p))
            or p[1] != 0.8
            or dist((p[0], -p[2]), [v * layout["unit_m"] for v in xy]) > 1e-6
        ):
            raise ValueError("OpenFlow3D 坐标偏离 CAD 布局")

    tracks = 0
    chain = scenario["nodes"]
    if not chain or chain[0]["type"] != "source" or chain[-1]["type"] != "sink":
        raise ValueError("OpenFlow3D 缺少输送入口或出口")
    if any(node["type"] not in ("track", "station") for node in chain[1:-1]):
        raise ValueError("OpenFlow3D 输送链包含未知节点")
    if len({node["id"] for node in chain}) != len(chain):
        raise ValueError("OpenFlow3D 节点编号重复")
    for node, following in pairwise(chain):
        links = node["exits"] if node["type"] == "track" else [node.get("output")]
        if links != [following["id"]]:
            raise ValueError("OpenFlow3D 连接跳过工位或输送段")
    for node in chain:
        if node["type"] == "track":
            belt = belts.pop(node["id"], None)
            path = node["path"]
            if not belt or len(path["segments"]) != 1 or (end and end != belt["start"]):
                raise ValueError("OpenFlow3D 输送路径不一致")
            tracks += 1
            for index, _ in enumerate(
                [op for op in operations if op["after"] in (tracks, belt["id"])], 1
            ):
                expected_stations.append((f"st_{tracks}_{index}", belt["end"]))
            match(path["start"], belt["start"])
            end = belt["end"]
            match(path["segments"][0]["to"], end)
        elif node["type"] == "station":
            if not expected_stations or expected_stations.pop(0) != (node["id"], end):
                raise ValueError("OpenFlow3D 工序位置与模型不一致")
            match(node["position"], end)
            stations += 1
    if expected_stations:
        raise ValueError("OpenFlow3D 遗漏工位")
    if belts:
        raise ValueError("OpenFlow3D 遗漏输送段")
    return {"tracks": len(layout["conveyors"]), "operation_stations": stations}


def check_run(trace):
    """Recheck the sealed run without consulting the current project version."""
    snapshot = trace.get("snapshot") or {}
    if not snapshot or digest(snapshot) != trace.get("snapshot_key"):
        raise ValueError("缺少可核对的运行快照或快照已变化，请重新运行")
    layout = snapshot["layout"]
    report = check_binding(layout, snapshot.get("geometry_check"))
    if trace.get("engine") == "engine-openflow3d":
        checked = check_openflow(layout, trace["scenario"], snapshot["process"])
    else:
        checked = check_native(layout, snapshot["process"], snapshot["params"], trace)
    if trace.get("geometry_check") != {**report, **checked}:
        raise ValueError("运行的几何核验与快照不符")
    return trace["geometry_check"]
