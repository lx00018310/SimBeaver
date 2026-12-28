"""Built-in Verification Gate Middleware — emits a visual-first Verification Sheet HTML."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from cad2sim.core.ir import compute_conveyor_capacities
from cad2sim.runtime.contracts import MiddlewarePlugin, PluginManifest


class VerificationGatePlugin(MiddlewarePlugin):
    manifest = PluginManifest(
        id="verification-gate",
        name="Visual Verification Gate",
        kind="middleware",
        version="0.1.0",
        entrypoint="cad2sim.plugins.middleware.verification_gate:VerificationGatePlugin",
        builtin=True,
    )

    def before_simulate(self, bundle: dict[str, Any]) -> dict[str, Any]:
        layout = bundle.get("layout") or {}
        params = bundle.get("params") or {}
        process = bundle.get("process") or {}
        pitch = float(params.get("physical", {}).get("item_pitch_m", 0.4))
        caps = compute_conveyor_capacities(layout, pitch) if layout else {}
        assumptions = params.get("assumptions", [])
        svg = _render_layout_svg(layout)

        rows_cap = "".join(
            f"<tr><td><code>{html.escape(cid)}</code></td><td>{html.escape(v['name'])}</td>"
            f"<td>{v['length_m']:.2f} m</td><td><b>{v['capacity_items']}</b></td></tr>"
            for cid, v in caps.items()
        )
        badge_cls = {"cad": "b-cad", "measured": "b-mea", "doc": "b-doc", "assumed": "b-asm"}
        rows_asm = "".join(
            f"<tr><td><code>{html.escape(str(a['key']))}</code></td><td><b>{html.escape(str(a['value']))}</b></td>"
            f"<td><span class='badge {badge_cls.get(a.get('source', 'assumed'), 'b-asm')}'>{html.escape(a.get('source', 'assumed').upper())}</span></td>"
            f"<td>{html.escape(str(a.get('note', '')))}</td></tr>"
            for a in assumptions
        )

        page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>CAD2Sim Verification Gate</title>
<style>
body{{margin:0;font-family:Inter,system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px}}
.grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:14px}}
.val{{font-size:24px;font-weight:700;color:#38bdf8}}.lbl{{font-size:12px;color:#94a3b8;text-transform:uppercase}}
.two{{display:grid;grid-template-columns:1.2fr 1fr;gap:16px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:8px 10px;border-bottom:1px solid #334155;text-align:left}}
th{{color:#94a3b8;font-size:11px;text-transform:uppercase}}
.badge{{padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.b-cad{{background:#064e3b;color:#34d399}}.b-mea{{background:#1e3a8a;color:#60a5fa}}
.b-doc{{background:#164e63;color:#22d3ee}}.b-asm{{background:#78350f;color:#fbbf24}}
</style></head><body>
<h2 style="margin:0 0 14px">CAD2Sim Verification · {html.escape(process.get('name', layout.get('drawing', 'Project')))}</h2>
<div class="grid">
  <div class="card"><div class="lbl">Zones</div><div class="val">{len(layout.get('zones', []))}</div></div>
  <div class="card"><div class="lbl">Stations</div><div class="val">{len(layout.get('stations', []))}</div></div>
  <div class="card"><div class="lbl">Conveyors</div><div class="val">{len(layout.get('conveyors', []))}</div></div>
  <div class="card"><div class="lbl">AGV Edges</div><div class="val">{len(layout.get('road_network', {}).get('edges', []))}</div></div>
</div>
<div class="card" style="margin-bottom:16px">{svg}</div>
<div class="two">
  <div class="card"><div class="lbl" style="margin-bottom:8px">CAD Conveyor Capacities (pitch {pitch}m)</div>
    <table><thead><tr><th>ID</th><th>Name</th><th>Length</th><th>Cap</th></tr></thead><tbody>{rows_cap}</tbody></table>
  </div>
  <div class="card"><div class="lbl" style="margin-bottom:8px">Parameter Provenance</div>
    <table><thead><tr><th>Key</th><th>Value</th><th>Source</th><th>Note</th></tr></thead><tbody>{rows_asm}</tbody></table>
  </div>
</div></body></html>"""

        cache_dir = bundle.get("cache_dir")
        out_dir = bundle.get("out_dir")
        artifact_path = None
        if cache_dir:
            p = Path(cache_dir) / "verification.html"
        elif out_dir:
            out_path = Path(out_dir)
            p = (out_path.parent / "cache" / "verification.html") if out_path.name == "out" else (out_path / "cache" / "verification.html")
        else:
            p = None
        if p is not None:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(page, encoding="utf-8")
            artifact_path = str(p)

        return {
            "ok": True,
            "issues": [],
            "artifacts": {"verification_html": artifact_path, "assumptions_count": len(assumptions)},
        }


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

    parts = [f'<svg viewBox="0 0 {vw} {vh}" style="width:100%;height:auto;background:#0b1220;border-radius:8px">']
    for z in layout.get("zones", []):
        x1, x2 = tx(z["x_min"]), tx(z["x_max"])
        y1, y2 = ty(z["y_max"]), ty(z["y_min"])
        c = html.escape(z.get("color", "#64748b"),quote=True)
        parts.append(f'<rect x="{x1:.1f}" y="{y1:.1f}" width="{max(x2-x1,2):.1f}" height="{max(y2-y1,2):.1f}" fill="{c}" fill-opacity="0.16" stroke="{c}" stroke-width="1.2" rx="4"/>')
        parts.append(f'<text x="{x1+4:.1f}" y="{y1+12:.1f}" fill="#cbd5e1" font-size="10">{html.escape(z["name"])}</text>')

    nodes_map = {n["id"]: n for n in layout.get("road_network", {}).get("nodes", [])}
    for e in layout.get("road_network", {}).get("edges", []):
        n1, n2 = nodes_map.get(e["from"]), nodes_map.get(e["to"])
        if n1 and n2:
            parts.append(f'<line x1="{tx(n1["x"]):.1f}" y1="{ty(n1["y"]):.1f}" x2="{tx(n2["x"]):.1f}" y2="{ty(n2["y"]):.1f}" stroke="#22c55e" stroke-opacity="0.45" stroke-width="1.4" stroke-dasharray="4 3"/>')

    for cv in layout.get("conveyors", []):
        parts.append(f'<line x1="{tx(cv["start"][0]):.1f}" y1="{ty(cv["start"][1]):.1f}" x2="{tx(cv["end"][0]):.1f}" y2="{ty(cv["end"][1]):.1f}" stroke="#38bdf8" stroke-width="3.2" stroke-linecap="round"/>')

    for st in layout.get("stations", []):
        sw = max(st.get("width", 1600) * scale, 10)
        sh = max(st.get("height", 1600) * scale, 10)
        sx, sy = tx(st["x"]) - sw / 2, ty(st["y"]) - sh / 2
        parts.append(f'<rect x="{sx:.1f}" y="{sy:.1f}" width="{sw:.1f}" height="{sh:.1f}" fill="#1d4ed8" stroke="#93c5fd" stroke-width="1.2" rx="3"/>')
        parts.append(f'<text x="{tx(st["x"]):.1f}" y="{ty(st["y"])+3:.1f}" fill="#f8fafc" font-size="9" text-anchor="middle">{html.escape(st["id"])}</text>')

    parts.append("</svg>")
    return "".join(parts)
