"""Built-in Verification Gate Middleware — emits a PPT story-flow Verification Sheet HTML."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from cad2sim.core.ir import compute_conveyor_capacities
from cad2sim.runtime.contracts import MiddlewarePlugin, PluginManifest


def render_verification_deck_html(
    *,
    title: str,
    zone_count: int,
    station_count: int,
    conveyor_count: int,
    edge_count: int,
    svg: str,
    pitch: float,
    rows_cap_html: str,
    rows_asm_html: str,
    cad_count: int,
    doc_count: int,
    assumed_count: int,
) -> str:
    """Render the unified light-theme 3-slide PPT story-flow verification sheet."""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CAD2Sim 布局与参数核验</title>
<style>
:root{{--bg:#f5f7fa;--card:#ffffff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--accent:#2563eb;--radius:14px;--shadow:0 1px 3px rgba(15,23,42,.05)}}
*{{box-sizing:border-box}}
body{{margin:0;font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink);min-height:100vh;display:flex;flex-direction:column}}
.topbar{{position:sticky;top:0;z-index:20;background:rgba(255,255,255,.94);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);padding:10px 20px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}}
.brand h1{{margin:0;font-size:15px;font-weight:700}}
.brand .sub{{font-size:11.5px;color:var(--muted)}}
.deck-tabs{{display:flex;flex-wrap:wrap;gap:6px}}
.deck-tab{{border:1px solid var(--line);background:#fff;color:#475569;border-radius:999px;padding:5px 12px;font-size:12.5px;font-weight:500;cursor:pointer;display:inline-flex;align-items:center;gap:6px}}
.deck-tab.active{{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}}
.mode-btn{{border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:8px;padding:5px 10px;font-size:12px;cursor:pointer}}
main.deck{{flex:1;width:100%;max-width:1360px;margin:0 auto;padding:18px 20px 84px;display:flex;flex-direction:column;gap:18px}}
body.deck-mode section.slide{{display:none}}
body.deck-mode section.slide.active{{display:flex;flex-direction:column;gap:14px}}
body.scroll-mode section.slide{{display:flex;flex-direction:column;gap:14px}}
.slide-head{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:10px;padding-bottom:6px;border-bottom:1px solid var(--line)}}
.eyebrow{{font-size:11.5px;font-weight:700;color:var(--accent);letter-spacing:.04em}}
.slide-head h2{{margin:2px 0 0;font-size:20px}}
.slide-q{{margin:3px 0 0;font-size:13px;color:var(--muted)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px 18px;box-shadow:var(--shadow)}}
.val{{font-size:24px;font-weight:700;color:var(--ink);margin-top:4px}}.lbl{{font-size:12px;color:var(--muted)}}
.table-wrap{{overflow:auto;max-height:62vh;border:1px solid var(--line);border-radius:10px;background:#fff}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:9px 11px;border-bottom:1px solid #edf2f7;text-align:left;vertical-align:top}}
th{{background:#f8fafc;color:#334155;font-size:12px;position:sticky;top:0}}
code{{background:#f1f5f9;padding:2px 6px;border-radius:5px;font-size:12px}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.b-cad{{background:#ecfdf5;color:#0f766e;border:1px solid #a7f3d0}}
.b-mea{{background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe}}
.b-doc{{background:#ecfeff;color:#0e7490;border:1px solid #a5f3fc}}
.b-asm{{background:#fffbeb;color:#b45309;border:1px solid #fde68a}}
.pill-row{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.deck-footer{{position:fixed;bottom:0;left:0;right:0;z-index:20;background:rgba(255,255,255,.95);backdrop-filter:blur(10px);border-top:1px solid var(--line);padding:10px 20px;display:flex;align-items:center;justify-content:space-between}}
body.scroll-mode .deck-footer{{display:none}}
.nav-btn{{border:1px solid #cbd5e1;background:#fff;color:var(--ink);border-radius:10px;padding:7px 14px;font-size:13px;cursor:pointer}}
.nav-btn.next{{background:var(--accent);border-color:var(--accent);color:#fff}}
.nav-btn:disabled{{opacity:.45;cursor:not-allowed}}
@media print{{body.deck-mode section.slide{{display:flex !important;page-break-after:always}}.topbar,.deck-footer{{display:none !important}}}}
</style></head>
<body class="deck-mode">
<header class="topbar">
  <div class="brand">
    <h1>布局与参数核验 · {html.escape(title)}</h1>
    <div class="sub">仿真前几何与口径核对（按一页一重点拆分）</div>
  </div>
  <nav class="deck-tabs" id="deckTabs"></nav>
  <button class="mode-btn" id="toggleMode">全页滚动</button>
</header>
<main class="deck">
  <section class="slide active" data-title="布局拓扑核图">
    <div class="slide-head">
      <div>
        <div class="eyebrow">SLIDE 01 · CAD 空间核对</div>
        <h2>厂房分区、工位与 AGV 路网拓扑</h2>
        <div class="slide-q">核对 CAD 识别出的区域边界、工位位置与路网连通性是否与现场图纸一致。</div>
      </div>
    </div>
    <div class="grid">
      <div class="card"><div class="lbl">功能区域（Zones）</div><div class="val">{zone_count}</div></div>
      <div class="card"><div class="lbl">工艺工位（Stations）</div><div class="val">{station_count}</div></div>
      <div class="card"><div class="lbl">输送线段（Conveyors）</div><div class="val">{conveyor_count}</div></div>
      <div class="card"><div class="lbl">AGV 路网边（Edges）</div><div class="val">{edge_count}</div></div>
    </div>
    <div class="card">{svg}</div>
  </section>

  <section class="slide" data-title="输送段容量">
    <div class="slide-head">
      <div>
        <div class="eyebrow">SLIDE 02 · 输送线几何换算</div>
        <h2>CAD 输送段实测长度与箱容量（节距 {pitch} m）</h2>
        <div class="slide-q">逐段核对主线与分支线的图面实测长度及最大在途箱容量。</div>
      </div>
    </div>
    <div class="table-wrap">
      <table><thead><tr><th>输送段 ID</th><th>名称</th><th>实测长度</th><th>最大容量（箱）</th></tr></thead><tbody>{rows_cap_html}</tbody></table>
    </div>
  </section>

  <section class="slide" data-title="参数来源台账">
    <div class="slide-head">
      <div>
        <div class="eyebrow">SLIDE 03 · 证据与假设核对</div>
        <h2>参数来源与仿真假设台账</h2>
        <div class="slide-q">优先审阅标黄的「ASSUMED 假设项」，确认这些口径是否与项目方约定一致。</div>
      </div>
      <div class="pill-row">
        <span class="badge b-asm">ASSUMED 假设 {assumed_count} 项</span>
        <span class="badge b-cad">CAD 图纸 {cad_count} 项</span>
        <span class="badge b-doc">DOC 文档 {doc_count} 项</span>
      </div>
    </div>
    <div class="table-wrap">
      <table><thead><tr><th>参数键</th><th>生效值</th><th>来源类型</th><th>说明与依据</th></tr></thead><tbody>{rows_asm_html}</tbody></table>
    </div>
  </section>
</main>
<footer class="deck-footer">
  <button class="nav-btn" id="prevBtn">← 上一页</button>
  <span id="prog" style="font-size:12.5px;color:#64748b">1 / 3</span>
  <button class="nav-btn next" id="nextBtn">下一页 →</button>
</footer>
<script>
const slides=[...document.querySelectorAll('section.slide')];
let cur=0, scrollMode=false;
function renderNav(){{
  document.getElementById('deckTabs').innerHTML=slides.map((s,i)=>`<button class="deck-tab ${{i===cur?'active':''}}" data-i="${{i}}">0${{i+1}} ${{s.dataset.title}}</button>`).join('');
  document.querySelectorAll('.deck-tab').forEach(b=>b.onclick=()=>go(+b.dataset.i));
  document.getElementById('prevBtn').disabled=cur<=0;
  document.getElementById('nextBtn').disabled=cur>=slides.length-1;
  document.getElementById('prevBtn').textContent=cur>0?'← '+slides[cur-1].dataset.title:'← 已是首页';
  document.getElementById('nextBtn').textContent=cur<slides.length-1?slides[cur+1].dataset.title+' →':'已是末页 →';
  document.getElementById('prog').textContent=`${{cur+1}} / ${{slides.length}} · ${{slides[cur].dataset.title}}`;
}}
function go(i){{if(i<0||i>=slides.length)return;cur=i;slides.forEach((s,k)=>s.classList.toggle('active',k===i));renderNav();window.scrollTo(0,0);}}
document.getElementById('prevBtn').onclick=()=>go(cur-1);
document.getElementById('nextBtn').onclick=()=>go(cur+1);
document.getElementById('toggleMode').onclick=()=>{{
  scrollMode=!scrollMode;
  document.body.classList.toggle('scroll-mode',scrollMode);
  document.body.classList.toggle('deck-mode',!scrollMode);
  document.getElementById('toggleMode').textContent=scrollMode?'PPT 翻页':'全页滚动';
}};
document.addEventListener('keydown',e=>{{
  if(scrollMode)return;
  if(e.key==='ArrowRight'||e.key==='PageDown'){{e.preventDefault();go(cur+1);}}
  else if(e.key==='ArrowLeft'||e.key==='PageUp'){{e.preventDefault();go(cur-1);}}
}});
renderNav();
</script>
</body></html>"""


