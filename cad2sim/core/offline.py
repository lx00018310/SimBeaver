"""One self-contained file. Each original document remains independently verifiable."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import zlib
from pathlib import Path

FILENAME = "cad2sim_offline.html"
TITLES = {
    "html-bundle": "主仿真",
    "experiment-compare": "方案对比",
    "experiment-candidate": "候选回放",
    "report-html": "KPI 报告",
    "exchange": "换盘仿真",
    "openflow3d-html": "3D 仿真",
    "analysis": "图形分析",
    "verification": "布局与参数核验",
}
_MARKER = b'<script type="application/json" id="cad2sim-pages">'


def page_id(record: dict) -> str:
    kind = record["kind"]
    if kind not in TITLES:
        raise ValueError("未知交付页面类型")
    if kind == "experiment-candidate":
        meta = record.get("meta") or {}
        suffix = f":{meta['scenario_id']}:{meta['seed']}" if "scenario_id" in meta and "seed" in meta else ""
        return f"{kind}:{record['experiment_id']}:{record['candidate_id']}{suffix}"
    if kind == "experiment-compare":
        return f"{kind}:{record['experiment_id']}"
    if kind == "exchange" and (layout := (record.get("meta") or {}).get("legacy_layout_digest")):
        return f"{kind}:{record['run_id']}:{layout}"
    if kind in ("exchange", "openflow3d-html"):
        return f"{kind}:{record['run_id']}"
    return kind


def pack(pages: dict[str, tuple[dict, bytes]]) -> bytes:
    if len(pages) == 1:
        return next(iter(pages.values()))[1]
    items = []
    for key, (rec, data) in sorted(pages.items(), key=lambda p: (list(TITLES).index(p[1][0]["kind"]), p[0])):
        items.append({
            "id": key, "kind": rec["kind"], "title": TITLES[rec["kind"]],
            "ref": rec.get("candidate_id") or rec.get("experiment_id") or rec.get("run_id") or "",
            "data": base64.b64encode(gzip.compress(data, compresslevel=3, mtime=0)).decode("ascii"),
        })
    template = (Path(__file__).parents[1] / "gui/static/offline_pages.html").read_bytes()
    encoded = json.dumps(items, separators=(",", ":")).replace("<", "\\u003c").encode("ascii")
    return template.replace(b"__OFFLINE_PAGES__", encoded)


def unpack(data: bytes, record: dict) -> dict[str, tuple[dict, bytes]]:
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError("交付文件摘要不匹配")
    index = record.get("pages")
    if not index:
        return {page_id(record): (record, data)}
    _, marker, body = data.partition(_MARKER)
    payload, closing, _ = body.partition(b"</script>")
    if not marker or not closing or not isinstance(index, dict):
        raise ValueError("多页交付缺少有效页面索引")
    items = json.loads(payload)
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), str)
                                             and isinstance(i.get("data"), str) for i in items):
        raise ValueError("离线页签格式错误")
    pages = {}
    for item in items:
        key = item["id"]
        rec = index.get(key)
        try:
            raw = gzip.decompress(base64.b64decode(item["data"], validate=True))
        except (OSError, ValueError, EOFError, zlib.error) as exc:
            raise ValueError(f"离线页面解压失败: {key}") from exc
        if (not rec or key != page_id(rec) or key in pages
                or hashlib.sha256(raw).hexdigest() != rec["sha256"]):
            raise ValueError(f"独立页面摘要或编号错误: {key}")
        pages[key] = (rec, raw)
    if pages.keys() != index.keys():
        raise ValueError("交付文件缺少已登记的页面")
    return pages
