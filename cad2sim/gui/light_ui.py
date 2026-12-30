"""CAD2Sim Light UI Programmatic Composer & Visual Contract Gate.

Locks visual consistency (unified light background, black primary text,
ONLY green emphasis & red warning accents, full-page vertical scroll,
rounded rectangle section boxes) while leaving content composition open.
"""

from __future__ import annotations

import base64
import gzip
import colorsys
import zlib
import html
import json
import re
from pathlib import Path
from typing import Any

STATIC_DIR = Path(__file__).resolve().parent / "static"

_COLOR = re.compile(r"#[0-9a-f]{3,8}\b|(?:rgb|hsl)a?\([^)]*\)|\b(?:black|blue|orange|yellow|purple|navy|cyan|magenta)\b", re.I)
_CAD_SELECTOR = re.compile(r"""(?:^|[\s>])(?:svg|canvas)\b|\.cad-figure\b|\[data-cad-visual=["']?true["']?\]""", re.I)


def _color_issue(prop, token):
    token = token.lower()
    if token.startswith("#"):
        value = token[1:]
        if len(value) in (3, 4):
            value = "".join(c * 2 for c in value)
        if len(value) not in (6, 8) or (len(value) == 8 and int(value[6:], 16) < 64):
            return
        rgb = [int(value[i:i+2], 16) / 255 for i in (0, 2, 4)]
    elif "(" in token:
        nums = re.findall(r"[\d.]+%?", token)
        if len(nums) < 3:
            return
        if len(nums) > 3 and float(nums[3].rstrip("%")) < 0.25:
            return
        if token.startswith("hsl"):
            rgb = colorsys.hls_to_rgb(float(nums[0])/360, float(nums[2].rstrip("%"))/100, float(nums[1].rstrip("%"))/100)
        else:
            rgb = [float(n.rstrip("%")) / (100 if n.endswith("%") else 255) for n in nums[:3]]
    elif token == "black":
        rgb = [0, 0, 0]
    else:
        return "forbidden_accent_color"
    hue, _, _ = colorsys.rgb_to_hsv(*rgb)
    if ("background" in prop or prop.startswith("--bg")) and max(rgb) < .42:
        return "dark_background_forbidden"
    if max(rgb) - min(rgb) > .19 and 13 < hue*360 < 347 and not 85 <= hue*360 <= 179:
        return "forbidden_accent_color"


LIGHT_PORTAL_CSS = """<style>
*{box-sizing:border-box}
body{height:100dvh;margin:0;display:flex;flex-direction:column;background:#f4f6fa;color:#111827;font:14px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
header,nav{display:flex;align-items:center;gap:6px}
header{padding:0 18px;background:#ffffff;border-bottom:1px solid #e5e7eb;flex:none;box-shadow:0 1px 2px rgba(17,24,39,.03)}
strong{letter-spacing:.2px;margin-right:16px;color:#111827;font-size:15px}
strong span{color:#059669}
nav{overflow:auto;scrollbar-width:thin;height:48px}
button{background:transparent;white-space:nowrap;border:0;border-bottom:3px solid transparent;padding:0 14px;color:#374151;cursor:pointer;font:inherit;font-weight:500;height:100%;transition:.15s}
button:hover{background:#f8f9fb;color:#111827}
button[aria-current]{color:#059669;border-bottom-color:#059669;background:#ecfdf5;font-weight:700}
code{margin-left:auto;white-space:nowrap;color:#6b7280;background:#f3f4f6;padding:3px 9px;border-radius:6px;font-size:12px;max-width:26vw;overflow:hidden;text-overflow:ellipsis}
main{flex:1;min-height:0;position:relative;overflow:hidden;background:#f4f6fa}
iframe{position:absolute;inset:0;display:block;border:none;width:100%;height:100%;background:#f4f6fa}
iframe[hidden]{display:none!important}
#status{position:absolute;inset:0;z-index:2;background:#f4f6fa;color:#374151;display:grid;place-items:center;font-weight:500}
#status[hidden]{display:none!important}
@media(max-width:850px){header{padding:0 8px}code,strong{display:none}button{padding:0 10px}}
</style>"""


