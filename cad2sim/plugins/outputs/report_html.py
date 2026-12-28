"""Built-in Visual KPI & Bottleneck HTML Report Output Plugin."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


class ReportHtmlPlugin(OutputPlugin):
    manifest = PluginManifest(
        id="report-html",
        name="Visual KPI & Bottleneck Report",
        kind="output",
        version="0.1.0",
        entrypoint="cad2sim.plugins.outputs.report_html:ReportHtmlPlugin",
        builtin=True,
    )

    def deliver(self, bundle: dict[str, Any], trace: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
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
        target = out_dir / "kpi_report.html"
        target.write_text(page, encoding="utf-8")
        return {"ok": True, "report_path": str(target)}
