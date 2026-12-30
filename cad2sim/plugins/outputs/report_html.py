"""Built-in Visual KPI & Bottleneck HTML Report Output Plugin (Light UI Contract)."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from cad2sim.gui.light_ui import render_light_page
from cad2sim.runtime.contracts import OutputPlugin, PluginManifest


class ReportHtmlPlugin(OutputPlugin):
    manifest = PluginManifest(
        id="report-html",
        name="Visual KPI & Bottleneck Report",
        kind="output",
        version="0.2.1",
        entrypoint="cad2sim.plugins.outputs.report_html:ReportHtmlPlugin",
        builtin=True,
    )

    @staticmethod
    def _bars(k, *, legacy=False):
        bars = [
            ("码垛机利用率", k["palletizer_utilization"], "#059669"),
            ("拆垛机利用率", k["depalletizer_utilization"], "#374151" if legacy else "#059669"),
            ("AGV 车队利用率", k["agv_utilization"], "#10b981"),
        ]
        return "".join(
            f'<div class="bar-item"><div class="bar-top"><span><b>{lbl}</b></span><b>{val * 100:.1f}%</b></div>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{(max(6.0, val * 100) if legacy else min(100.0, max(0.0, val * 100))):.1f}%;background:{col}"></div></div></div>'
            for lbl, val, col in bars
        )

    def deliver(self, bundle: dict[str, Any], trace: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        k = trace["kpis"]
        bar_html = self._bars(k)

        kpi_html = f"""<div class="kpi-grid">
          <div class="kpi-card is-primary"><div class="lbl">班内交接</div><div class="val">{k['delivered_boxes']:,} 箱</div><div class="sub">班内完成率 {k['completion_pct']}%</div></div>
          <div class="kpi-card"><div class="lbl">平均产能</div><div class="val">{k['throughput_bph']:,.0f} 箱/h</div></div>
          <div class="kpi-card"><div class="lbl">班内完成率</div><div class="val">{k['completion_pct']}%</div></div>
          <div class="kpi-card"><div class="lbl">最高负荷环节</div><div class="val">{html.escape(str(k['bottleneck']).upper())}</div></div>
        </div>"""

        sections: list[dict[str, Any]] = [
            {
                "id": "sec-kpi",
                "title": "核心结论",
                "hero": {
                    "eyebrow": "01 · 仿真核心结论",
                    "title": f"班内完成率 <span class='em-primary'>{k['completion_pct']}%</span>（交接 {k['delivered_boxes']:,} 箱），瓶颈环节 {html.escape(str(k['bottleneck']).upper())}",
                    "subtitle": f"工况：{html.escape(str(trace.get('profile', 'baseline')))} · 策略：{html.escape(str(trace.get('strategy', '')))}",
                },
                "body_html": kpi_html + f'<div class="sub-card"><h3 class="card-title">关键设备利用率</h3><div class="bar-group">{bar_html}</div></div>',
            }
        ]

        dispatch = trace.get("dispatch", {})
        if dispatch and dispatch.get("batches"):
            batches_rows = "".join(
                f"<tr><td>{b['batch']}</td><td>{b['vehicles']}</td><td>{b['orders']}</td><td>{b['pick_boxes']:,}</td>"
                f"<td>{b['elapsed_seconds'] / 3600:.2f} h</td><td>{b['finish_seconds']:.1f} s</td>"
                f"<td><span class='pill {'good' if b['within_window'] else 'bad'}'>{b['window_hours']:g} h · {'达标' if b['within_window'] else '超时'}</span></td></tr>"
                for b in dispatch["batches"]
            )
            batch_table = (
                "<div class='table-wrap'><table><thead><tr><th>批次</th><th>车次</th><th>订单</th><th>配零箱数</th>"
                "<th>用时</th><th>完成时刻</th><th>备货窗口</th></tr></thead><tbody>"
                + batches_rows
                + "</tbody></table></div>"
            )
            summary_note = (
                f"<div class='callout'>全部清尾 <b>{dispatch['all_orders_finish_hours']:.2f} h</b> · 成品 <b>{dispatch['finished_pallets_total']:,} 托</b> · "
                f"班内已码 {k['packed_boxes']:,} 箱 · 在途 {k['in_transit_boxes']:,} 箱 · 待放行 {k['remaining_boxes']:,} 箱 · "
                f"预拉命中 {dispatch['dispatch_buffer_hits']} 托 · 半托中转 {dispatch['wip_buffer_moves']} 次 · AGV 任务 {sum(dispatch['agv_trips'].values()):,} 次。</div>"
            )
            sections.append(
                {
                    "id": "sec-dispatch",
                    "title": "批次与调度",
                    "eyebrow": "02 · 批次执行与调度统计",
                    "heading": "各批次备货窗口达成情况",
                    "body_html": summary_note + batch_table,
                }
            )

        g = trace["geometry_check"]
        warn_html = "".join(f"<div class='callout warn'>{html.escape(str(w))}</div>" for w in bundle.get("warnings", []))
        sections.append(
            {
                "id": "sec-geo",
                "title": "几何与提示",
                "eyebrow": "03 · 几何核验与提示",
                "heading": f"几何核验（{html.escape(str(g['basis']))}）",
                "body_html": (
                    f"<div class='callout good'>绑定工位 {g['bound_stations']}/{g['stations']} · 原图覆盖 {g['verified_segments']} 段 · "
                    f"待核 {g['estimated_segments']} 段 · 核对行程 {g['checked_trips']} 次</div>" + warn_html
                ),
            }
        )

        page = render_light_page(
            title=f"SimBeaver KPI 报告 · {trace.get('profile', 'baseline')}",
            subtitle=str(trace.get("strategy", "")),
            sections=sections,
        )
        target = out_dir / "kpi_report.html"
        target.write_text(page, encoding="utf-8")
        return {"ok": True, "report_path": str(target)}