def load_light_ui_css() -> str:
    return (STATIC_DIR / "light_ui.css").read_text(encoding="utf-8")


def load_light_scrollspy_js() -> str:
    return (STATIC_DIR / "light_scrollspy.js").read_text(encoding="utf-8")


def encode_page_b64_gz(html_text: str) -> str:
    return base64.b64encode(gzip.compress(html_text.encode("utf-8"), compresslevel=6, mtime=0)).decode("ascii")


def decode_page_b64_gz(b64_gz: str) -> str:
    return gzip.decompress(base64.b64decode(b64_gz, validate=True)).decode("utf-8")


def extract_portal_pages(portal_html: str) -> list[dict[str, Any]]:
    """Extract decoded page records from a multi-tab cad2sim offline portal HTML."""
    m = re.search(
        r'<script\s+type="application/json"\s+id="cad2sim-pages">(.*?)</script>',
        portal_html,
        flags=re.S,
    )
    if not m:
        return [{"id": "single_page", "title": "single_page", "html": portal_html}]
    raw_pages = json.loads(m.group(1))
    if not isinstance(raw_pages, list) or not raw_pages or not all(
            isinstance(p, dict) and isinstance(p.get("data"), str) and p.get("data") for p in raw_pages):
        raise ValueError("缺少有效的离线页签")
    out: list[dict[str, Any]] = []
    for p in raw_pages:
        val = p.get("data", "")
        decoded = decode_page_b64_gz(val)
        out.append({**p, "html": decoded})
    return out


def render_light_page(
    *,
    title: str,
    subtitle: str = "",
    sections: list[dict[str, Any]],
    extra_css: str = "",
    extra_js: str = "",
    doc_title: str | None = None,
) -> str:
    """Render a standalone full-page-scroll HTML strictly enforcing the CAD2Sim Light UI contract.

    Each entry in `sections` is wrapped inside a `<section class="page-box">` rounded rectangle card:
      - id (optional): DOM id
      - title (required): short label shown in the sticky top anchor pills
      - eyebrow (optional): section eyebrow text (e.g. "01 · 核心结论")
      - heading (optional): H2 title (or H1 if hero is set)
      - question (optional): 1-line subtitle
      - hero (optional dict): {"eyebrow"?, "title", "subtitle"?, "chips"?: [{"label", "value"}]}
      - header_right_html (optional): optional badges/pills rendered on right of `.sec-head`
      - body_html (required): arbitrary HTML content freely composed by the AI Agent
    """
    if not sections:
        raise ValueError("sections must be a non-empty list")

    sec_blocks: list[str] = []
    ids = set()
    for idx, sec in enumerate(sections, start=1):
        sec_id = html.escape(str(sec.get("id") or f"sec-{idx}"))
        if sec_id in ids:
            raise ValueError("板块编号重复")
        ids.add(sec_id)
        sec_title = html.escape(str(sec.get("title") or f"板块 {idx}"))
        parts: list[str] = []

        hero = sec.get("hero")
        if isinstance(hero, dict):
            h_eyebrow = html.escape(str(hero.get("eyebrow") or f"{idx:02d} · {sec.get('title', '总览')}"))
            h_title = str(hero.get("title") or "")
            h_sub = str(hero.get("subtitle") or "")
            chips = hero.get("chips") or []
            chips_html = ""
            if chips:
                chips_inner = "".join(
                    f'<div class="hero-chip"><span>{html.escape(str(c.get("label", "")))}</span>'
                    f'<b>{html.escape(str(c.get("value", "")))}</b></div>'
                    for c in chips
                )
                chips_html = f'<div class="hero-chips">{chips_inner}</div>'
            sub_tag = f'<p class="hero-sub">{h_sub}</p>' if h_sub else ""
            parts.append(
                f'<div class="hero-banner">'
                f'<div><div class="eyebrow">{h_eyebrow}</div>'
                f'<h1 class="hero-title">{h_title}</h1>{sub_tag}</div>'
                f"{chips_html}</div>"
            )
        elif sec.get("heading"):
            eyebrow = html.escape(str(sec.get("eyebrow") or f"{idx:02d} · {sec.get('title', '')}"))
            heading = str(sec.get("heading"))
            q = str(sec.get("question") or "")
            q_tag = f'<div class="sec-q">{q}</div>' if q else ""
            right = str(sec.get("header_right_html") or "")
            right_tag = f"<div>{right}</div>" if right else ""
            parts.append(
                f'<div class="sec-head">'
                f'<div><div class="eyebrow">{eyebrow}</div><h2>{heading}</h2>{q_tag}</div>'
                f"{right_tag}</div>"
            )

        body_html = str(sec.get("body_html") or "")
        if body_html:
            parts.append(body_html)

        sec_blocks.append(
            f'<section class="page-box" id="{sec_id}" data-title="{sec_title}">\n'
            + "\n".join(parts)
            + "\n</section>"
        )

    light_css = load_light_ui_css()
    scrollspy_js = load_light_scrollspy_js()
    page_title = html.escape(doc_title or f"{title} · SimBeaver")
    sub_span = f'<span class="topbar-sub">{html.escape(subtitle)}</span>' if subtitle else ""
    extra_js_block = f"\n{extra_js}\n" if extra_js.strip() else ""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{page_title}</title>
