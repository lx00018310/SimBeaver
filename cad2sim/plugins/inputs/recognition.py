"""Evidence-based suggestions. Geometry alone never determines an equipment role."""

from collections import defaultdict
import math
import re
import unicodedata

NAMES = {
    "depalletizer": r"拆垛|卸垛|拆盘|拆板|拆码分离|\bDE\s*PAL(?:LETIZ(?:ER|ING))?\b",
    "palletizer": r"码垛|堆垛机器人|码盘|装垛|\bPALLETIZ(?:ER|ING)\b",
    "asrs_supply": r"整板出库|原料出库|供料口|来料口|上料口|\b(?:INFEED|SUPPLY DOCK)\b",
    "asrs_finished": r"成品(?:入库|回库|口)|零头接驳点|下料口|\b(?:OUTFEED|FINISHED DOCK)\b",
    "vision": r"视觉(?:复核|门架|相机|检测)|读码器|扫码门|\b(?:VISION|SCANNER)\b",
    "shelf": r"货架|立体仓储架|\b(?:SHELF|RACK)\b",
    "buffer": r"缓存(?:区|位|库)|暂存区|\bBUFFER\b",
    "branch": r"支输送线|支线|分支输送|分拣线|\b(?:BRANCH|DIVERT)\b",
    "main": r"主线|主输送|输送(?:机|线|带)|皮带线|辊筒线|滚筒线|滚道线|\b(?:CONVEYOR|CV|BELT|ROLLER)\b",
    "two_way": r"(?:AGV|AMR).*(?:双向|TWO WAY|BIDIRECTIONAL)|双向.*(?:AGV|AMR)",
    "lane": r"(?:AGV|AMR).*(?:单向|行驶|路径|车道|路线|LANE|PATH|ROUTE)",
}
LINES = {"main", "branch", "lane", "two_way"}


def roles(label):
    clean = re.sub(r"[_\-./\s]+", " ", unicodedata.normalize("NFKC", label).upper())
    if re.search("文字|标注|尺寸|图例|注释|预留|拆除|废弃|TEXT|DIMENSION|LEGEND", clean):
        return set()
    found = {key for key, pattern in NAMES.items() if re.search(pattern, clean)}
    if "branch" in found:
        found.discard("main")
    if "two_way" in found:
        found.discard("lane")
    return found


def block_sizes(entities):
    sizes = defaultdict(set)
    for e in entities:
        if e.get("name") and e["type"] == "INSERT":
            xy = zip(*e["points"])
            sizes["block:" + e["name"]].add(tuple(sorted(round(max(axis) - min(axis)) for axis in xy)))
    return {k: [list(v) for v in sorted(a)] for k, a in sizes.items()}


def template_for(cad, mapping):
    named = {k: v for k, v in mapping.items() if k.startswith(("block:", "layer:"))}
    sizes = block_sizes(cad.get("entities", []))
    return dict(mapping=named, sizes_mm={k: sizes[k] for k in named if k in sizes})


def match_template(template, entities):
    sizes = block_sizes(entities)
    layers = {"layer:" + e["layer"] for e in entities}
    matched = {}
    for key, role in template.get("mapping", {}).items():
        if key in layers or (key in sizes and sizes[key] == template.get("sizes_mm", {}).get(key)):
            matched[key] = role
    return matched


def recognize(entities, mapping):
    """Associate an annotation to the nearest unique footprint, then compare peers."""
    groups = defaultdict(list)
    labels = []
    footprints = []
    hints = defaultdict(list)
    ambiguous = set()
    for e in entities:
        tag, k = e["id"], e["type"]
        if k in ("TEXT", "MTEXT", "ATTRIB") and e.get("text") and not e.get("manual"):
            if e.get("role") == "ignore" or "id:" + tag in mapping:
                continue
            if found := roles(e["text"]) - LINES:
                labels.append((e, found))
            continue
        if e["role"] and k == "INSERT":
            x, y = zip(*e["points"])
            footprints.append(
                (e, ((min(x) + max(x)) / 2, (min(y) + max(y)) / 2), (max(x) - min(x), max(y) - min(y)))
            )
        if e["role"] or k not in ("INSERT", "LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE"):
            continue
        block = k == "INSERT"
        key = (
            "block:" + e["name"]
            if block and e.get("name")
            else "id:" + tag
            if k == "CIRCLE" or e["layer"] == "0"
            else "layer:" + e["layer"]
        )
        groups[key].append(e)
        x, y = zip(*e["points"])
        center = ((min(x) + max(x)) / 2, (min(y) + max(y)) / 2)
        span = (max(x) - min(x), max(y) - min(y))
        if block or k == "CIRCLE":
            footprints.append((e, center, span))
        for source in (e.get("name", ""), e["layer"], *e.get("attributes", [])):
            for role in roles(source):
                if (role in LINES) == (not block and k != "CIRCLE"):
                    hints[tag].append((role, source))
        if not block and k != "CIRCLE" and len(e["points"]) > 2 and e["points"][0] == e["points"][-1]:
            ambiguous.add(tag)
    for label, kinds in labels:
        point = label["points"][0]
        hits = []
        for e, center, (w, h) in footprints:
            distance = math.dist(point, center)
            if distance <= max(500, math.hypot(w, h) * 0.9):
                hits.append((distance, e))
        hits.sort(key=lambda pair: pair[0])
        if not hits:
            continue
        if len(hits) > 1 and hits[1][0] - hits[0][0] < max(1, 0.15 * hits[0][0]):
            ambiguous.update(e["id"] for _, e in hits[:2])
            continue
        distance, e = hits[0]
        for role in kinds:
            hints[e["id"]].append((role, f"{label['text']} · 距中心 {distance:.0f} mm"))
        if label["role"] in kinds and label["layer"] not in ("STATION_PAL", "STATION_DEPAL"):
            label["role"] = ""  # The block carries the location, not the text insertion point.
    results = []
    for key, peers in groups.items():
        evidence = [h for e in peers for h in hints[e["id"]]]
        choices = {r for r, _ in evidence}
        if not choices and not key.startswith("block:"):
            continue
        conflicts = len(choices) > 1 or any(e["id"] in ambiguous for e in peers)
        # Mixing drawing primitives on one layer is common. Do not generalize a
        # station or a centreline to unrelated entities in that layer.
        if key.startswith("layer:") and (
            any(not hints[e["id"]] for e in peers)
            or any(
                e["layer"] == key[6:] and e["type"] not in ("LINE", "LWPOLYLINE", "POLYLINE")
                for e in entities
            )
        ):
            conflicts = True
        role = next(iter(choices)) if len(choices) == 1 and not conflicts else ""
        supported = sum(bool(hints[e["id"]]) for e in peers)
        certain = role and supported == len(peers)
        samples = []
        for e in peers:
            x, y = zip(*e["points"])
            if len(samples) < 4:
                samples.append(
                    dict(
                        id=e["id"],
                        bounds=[min(x), min(y), max(x), max(y)],
                        labels=sorted(set(r for r, _ in hints[e["id"]])),
                    )
                )
            if certain:
                e["role"] = role
                e["inferred"] = True
        reason = list(dict.fromkeys(label for _, label in evidence))[:3]
        results.append(
            dict(
                key=key,
                role=role,
                count=len(peers),
                supported=supported,
                samples=samples,
                evidence=reason,
                status="conflict"
                if conflicts
                else "inferred"
                if certain
                else "suggested"
                if role
                else "unknown",
            )
        )
    return sorted(results, key=lambda r: (r["status"] == "unknown", -r["count"], r["key"]))
