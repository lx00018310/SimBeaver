"""Built-in Verification Gate Middleware — emits a unified light full-page-scroll Verification HTML."""

from __future__ import annotations

import html
from typing import Any

from cad2sim.core.ir import compute_conveyor_capacities
from cad2sim.gui.light_ui import render_light_page
from cad2sim.runtime.contracts import MiddlewarePlugin, PluginManifest


def render_verification_deck_html(
    *,
    title: str,
    zone_count: int,
    station_count: int,
    conveyor_count: int,
    edge_count: int,
    svg: str,
    pitch: float | None,
    rows_cap_html: str,
    rows_asm_html: str,
    cad_count: int,
    doc_count: int,
    assumed_count: int,
) -> str:
    """Render the unified light-theme full-page-scroll verification sheet."""
    cap_table = (
        "<div class='table-wrap'><table><thead><tr><th>输送段 ID</th><th>名称</th><th>实测长度</th><th>最大箱容量</th></tr></thead>"
        f"<tbody>{rows_cap_html}</tbody></table></div>"
    )
    asm_table = (
        "<div class='table-wrap'><table><thead><tr><th>参数键</th><th>生效值</th><th>来源</th><th>说明依据</th></tr></thead>"
        f"<tbody>{rows_asm_html}</tbody></table></div>"
    )
    asm_pills = (
        f"<span class='pill warn'>ASSUMED 待确认 {assumed_count} 项</span> "
        f"<span class='pill good'>CAD 图纸 {cad_count} 项</span> "
        f"<span class='pill brand'>文档实测 {doc_count} 项</span>"
    )
    asm_callout = (
        f"<div class='callout warn'>共有 <b>{assumed_count}</b> 项仿真假设参数（已置顶排在表格最上方），请逐条确认是否符合项目口径。</div>"
        if assumed_count > 0
        else "<div class='callout good'>全部参数均已由 CAD 图纸或项目文档确认，无待确认假设项。</div>"
    )

    sections = [
        {
            "id": "sec-topo",
            "title": "布局拓扑核图",
            "hero": {
                "eyebrow": "01 · CAD 空间拓扑核对",
                "title": f"布局与参数核验 · <span class='em-primary'>{html.escape(title)}</span>",
                "subtitle": "核对自动识别的功能区域、工位坐标、输送线与 AGV 路网连通性是否与原图纸一致。",
                "chips": [
                    {"label": "功能区", "value": str(zone_count)},
                    {"label": "工艺工位", "value": str(station_count)},
                    {"label": "输送段", "value": str(conveyor_count)},
                    {"label": "AGV 路网边", "value": str(edge_count)},
                ],
            },
            "body_html": f"<div class='cad-figure' data-cad-visual='true'>{svg}</div>",
        },
        {
            "id": "sec-conv",
            "title": "输送段容量",
            "eyebrow": "02 · 输送线几何换算",
            "heading": f"CAD 输送段实测长度与箱容量（节距 <span class='em-primary'>{format(pitch, 'g') if pitch else '待核'}</span> m）",
            "question": "核对各输送段长度与最大在途箱容量是否与现场图纸一致。",
            "body_html": (
                f"<details class='drawer' open><summary>输送段长度与容量明细（共 {conveyor_count} 段）</summary>"
                f"<div class='drawer-body'>{cap_table}</div></details>"
            ),
        },
        {
            "id": "sec-asm",
            "title": "参数来源与假设",
            "eyebrow": "03 · 异常优先核对",
            "heading": "参数来源台账与待确认假设（ASSUMED 置顶）",
            "question": "优先审阅标红的 ASSUMED 假设参数，再核对已确认的 CAD/文档参数。",
            "header_right_html": f"<div style='display:flex;gap:8px;flex-wrap:wrap'>{asm_pills}</div>",
            "body_html": (
                asm_callout
                + f"<details class='drawer' open><summary>展开查看全部参数来源明细（共 {cad_count + doc_count + assumed_count} 项）</summary>"
                f"<div class='drawer-body'>{asm_table}</div></details>"
            ),
        },
    ]

    return render_light_page(
        title="布局与参数核验",
        subtitle=title,
        sections=sections,
        doc_title="SimBeaver Verification Gate",
    )