<style>
{light_css}
{extra_css}
</style>
</head>
<body>
<header class="topbar">
  <div>
    <span class="topbar-title">{html.escape(title)}</span>
    {sub_span}
  </div>
  <nav class="nav-pills" id="navPills" aria-label="板块目录"></nav>
</header>

<main class="page-flow">
{chr(10).join(sec_blocks)}
</main>

<script>
{scrollspy_js}
initDeoddScrollNav();{extra_js_block}
</script>
</body>
</html>"""


def render_light_portal(
    pages: list[dict[str, Any]],
    *,
    title: str = "SimBeaver · 离线仿真",
) -> str:
    """Package multiple HTML tabs into a single-file offline portal with a unified light header."""
    if not pages:
        raise ValueError("pages must be a non-empty list")

    packed: list[dict[str, Any]] = []
    for idx, p in enumerate(pages):
        html_str = str(p.get("html") or "")
        if not html_str and isinstance(p.get("data"), str):
            b64_gz = p["data"]
        else:
            b64_gz = encode_page_b64_gz(html_str)
        packed.append(
            {
                "id": str(p.get("id") or f"tab-{idx + 1}"),
                "title": str(p.get("title") or f"页面 {idx + 1}"),
                "kind": str(p.get("kind") or "custom"),
                "data": b64_gz,
            }
        )

    if len({p["id"] for p in packed}) != len(packed):
        raise ValueError("页签编号重复")
    pages_json = json.dumps(packed, ensure_ascii=True, separators=(",", ":")).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
{LIGHT_PORTAL_CSS}
</head>
<body>
<header><strong>CAD<span>2</span>Sim</strong><nav aria-label="仿真页面"></nav><code></code></header>
<main><div id="status" role="status">正在打开页面…</div></main>
<script type="application/json" id="cad2sim-pages">{pages_json}</script>
<script>
const pages = JSON.parse(document.getElementById('cad2sim-pages').textContent);
const nav = document.querySelector('nav');
const main = document.querySelector('main');
const label = document.querySelector('code');
const status = document.getElementById('status');
const frames = new Map();
const inflight = new Map();
let activeTab = 0;

async function inflateB64(b64) {{
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const ds = new DecompressionStream('gzip');
  const stream = new Blob([bytes]).stream().pipeThrough(ds);
  return await new Response(stream).text();
}}

async function openTab(idx) {{
  const p = pages[idx];
  if (!p) return;
  activeTab = idx;
  [...nav.children].forEach((b, i) => {{
    if (i === idx) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  }});
  label.textContent = p.title;
  for (const [k, fr] of frames.entries()) fr.hidden = (k !== idx);
  if (frames.has(idx)) {{ status.hidden = true; return; }}
  status.hidden = false;
  status.textContent = '正在加载 ' + p.title + '…';
  try {{
    let task = inflight.get(idx);
    if (!task) {{
      task = inflateB64(p.data).then((htmlStr) => {{
        const fr = document.createElement('iframe');
        fr.title = p.title;
        fr.srcdoc = htmlStr;
        fr.hidden = (activeTab !== idx);
        main.appendChild(fr);
        frames.set(idx, fr);
        inflight.delete(idx);
        return fr;
      }});
      inflight.set(idx, task);
    }}
    await task;
    for (const [k, fr] of frames.entries()) fr.hidden = (k !== activeTab);
    if (activeTab === idx) status.hidden = true;
  }} catch (err) {{
    inflight.delete(idx);
    if (activeTab === idx) status.textContent = '页面加载失败：' + (err && err.message ? err.message : String(err));
  }}
}}

pages.forEach((p, i) => {{
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.textContent = p.title;
  btn.onclick = () => openTab(i);
  nav.appendChild(btn);
}});
if (pages.length) openTab(0);
</script>
</body>
</html>"""


