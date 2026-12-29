"""Verify historical delivery bytes against audited, project-local records."""

import html
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import model
from cad2sim.gui.exchange import geometry, render, replay
from cad2sim.quality.geometry import check_run


def verify_delivery(ws, kind, rid, layout_digest, text):
    from cad2sim.pipeline import Cad2SimHub

    hub = Cad2SimHub(ws.root)
    if kind == "exchange":
        marker = '<script type="application/json" id="payload">'
        payload, _ = json.JSONDecoder().raw_decode(text, text.index(marker) + len(marker))
        layout = payload["geo"]["layout"]
        record = hub.review_exchange(rid, details=True)
        if (model.digest(layout)[:12] != layout_digest or not record["source_current"]
                or record["audit"]["status"] != "pass"):
            raise ValueError("换盘运行、资料或布局摘要不符")
        geo = geometry(hub, layout, record["scenario"])
        if text != render(geo, {"baseline": replay(record, "原始工况")}, "baseline"):
            raise ValueError("换盘内容不符")
        return rid, None, "pass"

    with TemporaryDirectory(dir=ws.out_dir) as stage:
        folder = Path(stage)
        if kind == "openflow3d-html":
            trace = ws.load_run_trace(rid)
            if not trace or trace.get("engine") != "engine-openflow3d" or not trace.get("events"):
                raise ValueError("缺少有效 3D 运行")
            check_run(trace)
            result = trace["openflow3d_result"]
            status = result["openflow_check"]["status"]
            if result["status"] != "ok" or result.get("seed") != 1 or status not in ("pass", "warn"):
                raise ValueError("3D 运行未通过审查或种子无法复现")
            path = folder / f"{rid}_openflow3d.html"
            scenario = trace["scenario"]
            built = hub.registry.get("engine-openflow3d").build_offline_html(
                scenario, path, title=scenario.get("name", "CAD2Sim 3D")
            )
            if built.get("status") != "ok" or path.read_text(encoding="utf8") != text:
                raise ValueError("3D 页面无法复现")
            return rid, trace.get("model_revision"), status

        if kind == "html-bundle":
            embedded = ws._extract_embedded_html_bundle_meta(text) or {}
            rid = embedded["trace"]["run_id"]
            if embedded["project"]["id"] != ws.root.name or not isinstance(rid, str):
                raise ValueError("工程或运行编号不符")
            runs = [rid]
        else:
            runs = {r["run_id"] for r in ws.list_runs() if r.get("status") == "ok"}
        matches = []
        for run_id in runs:
            try:
                saved = ws.load_run_trace(run_id)
                if not saved or not saved.get("snapshot") or saved.get("engine") == "engine-openflow3d":
                    continue
                bundle, trace = hub._delivery_inputs(kind, saved)
                if kind == "report-html" and "<title>CAD2Sim KPI Report</title>" in text:
                    expected = _original_kpi_page(bundle, trace)
                else:
                    output = hub.registry.get(kind).deliver(bundle, trace, folder)
                    key = "html_path" if kind == "html-bundle" else "report_path"
                    expected = Path(output[key]).read_text(encoding="utf8")
                    if kind == "report-html" and text != expected:
                        from cad2sim.plugins.outputs.report_html import ReportHtmlPlugin
                        bars = ReportHtmlPlugin._bars
                        expected = expected.replace(bars(trace["kpis"]), bars(trace["kpis"], legacy=True), 1)
                if text == expected:
                    matches.append((run_id, trace.get("model_revision"), "pass"))
            except (ValueError, KeyError, TypeError):
                if kind == "html-bundle":
                    raise
            if len(matches) > 1:
                break
        if len(matches) != 1:
            raise ValueError("无法唯一匹配通过审查的历史运行，请重新导出")
        return matches[0]