class VerificationGatePlugin(MiddlewarePlugin):
    manifest = PluginManifest(
        id="verification-gate",
        name="Pre-Simulation Layout & Parameter Verification Gate",
        kind="middleware",
        version="0.3.0",
        entrypoint="cad2sim.plugins.middleware.verification_gate:VerificationGatePlugin",
        builtin=True,
    )

    def before_simulate(self, bundle: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "issues": [],
            "artifacts": {"assumptions_count": len((bundle.get("params") or {}).get("assumptions", []))},
        }

    @staticmethod
    def render(bundle: dict[str, Any]) -> str:
        layout = bundle.get("layout") or {}
        params = bundle.get("params") or {}
        process = bundle.get("process") or {}
        pitch = params.get("physical", {}).get("item_pitch_m")
        caps = compute_conveyor_capacities(layout, float(pitch)) if layout and pitch else {}
        assumptions = params.get("assumptions", [])
        svg = _render_layout_svg(layout)

        rows_cap = "".join(
            f"<tr><td><code>{html.escape(cid)}</code></td><td>{html.escape(v['name'])}</td>"
            f"<td>{v['length_m']:.2f} m</td><td><b>{v['capacity_items']}</b></td></tr>"
            for cid, v in caps.items()
        )
        pill_cls = {"cad": "good", "measured": "brand", "doc": "brand", "assumed": "warn"}
        ordered_asm = sorted(
            assumptions,
            key=lambda a: (0 if a.get("source", "assumed") == "assumed" else 1),
        )
        rows_asm = "".join(
            f"<tr><td><code>{html.escape(str(a['key']))}</code></td><td><b>{html.escape(str(a['value']))}</b></td>"
            f"<td><span class='pill {pill_cls.get(a.get('source', 'assumed'), 'warn')}'>{html.escape(a.get('source', 'assumed').upper())}</span></td>"
            f"<td>{html.escape(str(a.get('note', '')))}</td></tr>"
            for a in ordered_asm
        )
        cad_cnt = sum(1 for a in assumptions if a.get("source") == "cad")
        doc_cnt = sum(1 for a in assumptions if a.get("source") in ("doc", "measured"))
        asm_cnt = sum(1 for a in assumptions if a.get("source", "assumed") == "assumed")

        return render_verification_deck_html(
            title=str(process.get("name", layout.get("drawing", "Project"))),
            zone_count=len(layout.get("zones", [])),
            station_count=len(layout.get("stations", [])),
            conveyor_count=len(layout.get("conveyors", [])),
            edge_count=len(layout.get("road_network", {}).get("edges", [])),
            svg=svg,
            pitch=pitch,
            rows_cap_html=rows_cap,
            rows_asm_html=rows_asm,
            cad_count=cad_cnt,
            doc_count=doc_cnt,
            assumed_count=asm_cnt,
        )


def _render_layout_svg(layout: dict[str, Any]) -> str:
    b = layout.get("bounds") or {"x_min": 0, "x_max": 100000, "y_min": 0, "y_max": 40000}
    w = max(b["x_max"] - b["x_min"], 1.0)
    h = max(b["y_max"] - b["y_min"], 1.0)
    vw, vh = 960.0, 320.0
    scale = min((vw - 40) / w, (vh - 40) / h)

    def tx(x: float) -> float:
        return 20.0 + (x - b["x_min"]) * scale

    def ty(y: float) -> float:
        return vh - 20.0 - (y - b["y_min"]) * scale

    # CAD/modeling topology drawing: exempt from light UI chrome palette; use high-contrast CAD blueprint styling
    parts = [f'<svg viewBox="0 0 {vw} {vh}" style="width:100%;height:auto;background:#0c1422;border:1px solid #1e293b;border-radius:10px">']
    for z in layout.get("zones", []):
        x1, x2 = tx(z["x_min"]), tx(z["x_max"])
        y1, y2 = ty(z["y_max"]), ty(z["y_min"])
        parts.append(f'<rect x="{x1:.1f}" y="{y1:.1f}" width="{max(x2-x1,2):.1f}" height="{max(y2-y1,2):.1f}" fill="#38bdf8" fill-opacity="0.12" stroke="#38bdf8" stroke-width="1.2" rx="4"/>')
        parts.append(f'<text x="{x1+4:.1f}" y="{y1+12:.1f}" fill="#bae6fd" font-size="10" font-weight="600">{html.escape(z["name"])}</text>')

    nodes_map = {n["id"]: n for n in layout.get("road_network", {}).get("nodes", [])}
    for e in layout.get("road_network", {}).get("edges", []):
        n1, n2 = nodes_map.get(e["from"]), nodes_map.get(e["to"])
        if n1 and n2:
            parts.append(f'<line x1="{tx(n1["x"]):.1f}" y1="{ty(n1["y"]):.1f}" x2="{tx(n2["x"]):.1f}" y2="{ty(n2["y"]):.1f}" stroke="#fbbf24" stroke-opacity="0.65" stroke-width="1.4" stroke-dasharray="4 3"/>')

    for cv in layout.get("conveyors", []):
        parts.append(f'<line x1="{tx(cv["start"][0]):.1f}" y1="{ty(cv["start"][1]):.1f}" x2="{tx(cv["end"][0]):.1f}" y2="{ty(cv["end"][1]):.1f}" stroke="#34d399" stroke-width="3.0" stroke-linecap="round"/>')

    for st in layout.get("stations", []):
        sw = max(st.get("width", 1600) * scale, 10)
        sh = max(st.get("height", 1600) * scale, 10)
        sx, sy = tx(st["x"]) - sw / 2, ty(st["y"]) - sh / 2
        parts.append(f'<rect x="{sx:.1f}" y="{sy:.1f}" width="{sw:.1f}" height="{sh:.1f}" fill="#1e293b" stroke="#38bdf8" stroke-width="1.2" rx="3"/>')
        parts.append(f'<text x="{tx(st["x"]):.1f}" y="{ty(st["y"])+3:.1f}" fill="#f8fafc" font-size="9" text-anchor="middle">{html.escape(st["id"])}</text>')

    parts.append("</svg>")
    return "".join(parts)