def _strip_cad_visual_containers(html_text: str) -> str:
    """Remove balanced HTML containers marked with data-cad-visual or class='... cad-figure ...'."""
    marker_re = re.compile(
        r"<(?P<tag>div|figure|section|article)\b[^>]*(?:data-cad-visual\s*=\s*['\"]?true\b|\bclass=[\"'][^\"']*\bcad-figure\b[^\"']*[\"'])[^>]*>",
        re.IGNORECASE,
    )
    out: list[str] = []
    pos = 0
    while True:
        m = marker_re.search(html_text, pos)
        if not m:
            out.append(html_text[pos:])
            break
        out.append(html_text[pos : m.start()])
        tag = m.group("tag").lower()
        tag_re = re.compile(rf"</?{tag}\b[^>]*>", re.IGNORECASE)
        depth = 1
        scan = m.end()
        while depth > 0:
            tm = tag_re.search(html_text, scan)
            if not tm:
                scan = len(html_text)
                break
            token = tm.group(0)
            if token.startswith("</"):
                depth -= 1
            elif not token.endswith("/>"):
                depth += 1
            scan = tm.end()
        if depth or not re.search(r"<(?:svg|canvas)\b", html_text[m.end():scan], re.I):
            out.append(m.group(0))
            pos = m.end()
        else:
            pos = scan
    return "".join(out)