def _original_kpi_page(bundle, trace):
    """Version 0.1 renderer retained solely for exact comparisons."""
    k = trace["kpis"]
    bars = [
        ("Palletizers", k["palletizer_utilization"], "#3b82f6"),
        ("Depalletizers", k["depalletizer_utilization"], "#0ea5e9"),
        ("AGV Fleet", k["agv_utilization"], "#10b981"),
    ]
    bar_html = "".join(
        f"<div class='bar-row'><span>{lbl}</span><div class='track'><div class='fill' style='width:{val*100:.1f}%;background:{col}'></div></div><b>{val*100:.1f}%</b></div>"
        for lbl, val, col in bars
    )
    dispatch=trace.get("dispatch",{})
    detail=""
    if dispatch:
        batches="".join(
            f"<tr><td>{b['batch']}</td><td>{b['vehicles']}</td><td>{b['orders']}</td><td>{b['pick_boxes']:,}</td>"
            f"<td>{b['elapsed_seconds']/3600:.4f}</td><td>{b['finish_seconds']:.6f}</td>"
            f"<td>{b['window_hours']:g} h · {'达标' if b['within_window'] else '超时'}</td></tr>"
            for b in dispatch["batches"]
        )
        detail=f"""<h3>全部清尾 {dispatch['all_orders_finish_hours']:.4f} 小时 · 成品 {dispatch['finished_pallets_total']:,} 托</h3>
            <table class="card" width="100%" style="text-align:center;line-height:2"><tr><th>批次</th><th>车次</th><th>订单</th>
            <th>配零箱数</th><th>用时 / 小时</th><th>完成时刻 / 秒</th><th>备货窗口</th></tr>{batches}</table>
            <p>班内已码 {k['packed_boxes']:,} 箱，未交接在途 {k['in_transit_boxes']:,} 箱，待放行 {k['remaining_boxes']:,} 箱。</p>
            <p>全程预拉命中 {dispatch['dispatch_buffer_hits']} 托，半托中转 {dispatch['wip_buffer_moves']} 次，AGV 任务 {sum(dispatch['agv_trips'].values()):,} 次。</p>"""
    g = trace["geometry_check"]
    detail += (f"<h3>几何核验 · {g['basis']}</h3><p>绑定工位 {g['bound_stations']}/{g['stations']} · "
               f"原图覆盖 {g['verified_segments']} 段 · 待核 {g['estimated_segments']} 段 · "
               f"核对行程 {g['checked_trips']} 次</p>")
    detail += "".join(f"<p>{html.escape(str(w))}</p>" for w in bundle.get("warnings",[]))
    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>CAD2Sim KPI Report</title>
<style>
body{{margin:0;background:#0f172a;color:#e2e8f0;font-family:Inter,system-ui,sans-serif;padding:24px}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:16px}}
.v{{font-size:26px;font-weight:700;color:#38bdf8}}.l{{font-size:12px;color:#94a3b8;text-transform:uppercase}}
.bar-row{{display:grid;grid-template-columns:130px 1fr 64px;align-items:center;gap:12px;margin:10px 0}}
.track{{height:12px;background:#0f172a;border-radius:999px;overflow:hidden}}.fill{{height:100%;border-radius:999px}}
</style></head><body>
<h2 style="margin:0 0 14px">CAD2Sim KPI · {html.escape(trace.get('profile', 'baseline'))} ({html.escape(trace.get('strategy', ''))})</h2>
<div class="kpis">
  <div class="card"><div class="l">班内交接 / 箱</div><div class="v">{k['delivered_boxes']:,}</div></div>
  <div class="card"><div class="l">平均产能</div><div class="v">{k['throughput_bph']:,.0f}/h</div></div>
  <div class="card"><div class="l">班内完成率</div><div class="v">{k['completion_pct']}%</div></div>
  <div class="card"><div class="l">最高利用率</div><div class="v" style="color:#fbbf24">{html.escape(k['bottleneck'].upper())}</div></div>
</div>
<div class="card"><div class="l" style="margin-bottom:10px">设备利用率</div>{bar_html}</div>
{detail}</body></html>"""
    return page
