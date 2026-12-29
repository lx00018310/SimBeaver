"""Built-in Excel Input Plugin -> ParamsIR demand & SKU profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl

from cad2sim.runtime.contracts import InputPlugin, PluginManifest


class DocExcelPlugin(InputPlugin):
    manifest = PluginManifest(
        id="doc-excel",
        name="Excel SKU & Order Importer",
        kind="input",
        version="0.1.0",
        entrypoint="cad2sim.plugins.inputs.doc_excel:DocExcelPlugin",
        extensions=[".xlsx"],
        settings_schema={},
        builtin=True,
    )

    def ingest(self, source_path: Path, context: dict[str, Any] | None = None) -> dict[str, Any]:
        wb = openpyxl.load_workbook(source_path, data_only=True, read_only=True)
        if context and context.get("role") == "reference":
            # Retain Excel row/column numbering. Read cached values only, never evaluate a formula.
            try:
                sheets = []
                for sheet in wb.worksheets[:10]:
                    rows = [[value if isinstance(value, (int, float, str)) or value is None else str(value)
                             for value in row] for row in sheet.iter_rows(
                                 max_row=min(sheet.max_row or 200, 200),
                                 max_col=min(sheet.max_column or 40, 40), values_only=True)]
                    sheets.append({"name": sheet.title, "rows": rows,
                                   "truncated": not sheet.max_row or not sheet.max_column
                                   or sheet.max_row > 200 or sheet.max_column > 40})
                return {"role": "reference", "sheets": sheets, "truncated": len(wb.worksheets)>10,
                        "values": "Excel 缓存值，未重新计算，空白可能是公式缺少缓存"}
            finally:
                wb.close()
        if next(wb.worksheets[0].values, ())[:3] == ("排车号码", "物料", "物料号码"):
            try:
                return {"params": {"demand": _vehicle_orders(wb.worksheets[0].values)}}
            finally:
                wb.close()
        sku_profiles: dict[str, dict[str, Any]] = {}
        orders: list[dict[str, Any]] = []

        for name in wb.sheetnames:
            ws = wb[name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            headers = [str(c).strip().lower() if c is not None else "" for c in rows[0]]

            if "pallet_boxes" in headers and "sku" in headers:
                idx_sku = headers.index("sku")
                idx_name = headers.index("name") if "name" in headers else -1
                idx_pb = headers.index("pallet_boxes")
                idx_lb = headers.index("layer_boxes") if "layer_boxes" in headers else -1
                for r in rows[1:]:
                    if not r or r[idx_sku] is None:
                        continue
                    sku = str(r[idx_sku]).strip()
                    sku_profiles[sku] = {
                        "name": str(r[idx_name]).strip() if idx_name >= 0 and r[idx_name] else sku,
                        "pallet_boxes": int(r[idx_pb]),
                        "layer_boxes": int(r[idx_lb]) if idx_lb >= 0 and r[idx_lb] else None,
                        "source": source_path.name,
                    }
            elif "order_id" in headers and "boxes" in headers:
                idx_oid = headers.index("order_id")
                idx_sku = headers.index("sku") if "sku" in headers else -1
                idx_box = headers.index("boxes")
                idx_flow = headers.index("flow") if "flow" in headers else -1
                idx_rel = headers.index("release_minute") if "release_minute" in headers else -1
                for r in rows[1:]:
                    if not r or r[idx_oid] is None:
                        continue
                    orders.append(
                        {
                            "order_id": str(r[idx_oid]).strip(),
                            "sku": str(r[idx_sku]).strip() if idx_sku >= 0 and r[idx_sku] else "",
                            "boxes": int(r[idx_box] or 0),
                            "flow": str(r[idx_flow]).strip() if idx_flow >= 0 and r[idx_flow] else "pick",
                            "release_minute": float(r[idx_rel] or 0.0) if idx_rel >= 0 else 0.0,
                        }
                    )

        wb.close()
        pick_boxes = sum(o["boxes"] for o in orders if o.get("flow", "pick") == "pick")
        total_boxes = sum(o["boxes"] for o in orders)
        if not sku_profiles and not orders:
            raise ValueError("未识别订单或 SKU 表头，需 order_id / sku / boxes 或排车明细")
        demand: dict[str, Any] = {}
        if sku_profiles:
            demand["sku_profiles"] = sku_profiles
        if orders:
            demand["orders"] = orders
        if total_boxes > 0:
            demand["total_boxes"] = total_boxes
        if pick_boxes > 0:
            demand["target_pick_boxes"] = pick_boxes

        return {"params": {"demand": demand}}


def _vehicle_orders(rows):
    from collections import Counter

    headers = (
        "排车号码",
        "物料",
        "物料号码",
        "整板规格",
        "交货数量",
        "整板数量",
        "整板板数",
        "零头数量",
        "零头板数",
    )
    if next(rows)[:9] != headers:
        raise ValueError("排车明细表头与整板、零头口径不一致")
    seen, skus, orders = Counter(), {}, []
    vehicle_totals = {}
    direct, included = {}, {}
    total = full = rest = excluded = 0
    order = None
    for i, row in enumerate(rows, 2):
        if not any(v is not None for v in row):
            continue
        vehicle, sku, name, size, qty, whole, pallets, remainder, _ = row[:9]
        if sku is None and name is None and size is None and type(vehicle) is int:
            if (vehicle, qty, whole, remainder) != (seen.total(), total, full, rest):
                raise ValueError("车次或交货合计与表尾不一致")
            return dict(
                total_boxes=total,
                target_pick_boxes=rest - excluded,
                orders=orders,
                sku_profiles=skus,
                vehicles=seen.total(),
                vehicle_totals=vehicle_totals,
                excluded_boxes=excluded,
                shipping_manifest={"totals": included, "direct": direct, "excluded": total-sum(included.values())},
            )
        if vehicle is not None:
            key = str(vehicle).strip()
            seen[key] += 1
            order = key if seen[key] == 1 else f"{key}（第{seen[key]}车）"
        if (
            not order
            or not sku
            or any(type(v) is not int or v < 0 for v in (size, qty, whole, pallets, remainder))
            or not size
            or whole != size * pallets
            or qty != whole + remainder
        ):
            raise ValueError(f"第 {i} 行缺少数据或整板与零头不守恒")
        vehicle_totals[order] = vehicle_totals.get(order, 0) + qty
        total += qty
        full += whole
        rest += remainder
        if len(row) > 9 and str(row[9]).strip() == "栈板车":
            excluded += remainder
            continue
        if qty:
            included[order] = included.get(order, 0) + qty
        if pallets:
            direct.setdefault(order, []).append(dict(sku=str(sku).strip(), size=size, pallets=pallets))
        if remainder:
            sku = str(sku).strip()
            spec = skus.setdefault(sku, dict(name=name, pallet_boxes=size))
            if spec["pallet_boxes"] != size:
                raise ValueError(f"{sku} 整板规格冲突")
            orders.append(dict(order_id=order, sku=sku, boxes=remainder, flow="pick", release_minute=0))
    raise ValueError("排车明细缺少表尾合计")