def _strip_cad_visual_regions(html_text: str) -> str:
    """Strip scripts and CAD/modeling visual regions (<svg>, <canvas>, .cad-figure / data-cad-visual).

    CAD drawings, millimeter topology maps, and 2.5D/3D engineering views are exempt from
    the light-background and green/red-only UI chrome restrictions so they render with optimal
    engineering legibility (e.g., dark CAD canvas + crisp white labels + multi-layer colors).
    """
    cleaned = re.sub(r"<script[^>]*>.*?</script>", "", html_text, flags=re.S | re.I)
    cleaned = _strip_cad_visual_containers(cleaned)
    cleaned = re.sub(r"<svg\b[^>]*>.*?</svg>", "", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<canvas\b[^>]*>.*?</canvas>", "", cleaned, flags=re.S | re.I)
    return cleaned


def _check_single_html_page(html_text: str, label: str, shell=False) -> list[dict[str, str]]:
    issues = []
    srcdoc = re.compile(r"""<iframe\b[^>]*?\bsrcdoc\s*=\s*(["'])(.*?)\1""", re.I | re.S)
    for _, embedded in srcdoc.findall(html_text):
        issues.extend(_check_single_html_page(html.unescape(embedded), label + ":srcdoc"))
    cleaned = _strip_cad_visual_regions(srcdoc.sub("<iframe ", html_text))
    css = []
    for style in re.findall(r"<style\b[^>]*>(.*?)</style>", cleaned, re.S | re.I):
        for selector, props in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", style, flags=re.S)):
            if not all(_CAD_SELECTOR.search(part.strip()) for part in selector.split(",")):
                css.append(props)
    css.extend(value for _, value in re.findall(r"""\bstyle\s*=\s*(['"])(.*?)\1""", cleaned, re.I | re.S))
    for js in re.findall(r"<script\b[^>]*>(.*?)</script>", html_text, re.I | re.S):
        for prop, value in re.findall(r"""\.style\.(background(?:Color)?|color|cssText)\s*=\s*['"]([^'"]+)""", js):
            css.append(value if prop == "cssText" else prop + ":" + value)
    found = set()
    for prop, value in re.findall(r"([\w-]+)\s*:\s*([^;{}]+)", ";".join(css)):
        for token in _COLOR.findall(value):
            code = _color_issue(prop.lower(), token)
            if code and code not in found:
                found.add(code)
                issues.append({"scope": label, "code": code, "message": f"非图纸区域样式不符合浅色双色规范：{prop} {token}"})
    if shell:
        if not re.search(r"iframe\[hidden\]\s*\{[^}]*display\s*:\s*none", cleaned):
            issues.append({"scope": label, "code": "portal_iframe_hidden_missing", "message": "缺少隐藏非活动页签规则"})
        return issues
    if re.search(r'<body\b[^>]*\bclass=["\'][^"\']*\bdeck-mode\b', cleaned, flags=re.I):
        issues.append(
            {
                "scope": label,
                "code": "ppt_deck_mode_forbidden",
                "message": "检测到 body 启用了 deck-mode（PPT 翻页），违反全页纵向滚动规范。",
            }
        )
    if "--bg-canvas" not in cleaned and "#f4f6fa" not in cleaned.lower():
        issues.append(
            {
                "scope": label,
                "code": "missing_light_canvas_token",
                "message": "缺少统一浅色画布令牌（--bg-canvas / #f4f6fa）。",
            }
        )
    has_rounded_box = (
        "page-box" in cleaned
        or "border-radius:var(--radius-box)" in cleaned.replace(" ", "")
        or "border-radius:16px" in cleaned.replace(" ", "")
    )
    if not has_rounded_box:
        issues.append(
            {
                "scope": label,
                "code": "missing_rounded_section_box",
                "message": "缺少圆角矩形板块容器（section.page-box / border-radius: 16px）。",
            }
        )
    return issues


def validate_light_ui_html(html_text: str) -> dict[str, Any]:
    """Validate a standalone HTML or multi-tab cad2sim offline portal against the Light UI contract."""
    issues: list[dict[str, str]] = []
    checked_tabs: list[str] = []

    def visit(doc, label, depth):
        if depth > 10:
            raise ValueError("离线页签嵌套过深")
        if 'id="cad2sim-pages"' in doc:
            pages = extract_portal_pages(doc)
            if "data" not in pages[0] or len({p.get("id") for p in pages}) != len(pages):
                raise ValueError("离线页签缺少索引或编号重复")
            issues.extend(_check_single_html_page(doc, label + ":portal", shell=True))
            for p in pages:
                visit(p["html"], str(p.get("title") or p.get("id")), depth+1)
        else:
            checked_tabs.append(label)
            issues.extend(_check_single_html_page(doc, label))

    try:
        visit(html_text, "single_page", 0)
    except (ValueError, OSError, TypeError, EOFError, zlib.error) as exc:
        issues.append({"code": "invalid_page", "scope": "portal", "message": str(exc)})

    return {
        "ok": len(issues) == 0,
        "checked_tabs": checked_tabs,
        "issue_count": len(issues),
        "issues": issues,
    }


def build_light_viewer_from_data_script(data_script_tag: str) -> str:
    """Rebuild a standalone light-theme full-page-scroll 2.5D viewer from an existing __CAD2SIM_DATA__ script tag."""
    html_src = (STATIC_DIR / "viewer_25d.html").read_text(encoding="utf-8")
    renderer_js = (STATIC_DIR / "generic_25d.js").read_text(encoding="utf-8")
    return html_src.replace("<!--__RENDERER_25D__-->", f"<script>\n{renderer_js}\n</script>").replace(
        "<!--__DATA_BOOTSTRAP__-->", data_script_tag
    )


def upgrade_source_tab_html(raw_html: str) -> str:
    """Upgrade a preserved tab from an older cad2sim_offline.html portal to the unified Light UI contract."""
    m_data = re.search(r"<script>\s*window\.__CAD2SIM_DATA__\s*=\s*.*?</script>", raw_html, flags=re.S)
    if m_data:
        return build_light_viewer_from_data_script(m_data.group(0))
    return raw_html

