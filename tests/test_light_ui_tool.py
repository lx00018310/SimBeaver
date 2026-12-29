"""Unit tests for CAD2Sim Light UI programmatic composer and visual contract gate."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cad2sim.gui.light_ui import (
    render_light_page,
    render_light_portal,
    validate_light_ui_html,
)
from cad2sim.runtime.tools import ToolCatalog
from cad2sim.pipeline import Cad2SimHub


class TestLightUiTool(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = ToolCatalog()

    def test_source_reuse_keeps_original_and_checks_nested_tabs(self):
        from cad2sim.core import offline
        from cad2sim.gui.light_ui import STATIC_DIR
        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(td)
            ctx = {"hub": hub}
            out = Path(td) / offline.FILENAME
            for name in ("viewer_25d", "compare_25d", "exchange"):
                source = STATIC_DIR / (name + ".html")
                page = source.read_bytes()
                self.assertTrue(validate_light_ui_html(page.decode())["ok"], name)
                hub.ws.publish_html(source, "html-bundle")
                result = self.catalog.call_tool("compose_report_html", {
                    "output_path": out.name, "source_portal_path": out.name,
                    "tabs": [{"source_portal_tab": 0}, {"sections": [{"title": "详情"}]}]}, ctx)
                self.assertEqual(result["status"], "ok", result)
                pages = offline.unpack(out.read_bytes(), hub.ws.load_deliveries()[out.name])
                self.assertEqual(pages["html-bundle"][1], page)
                self.assertTrue(validate_light_ui_html(out.read_text("utf8"))["ok"])
            for path in ("../elsewhere.html", "other.html"):
                res = self.catalog.call_tool("compose_report_html", {
                    "output_path": path, "sections": [{"title": "x"}]}, ctx)
                self.assertEqual(res["status"], "failed")
            self.assertEqual(self.catalog.call_tool("check_html_ui", {"html_path": str(out)}, {})["status"], "failed")

    def test_color_and_embedded_boundaries(self):
        import html
        for content in [
            "<style>body, .cad-figure {background:#0f172a;color:#2563eb}</style>",
            "<style>body {background:#000!important;color:#0000ff}</style>",
            "<div data-cad-visual='true' style='color:blue'>正文</div>",
            "<script>document.body.style.background='#000000'</script>",
        ]:
            page = render_light_page(title="test", sections=[{"body_html": content}])
            self.assertFalse(validate_light_ui_html(page)["ok"], content)
            embedded = '<iframe srcdoc="' + html.escape(page) + '"></iframe>'
            self.assertFalse(validate_light_ui_html(render_light_page(title="test", sections=[{"body_html": embedded}]))["ok"])

    def test_compose_single_page_and_check_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "cad2sim_offline.html"
            ctx = {"hub": Cad2SimHub(td)}
            res = self.catalog.call_tool(
                "compose_report_html",
                {
                    "output_path": str(out_file),
                    "title": "自动优化结论",
                    "subtitle": "9 套方案寻优对比",
                    "sections": [
                        {
                            "id": "sec-hero",
                            "title": "核心结论",
                            "hero": {
                                "eyebrow": "01 · 核心结论",
                                "title": "AGV 16→20 + 码垛 12→14 可缩短全厂清空耗时 <span class='em-primary'>9.68%</span>",
                                "chips": [{"label": "候选方案", "value": "9"}],
                            },
                            "body_html": "<div class='kpi-grid'><div class='kpi-card is-primary'><div class='lbl'>清空耗时</div><div class='val'>33.72 h</div></div></div>",
                        },
                        {
                            "id": "sec-bars",
                            "title": "横向对比",
                            "heading": "自由发挥的自定义图表内容",
                            "question": "验证工具对内容形态零限制。",
                            "body_html": "<div class='sub-card'><p>任意业务图表与文字。</p></div>",
                        },
                    ],
                },
                ctx,
            )
            self.assertEqual(res["status"], "ok", res)
            self.assertTrue(out_file.is_file())

            chk = self.catalog.call_tool("check_html_ui", {"html_path": str(out_file)}, ctx)
            self.assertEqual(chk["status"], "ok", chk)
            self.assertTrue(chk["data"]["validation"]["ok"])

    def test_compose_rejects_dark_background_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "cad2sim_offline.html"
            ctx = {"hub": Cad2SimHub(td)}
            res = self.catalog.call_tool(
                "compose_report_html",
                {
                    "output_path": str(out_file),
                    "title": "违规深色测试",
                    "extra_css": ".hero-banner { background: #1e3a8a; color: #fff; }",
                    "sections": [{"title": "测试", "body_html": "<p>test</p>"}],
                },
                ctx,
            )
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["issues"][0]["code"], "ui_contract_violation")
            self.assertFalse(out_file.exists())

    def test_validate_catches_dark_portal_and_deck_mode(self) -> None:
        bad_tab = "<!doctype html><html><body class='deck-mode' style='background:#0f172a'><h1>bad</h1></body></html>"
        portal = render_light_portal([{"id": "t1", "title": "旧页", "html": bad_tab}])
        check = validate_light_ui_html(portal)
        self.assertFalse(check["ok"])
        codes = {i["code"] for i in check["issues"]}
        self.assertIn("dark_background_forbidden", codes)
        self.assertIn("ppt_deck_mode_forbidden", codes)

    def test_compose_multi_tab_portal_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "cad2sim_offline.html"
            ctx = {"hub": Cad2SimHub(td)}
            res = self.catalog.call_tool(
                "compose_report_html",
                {
                    "output_path": str(out_file),
                    "title": "CAD2Sim · 三页离线报告",
                    "tabs": [
                        {
                            "id": "opt",
                            "title": "自动优化结论",
                            "kind": "auto-optimization",
                            "sections": [{"title": "结论", "body_html": "<div class='callout good'>通过</div>"}],
                        },
                        {
                            "id": "ver",
                            "title": "布局与参数核验",
                            "kind": "verification",
                            "sections": [{"title": "核验", "body_html": "<div class='sub-card'>核验通过</div>"}],
                        },
                    ],
                },
                ctx,
            )
            self.assertEqual(res["status"], "ok", res)
            chk = self.catalog.call_tool("check_html_ui", {"html_path": str(out_file)}, ctx)
            self.assertEqual(chk["status"], "ok", chk)
            self.assertEqual(chk["data"]["validation"]["checked_tabs"], ["自动优化结论", "布局与参数核验"])

    def test_compose_rejects_forbidden_blue_or_amber_accent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "cad2sim_offline.html"
            ctx = {"hub": Cad2SimHub(td)}
            res = self.catalog.call_tool(
                "compose_report_html",
                {
                    "output_path": str(out_file),
                    "title": "违规强调色测试",
                    "extra_css": ".custom-tag { color: #2563eb; background: #fffbeb; }",
                    "sections": [{"title": "测试", "body_html": "<p>test</p>"}],
                },
                ctx,
            )
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["issues"][0]["code"], "ui_contract_violation")
            self.assertFalse(out_file.exists())

    def test_portal_has_iframe_hidden_rule_and_validator_guards_it(self) -> None:
        tab_html = render_light_page(
            title="测试页",
            sections=[{"title": "板块", "body_html": "<p>ok</p>"}],
        )
        portal = render_light_portal(
            [
                {"id": "t1", "title": "页签一", "html": tab_html},
                {"id": "t2", "title": "页签二", "html": tab_html},
            ]
        )
        self.assertIn("iframe[hidden]{display:none!important}", portal)
        self.assertTrue(validate_light_ui_html(portal)["ok"])

        broken_portal = portal.replace("iframe[hidden]{display:none!important}", "")
        chk = validate_light_ui_html(broken_portal)
        self.assertFalse(chk["ok"])
        self.assertIn("portal_iframe_hidden_missing", {i["code"] for i in chk["issues"]})

    def test_cad_drawing_svg_and_figure_exempt_from_color_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "cad2sim_offline.html"
            ctx = {"hub": Cad2SimHub(td)}
            cad_svg = (
                "<div class='cad-figure' data-cad-visual='true'>"
                "<div style='color:#38bdf8;background:#0c1422'>CAD 图层图例（深底蓝图）</div>"
                "<svg viewBox='0 0 200 100' style='background:#0c1422'>"
                "<rect x='10' y='10' width='80' height='40' fill='#1e293b' stroke='#38bdf8'/>"
                "<line x1='10' y1='60' x2='180' y2='60' stroke='#fbbf24'/>"
                "<text x='50' y='35' fill='#ffffff'>ST-01</text>"
                "</svg></div>"
            )
            res = self.catalog.call_tool(
                "compose_report_html",
                {
                    "output_path": str(out_file),
                    "title": "布局核验",
                    "extra_css": ".cad-figure { background: #0c1422; }",
                    "sections": [{"title": "拓扑图", "body_html": cad_svg}],
                },
                ctx,
            )
            self.assertEqual(res["status"], "ok", res)
            chk = self.catalog.call_tool("check_html_ui", {"html_path": str(out_file)}, ctx)
            self.assertEqual(chk["status"], "ok", chk)


if __name__ == "__main__":
    unittest.main()
