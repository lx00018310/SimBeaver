"""Human-reviewed process choices. No model response is executable project code."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from cad2sim.plugins.inputs.cad_dxf import ROLES


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    role: Literal[
        "main",
        "branch",
        "lane",
        "two_way",
        "depalletizer",
        "palletizer",
        "asrs_supply",
        "asrs_finished",
        "column",
        "rack",
        "marker",
        "vision",
    ]
    points: list[tuple[float, float]]


class Design(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    text: str = Field(default="", max_length=16000)
    mode: Literal["palletizing", "conveyor", "agv", ""] = ""
    unit_mm: float | None = Field(default=None, gt=0)
    unit_override_reason: str = Field(default="", max_length=1000)
    road_snap_mm: float = Field(default=5.0, ge=0)
    mapping: dict[str, str] = {}
    reverse: list[str] = []
    route_source: str = ""
    intent: list[dict] = []
    template: dict = {}
    marks: list[Mark] = []
    params: dict = {}
    rules: dict = {}
    layout: dict = {}

    def checked(self):
        if set(self.params) - {
            "physical",
            "equipment",
            "agv",
            "demand",
            "shift_hours",
            "version",
            "seed",
            "assumptions",
        }:
            raise ValueError(
                "参数只支持 physical、equipment、agv、demand、shift_hours、seed、assumptions 和 version"
            )
        if (
            set(self.template) - {"mapping", "sizes_mm"}
            or not isinstance(self.template.get("mapping", {}), dict)
            or not isinstance(self.template.get("sizes_mm", {}), dict)
            or any(
                not isinstance(v, str) or v not in ROLES or not k.startswith(("layer:", "block:"))
                for k, v in self.template.get("mapping", {}).items()
            )
        ):
            raise ValueError("设备映射模板只能包含图层、图块用途和尺寸")
        if any(not key.startswith(("id:", "layer:")) for key in self.reverse):
            raise ValueError("请按图元或图层指定反向线段")
        if set(self.mapping.values()) - set(ROLES):
            raise ValueError("未知图元类型，可选 " + ", ".join(ROLES))
        if set(self.layout) - {
            "station_bindings",
            "stations",
            "conveyors",
            "zones",
            "columns",
            "bounds",
            "vision_portals",
            "road_network",
        }:
            raise ValueError("只可调整设备、线段、区域、立柱、边界、视觉和路网")
        for mark in self.marks:
            size = 2 if mark.role in ("main", "branch", "lane", "two_way") else 1
            if len(mark.points) != size or size == 2 and mark.points[0] == mark.points[1]:
                raise ValueError("人工标注需要一个设备坐标或两个不同端点")
        return self.model_dump(mode="json")


MODES = {
    "palletizing": (
        ["source", "depalletizer", "conveyor", "palletizer", "sink"],
        ["agv", "conveyor", "conveyor", "agv"],
    ),
    "conveyor": (["source", "conveyor", "sink"], ["conveyor", "conveyor"]),
    "agv": (["source", "sink"], ["agv"]),
}


def process_for(mode):
    kinds, links = MODES[mode]
    return dict(
        version="1.0",
        name=mode,
        material_hierarchy=["pallet", "carton"],
        stages=[dict(id=k, kind=k, name=k) for k in kinds],
        flows=[{"from": kinds[i], "to": kinds[i + 1], "transport": t} for i, t in enumerate(links)],
    )


def process_mode(process):
    stages = process.get("stages", [])
    flows = process.get("flows", [])
    ids = {s["id"]: s["kind"] for s in stages}
    if len(ids) != len(stages) or any(f.get("condition") for f in flows):
        raise ValueError("工序 ID 重复或存在尚未支持的条件规则")
    actual = [(ids.get(f["from"]), ids.get(f["to"]), f["transport"]) for f in flows]
    for mode, (kinds, links) in MODES.items():
        if (
            sorted(ids.values()) == sorted(kinds)
            and len(actual) == len(links)
            and set(actual) == set(zip(kinds, kinds[1:], links))
        ):
            return mode
    raise ValueError("工序或物流连接未支持，请核对配零、连续输送或 AGV 搬运流程")


def extract(text):
    """Conservative Chinese quantities, including ordinary Markdown process notes."""
    result = {}
    for group, field, pattern in [
        ("", "shift_hours", r"(?:班次(?:时长)?|运行|每天)\s*[:：]?\s*([\d.]+)\s*(?:小时|h)"),
        (
            "demand",
            "target_pick_boxes",
            r"(?:目标(?:拆零箱数|箱数|配零量)?|配零|输送|搬运)\s*[:：]?\s*(\d+)\s*箱",
        ),
        (
            "physical",
            "conveyor_speed_mps",
            r"(?:输送线?|皮带)(?:速度|带速)?\s*[:：]?\s*([\d.]+)\s*(?:m/s|米/秒)",
        ),
        ("physical", "item_pitch_m", r"箱距\s*[:：]?\s*([\d.]+)\s*(?:m(?!m)|米)"),
        ("equipment", "depalletizer_bpm", r"拆垛机?[^。\n；箱]{0,24}?(?<![\d.])([\d.]+)\s*箱/分"),
        ("equipment", "palletizer_bpm", r"码垛机?[^。\n；箱]{0,24}?(?<![\d.])([\d.]+)\s*箱/分"),
        ("agv", "count", r"AGV\s*(?:数量)?\s*[:：]?\s*(\d+)\s*台"),
        ("agv", "count", r"(\d+)\s*台\s*AGV"),
        ("agv", "speed_mps", r"AGV[^。\n；输送]{0,20}?(?<![\d.])([\d.]+)\s*(?:m/s|米/秒)"),
        ("agv", "dock_seconds", r"对接\s*[:：]?\s*([\d.]+)\s*秒"),
        ("physical", "source_pallet_boxes", r"(?:来料(?:每托)?|整板|(?<!成品)(?<!尾托)每托)\s*[:：]?\s*(\d+)\s*箱"),
        ("physical", "finished_pallet_boxes", r"成品(?:每托)?\s*[:：]?\s*(\d+)\s*箱"),
    ]:
        matches = re.findall(pattern, text, re.I)
        if matches:
            dst = result.setdefault(group, {}) if group else result
            if len(set(map(float, matches))) > 1 or field in dst and dst[field] != float(matches[-1]):
                raise ValueError(f"{field} 有多处不同数值，请明确一个生效值")
            dst[field] = (
                int(matches[-1])
                if field in ("count", "target_pick_boxes", "source_pallet_boxes", "finished_pallet_boxes")
                else float(matches[-1])
            )
    return result


def extract_rules(text):
    """Require a concrete position, duration and unit to introduce a work cell."""
    rules = {}
    steps = []
    pattern = r"第\s*(\d+)\s*段(?:末端|末|后)\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_-]{0,23}?)\s*(?:用时|耗时|节拍)?\s*([\d.]+)\s*秒(?:[，, ]*\s*(\d+)\s*(?:个)?工位并行)?"
    for after, name, seconds, parallel in re.findall(pattern, text):
        steps.append(dict(after=int(after), name=name, seconds=float(seconds), parallel=int(parallel or 1)))
    if steps:
        rules["operations"] = steps
    for key, pattern in [
        ("batch_count", r"分(?:成)?\s*(\d+)\s*批"),
        ("batch", r"(?:只跑|仅运行|只算)第\s*(\d+)\s*批"),
        ("dispatch_buffer_target", r"预拉(?:上限|目标)?\s*(\d+)\s*托"),
        ("wip_idle_seconds", r"半托(?:等待|闲置)\s*(\d+)\s*秒"),
        ("window_hours", r"备货窗口\s*(\d+)\s*小时"),
        ("slice_minutes", r"(?:SKU|组单)切片\s*(\d+)\s*分钟"),
    ]:
        matches = set(re.findall(pattern, text, re.I))
        if len(matches) > 1:
            raise ValueError(f"{key} 取值冲突")
        if matches:
            rules[key] = int(matches.pop())
    if re.search("全部批次|所有批次", text):
        rules["batch"] = None
    for sid, rate in re.findall(r"\b([A-Z][A-Z0-9_-]*\d)\s*(?:节拍|速度|改为)?\s*([\d.]+)\s*箱/分", text, re.I):
        rules.setdefault("station_bpm", {})[sid.upper()] = float(rate)
    for key, positive, negative in [
        ("enable_wip_buffer", "启用半托中转", "关闭半托中转"),
        ("empty_pallet_mode", "AGV补空托", "定时换托"),
    ]:
        if positive in text and negative in text:
            raise ValueError(f"{key} 同时指定两种方式")
        if positive in text or negative in text:
            rules[key] = (
                positive in text
                if key == "enable_wip_buffer"
                else "agv_supply"
                if positive in text
                else "fixed_time"
            )
    return rules


def infer_mode(text):
    if re.search("拆垛|码垛|配零", text):
        return "palletizing"
    if "输送" in text and "AGV" not in text.upper():
        return "conveyor"
    if "AGV" in text.upper() and "输送" not in text:
        return "agv"
    return ""

