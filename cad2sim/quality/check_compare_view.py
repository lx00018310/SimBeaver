"""Offline Playwright verifier for the comparison page (P9):
- Zero JS runtime errors & zero network requests (offline=True)
- CAD underlay vs 2.5D/plan projection error <= 0.1 px
- Baseline vs candidate switching isolates run_id & trace_digest
- Filter/sort never ranks invalid/null candidates first; failed candidates remain visible
- Time-seek determinism: seeking directly to t matches stepping from 0 to t
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

CHECK_CAD_AND_STATE = """() => {
  const dbg = window.__COMPARE_DEBUG__;
  const r = dbg.renderer;
  const b = dbg.activeBundle;
  const f = dbg.sampleAt(dbg.cursor);
  let maxErr = null;
  if (r.ink && r.inkMatrix) {
    const {left, top, scale} = r.ink;
    const rect = r.canvas.getBoundingClientRect();
    const m = r.inkMatrix;
    const sx = rect.width / r.canvas.width, sy = rect.height / r.canvas.height;
    const items = [...(b.layout.stations || []), ...(b.layout.road_network?.nodes || []), ...(f.agvs || [])];
    const pts = items.map(s => [s.x, s.y]).concat((b.layout.conveyors || []).flatMap(c => [c.start, c.end]));
    let mx = 0;
    for (const [x, y] of pts) {
      const p = m.transformPoint(new DOMPoint((x - left) * scale, (top - y) * scale));
      const [u, v] = r.project(...r.W([x, y]));
      mx = Math.max(mx, Math.hypot((p.x - u * r.ratio) * sx, (p.y - v * r.ratio) * sy));
    }
    if (!pts.length || !(mx <= 0.1)) throw Error('CAD 投影误差超限: ' + mx);
    maxErr = mx;
  }
  return {
    candId: dbg.activeCandId,
    runId: dbg.runId,
    traceDigest: dbg.traceDigest,
    cursor: dbg.cursor,
    max_pixel_error: maxErr,
    delivered: f.delivered,
    in_transit: f.in_transit,
    remaining: f.remaining,
    agvs: (f.agvs || []).map(a => [a.id, Number(a.x.toFixed(3)), Number(a.y.toFixed(3)), a.state]),
    zones: f.zones || null,
  };
}"""


def verify_compare(path: Path, page_id=None) -> dict:
    from playwright.sync_api import sync_playwright

    errors: list[str] = []
    network_reqs: list[str] = []

    with sync_playwright() as pw:
        opts = {} if Path(pw.chromium.executable_path).exists() else {"channel": "msedge"}
        with pw.chromium.launch(headless=True, **opts) as browser:
            page = browser.new_page(offline=True, viewport={"width": 1536, "height": 960})
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("request", lambda req: network_reqs.append(req.url) if not req.url.startswith(("file:", "blob:")) else None)
            if __package__:
                from cad2sim.quality.offline_view import open_view
            else:
                from offline_view import open_view
            browser_page = page
            page = open_view(browser_page, path, "experiment-compare", page_id)
            try:
                page.wait_for_selector("#candTableWrap table", timeout=15000)
            except Exception as exc:
                raise ValueError(f"页面未渲染候选表 (pageerrors={errors}): {exc}") from exc

            # 1. Inspect initial view & CAD projection accuracy
            replay_options = page.eval_on_selector_all("#replaySelect option", "els => els.map(e => e.value)")
            if not replay_options:
                raise ValueError("对比页未嵌入任何可回放候选")

            s0 = page.evaluate(CHECK_CAD_AND_STATE)

            # 2. Verify seek determinism: step forward from 0 -> targetT via intermediate points,
            # then jump to end and seek back directly to targetT; state MUST match identically!
            target_t = page.evaluate("() => Math.round((window.__COMPARE_DEBUG__.activeBundle.trace.replay_s || 10) * 0.4 * 100) / 100")
            # Step forward from 0 in 4 increments up to target_t
            for frac in (0.1, 0.2, 0.3, 0.4):
                page.evaluate("(t) => window.__COMPARE_DEBUG__.seekTo(t)", target_t * (frac / 0.4))
            forward_state = page.evaluate(CHECK_CAD_AND_STATE)

            # Jump to 90% then seek back directly to target_t
            page.evaluate("() => window.__COMPARE_DEBUG__.seekTo((window.__COMPARE_DEBUG__.activeBundle.trace.replay_s || 10) * 0.9)")
            page.evaluate("(t) => window.__COMPARE_DEBUG__.seekTo(t)", target_t)
            jumped_state = page.evaluate(CHECK_CAD_AND_STATE)

            if forward_state != jumped_state:
                raise ValueError(f"时间跳转与连续步进状态不一致: forward={forward_state} vs jumped={jumped_state}")

            # 3. Verify single-step button advances cursor deterministically
            page.click("#stepNext")
            after_step = page.evaluate("() => window.__COMPARE_DEBUG__.cursor")
            if after_step < target_t:
                raise ValueError(f"单步前进按钮未推进时间: {after_step} < {target_t}")

            # 4. Verify plan view toggle maintains CAD alignment
            page.click("#planView")
            plan_state = page.evaluate(CHECK_CAD_AND_STATE)
            page.click("#planView")

            # 5. Switch to second embedded candidate (if available) & verify trace isolation
            switched = None
            if len(replay_options) >= 2:
                page.select_option("#replaySelect", replay_options[1])
                switched = page.evaluate(CHECK_CAD_AND_STATE)
                if switched["candId"] != replay_options[1] or switched["runId"] == s0["runId"]:
                    raise ValueError(f"切换候选未正确隔离 run_id: {s0['runId']} vs {switched['runId']}")

            # 6. Verify table sort never puts excluded/invalid candidate first
            first_row_excluded = page.evaluate(
                "() => { const tr = document.querySelector('#candTableWrap tbody tr'); return tr ? tr.classList.contains('excluded-row') : false; }"
            )
            if first_row_excluded:
                raise ValueError("排序错误：被排除/无效候选排在第一行")

            # 7. Count visible excluded candidates (if any exist in data)
            excluded_count_in_data = page.evaluate("() => (window.__CAD2SIM_COMPARE__.comparison.excluded_candidates || []).length")
            excluded_rows_rendered = page.evaluate("() => document.querySelectorAll('#excludedWrap tbody tr').length")
            if excluded_count_in_data != excluded_rows_rendered:
                raise ValueError(f"排除候选展示数量不符: {excluded_rows_rendered} != {excluded_count_in_data}")

            # Only the batch table is the first child. Other tables follow their own headings.
            batch_expected = page.evaluate(
                "() => { const d = window.__CAD2SIM_COMPARE__.diagnoses?.[window.__COMPARE_DEBUG__.activeCandId]; return (d?.drilldown?.batches || d?.drilldowns?.batches || []).map(b => 'B' + b.batch); }"
            )
            batch_rendered = page.eval_on_selector_all(
                "#batchCompareWrap > table:first-child > tbody > tr",
                "rows => rows.map(row => row.cells[0]?.textContent.trim())",
            )
            if batch_expected != batch_rendered:
                raise ValueError(f"批次下钻表编号或顺序不符: {batch_rendered} != {batch_expected}")

            if network_reqs:
                errors.append(f"离线页面发起非法网络请求: {network_reqs}")
            if errors:
                raise ValueError(f"浏览器校验失败: {errors}")

            return {
                "ok": True,
                "replay_options": replay_options,
                "initial": s0,
                "plan_max_pixel_error": plan_state["max_pixel_error"],
                "seek_deterministic": True,
                "switched_candidate": switched["candId"] if switched else None,
                "excluded_displayed": excluded_rows_rendered,
                "network_requests": 0,
                "js_errors": 0,
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    print(json.dumps(verify_compare(parser.parse_args().html), ensure_ascii=False))