class VerificationGatePlugin(MiddlewarePlugin):
    manifest = PluginManifest(
        id="verification-gate",
        name="Visual Verification Gate",
        kind="middleware",
        version="0.2.0",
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
        # Exception-first: show ASSUMED rows first so humans immediately spot unconfirmed assumptions
        ordered_asm = sorted(
            assumptions,
            key=lambda a: (0 if a.get("source", "assumed") == "assumed" else 1),
        )
        rows_asm = "".join(
            f"<tr><td><code>{html.escape(str(a['key']))}</code></td><td><b>{html.escape(str(a['value']))}</b></td>"
            f"<td><span class='badge {badge_cls.get(a.get('source', 'assumed'), 'b-asm')}'>{html.escape(a.get('source', 'assumed').upper())}</span></td>"
            f"<td>{html.escape(str(a.get('note', '')))}</td></tr>"
            for a in ordered_asm
        )
        cad_cnt = sum(1 for a in assumptions if a.get("source") == "cad")
        doc_cnt = sum(1 for a in assumptions if a.get("source") in ("doc", "measured"))
        asm_cnt = sum(1 for a in assumptions if a.get("source", "assumed") == "assumed")

        page = render_verification_deck_html(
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

    parts = [f'<svg viewBox="0 0 {vw} {vh}" style="width:100%;height:auto;background:#0b1220;border-radius:10px">']
    for z in layout.get("zones", []):
        x1, x2 = tx(z["x_min"]), tx(z["x_max"])
        y1, y2 = ty(z["y_max"]), ty(z["y_min"])
        c = html.escape(z.get("color", "#64748b"), quote=True)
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
