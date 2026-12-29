"""Constrained object-level change proposals, revision restore, requirements ledger, and persistent questions."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from cad2sim.core import model
from cad2sim.core.design import Design
from cad2sim.core.validator import validate_document


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _current_revision(ws) -> str:
    conf = model.saved_design(ws)
    return conf.get("revision") or "initial"


def _find_operation(ops: list[dict[str, Any]], target: str) -> tuple[int, dict[str, Any]] | tuple[None, None]:
    """Match an operation by stable id, 'op:<name>', 'op-<name>', or exact name."""
    key = target
    if key.startswith("op:"):
        key = key[3:]
    elif key.startswith("operation:"):
        key = key[10:]
    matches = [(i, op) for i, op in enumerate(ops)
               if op.get("id") in (target, key) or op.get("name") in (target, key)]
    return matches[0] if len(matches) == 1 else (None, None)


def _get_nested(obj: dict[str, Any], path: list[str]) -> tuple[bool, Any]:
    cur: Any = obj
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _set_nested(obj: dict[str, Any], path: list[str], value: Any) -> None:
    cur = obj
    for part in path[:-1]:
        if part not in cur or not isinstance(cur[part], dict):
            cur[part] = {}
        cur = cur[part]
    cur[path[-1]] = value


def _check_profile_override(ws, section_path: list[str], new_value: Any) -> dict[str, Any] | None:
    manifest = ws.load_manifest()
    prof = manifest.get("active_profile", "baseline")
    prof_data = ws.profile_overrides(prof)
    found, val = _get_nested(prof_data, section_path)
    if found and val != new_value:
        return {
            "code": "profile_override_conflict",
            "severity": "warn",
            "message": f"当前工况 {prof} 将 {'.'.join(section_path)} 覆盖为 {val}，可能遮盖新值 {new_value}",
            "target": ".".join(section_path),
        }
    return None


def _draft_key(draft):
    body = {k: v for k, v in draft.items() if k not in ("draft_id", "created_at")}
    return "chg-" + model.digest(body)[:16]


def _valid(draft, draft_id, project, revision, source, profile):
    return (draft and draft.get("draft_id") == draft_id == _draft_key(draft)
            and draft.get("project_id") == project and draft.get("base_revision") == revision
            and draft.get("source_key") == source and draft.get("profile_key") == profile)


def pending_drafts(ws):
    paths = list(ws.drafts_dir.glob("chg-*.json"))
    if not paths:
        return []
    base = (_current_revision(ws), model.source_key(ws), model.profile_key(ws))
    results = []
    for path in paths:
        draft = ws.read_json(ws.record_path(ws.drafts_dir, path.stem))
        if _valid(draft, path.stem, ws.root.name, *base):
            results.append({key: draft[key] for key in (
                "draft_id", "parent_draft_id", "created_at", "reason", "diff", "round_diff", "affected_runs")})
    return sorted(results, key=lambda item: item["created_at"], reverse=True)


def propose_change(hub, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and stage a constrained object-level change draft without mutating confirmed design."""
    ws = hub.ws
    schema_issues = validate_document("change", payload)
    if schema_issues:
        return {
            "status": "failed",
            "summary": f"变更请求不符合契约：{schema_issues[0].path} {schema_issues[0].message}",
            "data": {},
            "issues": [
                {"code": "schema_invalid", "severity": "error", "message": i.message, "target": i.path}
                for i in schema_issues
            ],
            "artifacts": [],
            "effective_revision": _current_revision(ws),
            "run_id": None,
            "request_id": payload.get("request_id"),
        }

    req_id = payload["request_id"]
    if payload["project_id"] != ws.root.name:
        return _conflict_resp(_current_revision(ws), req_id, "wrong_project", "工程编号不一致", "project_id")
    payload_hash = model.digest(payload)
    req_store_path = ws.history_dir / "requests.json"
    req_store = ws.read_json(req_store_path, {})

    if req_id in req_store:
        prev = req_store[req_id]
        if prev.get("payload_hash") == payload_hash:
            replay = copy.deepcopy(prev["response"])
            replay["data"]["idempotent_replay"] = True
            return replay
        return {
            "status": "conflict",
            "summary": f"请求编号 {req_id} 已被用于不同的变更内容",
            "data": {"request_id": req_id},
            "issues": [
                {
                    "code": "request_id_conflict",
                    "severity": "error",
                    "message": "同一 request_id 不允许携带不同内容",
                    "target": req_id,
                }
            ],
            "artifacts": [],
            "effective_revision": _current_revision(ws),
            "run_id": None,
            "request_id": req_id,
        }

    cur_rev = _current_revision(ws)
    if payload["base_revision"] != cur_rev:
        return {
            "status": "conflict",
            "summary": f"基线版本不匹配：请求基于 {payload['base_revision']}，当前有效版本为 {cur_rev}",
            "data": {"expected_revision": cur_rev, "provided_revision": payload["base_revision"]},
            "issues": [
                {
                    "code": "stale_base_revision",
                    "severity": "error",
                    "message": "确认版本已变化，请基于最新版本重新提案",
                    "target": "base_revision",
                }
            ],
            "artifacts": [],
            "effective_revision": cur_rev,
            "run_id": None,
            "request_id": req_id,
        }

    if not hub.current() or not model.reviewed(ws):
        return _conflict_resp(cur_rev, req_id, "source_changed", "请先确认当前资料的模型", "base_revision")
    source = model.source_key(ws)
    allowed = set(payload.get("allowed_changes") or [])
    profile = model.profile_key(ws)
    parent_id = payload.get("parent_draft_id")
    parent = {}
    if parent_id:
        parent = ws.read_json(ws.record_path(ws.drafts_dir, parent_id))
        if not _valid(parent, parent_id, ws.root.name, cur_rev, source, profile):
            return _conflict_resp(cur_rev, req_id, "stale_draft", "父草稿不存在、已失效或工况已变化", parent_id)
    base_design = parent["design"] if parent else model.current_design(ws)
    new_design = copy.deepcopy(base_design)

    diff_items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    no_op_count = 0

    manifest = ws.load_manifest()
    strategy_id = parent.get("strategy_after") or manifest.get("strategy", "fifo-default")
    strategy_params = parent.get("strategy_params_after", manifest.get("strategy_params", {}))
    for item in payload["changes"]:
        op = item["op"]
        target = item["target"]
        field = item.get("field")
        change_key = f"{target}.{field}" if field else target

        if allowed and change_key not in allowed and target not in allowed:
            return {
                "status": "conflict",
                "summary": f"变更对象 {change_key} 超出 allowed_changes 允许范围",
                "data": {"out_of_scope": [change_key], "allowed_changes": sorted(allowed)},
                "issues": [
                    {
                        "code": "out_of_allowed_scope",
                        "severity": "error",
                        "message": f"禁止修改允许范围之外的对象：{change_key}",
                        "target": change_key,
                    }
                ],
                "artifacts": [],
                "effective_revision": cur_rev,
                "run_id": None,
                "request_id": req_id,
            }

        if op == "set":
            units = {"seconds": "s", "parallel": "count", "shift_hours": "h", "item_pitch_m": "m",
                     "conveyor_speed_mps": "m/s", "speed_mps": "m/s", "count": "count", "dock_seconds": "s",
                     "palletizer_bpm": "bpm", "depalletizer_bpm": "bpm", "empty_pallet_swap_s": "s",
                     "finished_pallet_boxes": "boxes", "source_pallet_boxes": "boxes", "target_pick_boxes": "boxes"}
            if field in units and item.get("unit") != units[field]:
                return _conflict_resp(cur_rev, req_id, "wrong_unit", f"{field} 需要单位 {units[field]}", target)

        # 1. Operation targets: op:<name> / op-... / operation:<name>
        if target.startswith(("op:", "op-", "operation:")):
            inherited = ws.read_ir("process").get("rules", {}).get("operations", [])
            ops = new_design.setdefault("rules", {}).setdefault("operations", copy.deepcopy(inherited))
            if op == "add":
                if not isinstance(item.get("value"), dict):
                    return _conflict_resp(cur_rev, req_id, "add_invalid", "新增工序需要对象值", target)
                if _find_operation([item["value"]], target)[1] is None or any(
                    _find_operation([existing], target)[1] is not None for existing in ops
                ):
                    return _conflict_resp(cur_rev, req_id, "invalid_target", "新增工序与目标不符或重复", target)
                ops.append(copy.deepcopy(item["value"]))
                diff_items.append({"op": "add", "target": target, "after": item["value"]})
                continue

            idx, op_obj = _find_operation(ops, target)
            if op_obj is None:
                return _conflict_resp(cur_rev, req_id, "target_not_found", f"未找到目标工序：{target}", target)

            if op == "remove":
                if "old" in item and item["old"] != op_obj:
                    return _conflict_resp(cur_rev, req_id, "old_value_mismatch", "删除对象已变化", target)
                removed = ops.pop(idx)
                diff_items.append({"op": "remove", "target": target, "before": removed, "after": None})
            elif op == "set":
                if field not in {"seconds", "parallel", "after", "pauses", "name"}:
                    return _conflict_resp(cur_rev, req_id, "unknown_field", "不支持的工序属性", change_key)
                before = op_obj.get(field)
                if "old" in item and before != item["old"]:
                    return _conflict_resp(
                        cur_rev,
                        req_id,
                        "old_value_mismatch",
                        f"{target}.{field} 当前值为 {before}，与预期旧值 {item['old']} 不符",
                        change_key,
                    )
                if before == item["value"]:
                    no_op_count += 1
                    continue
                op_obj[field] = item["value"]
                diff_items.append(
                    {
                        "op": "set",
                        "target": target,
                        "field": field,
                        "before": before,
                        "after": item["value"],
                        "unit": item.get("unit"),
                    }
                )
            else:
                return _conflict_resp(cur_rev, req_id, "unsupported_op", f"工序不支持操作 {op}", target)

        # 2. Parameter targets: params.<group>.<field> or params.shift_hours
        elif target == "params" or target.startswith("params."):
            parts = target.split(".")[1:]
            if field:
                parts.append(field)
            params_obj = new_design.setdefault("params", {})
            exists, before = _get_nested(params_obj, parts)
            if op == "set":
                from cad2sim.core.validator import load_schema
                schema = load_schema("params")
                for part in parts:
                    schema = schema.get("properties", {}).get(part, {})
                if schema.get("type") not in ("number", "integer", "boolean"):
                    return _conflict_resp(cur_rev, req_id, "unknown_field", "参数路径未声明或不是标量", change_key)
                if not exists:
                    exists, before = _get_nested(ws.resolve_params(), parts)
                if "old" in item and before != item["old"]:
                    return _conflict_resp(
                        cur_rev,
                        req_id,
                        "old_value_mismatch",
                        f"{target} 当前值为 {before}，与预期旧值 {item['old']} 不符",
                        change_key,
                    )
                if exists and before == item["value"]:
                    no_op_count += 1
                    continue
                _set_nested(params_obj, parts, item["value"])
                diff_items.append(
                    {
                        "op": "set",
                        "target": target,
                        "field": field,
                        "before": before,
                        "after": item["value"],
                        "unit": item.get("unit"),
                    }
                )
                prof_warn = _check_profile_override(ws, parts, item["value"])
                if prof_warn:
                    return _conflict_resp(cur_rev, req_id, prof_warn["code"], prof_warn["message"], change_key)
            else:
                return _conflict_resp(cur_rev, req_id, "unsupported_op", f"参数不支持操作 {op}", target)

        # 2b. Scheduling & fleet rule targets: target == "rules"
        elif target == "rules":
            allowed_rule_fields = {
                "admission_policy",
                "admission_weights",
                "batch_policy",
                "sku_policy",
                "palletizer_policy",
                "agv_dispatch_policy",
                "agv_aging_scale_s",
                "lane_release_policy",
                "lane_release_kit_ratio",
                "lane_release_max_wait_s",
                "slice_minutes",
                "dispatch_buffer_target",
                "enable_wip_buffer",
                "wip_idle_seconds",
                "loading_fleet",
                "direct_fleet",
                "extra_starts",
            }
            if op != "set" or field not in allowed_rule_fields:
                return _conflict_resp(cur_rev, req_id, "unknown_field", f"不支持的规则字段或操作：{change_key}", change_key)
            rules_obj = new_design.setdefault("rules", {})
            before = rules_obj.get(field, ((ws.read_ir("process") or {}).get("rules") or {}).get(field))
            if "old" in item and before != item["old"]:
                return _conflict_resp(
                    cur_rev,
                    req_id,
                    "old_value_mismatch",
                    f"rules.{field} 当前值为 {before}，与预期旧值 {item['old']} 不符",
                    change_key,
                )
            if before == item["value"]:
                no_op_count += 1
                continue
            rules_obj[field] = copy.deepcopy(item["value"])
            diff_items.append(
                {
                    "op": "set",
                    "target": "rules",
                    "field": field,
                    "before": before,
                    "after": item["value"],
                    "unit": item.get("unit"),
                }
            )

        # 2c. Default simulation strategy target: target == "strategy", field == "id"
        elif target == "strategy" and field == "params":
            if op != "set" or not isinstance(item.get("value"), dict):
                return _conflict_resp(cur_rev, req_id, "unknown_field", "策略参数应为对象", change_key)
            if "old" in item and item["old"] != strategy_params:
                return _conflict_resp(cur_rev, req_id, "old_value_mismatch", "策略参数已变化", change_key)
            if strategy_params == item["value"]:
                no_op_count += 1
                continue
            diff_items.append(dict(op=op, target=target, field=field, before=strategy_params,
                                   after=item["value"], unit="none"))
            strategy_params = item["value"]
        elif target == "strategy":
            if op != "set" or field != "id" or not isinstance(item.get("value"), str) or not item["value"].strip():
                return _conflict_resp(cur_rev, req_id, "unknown_field", "strategy 目标仅支持 set field='id'", change_key)
            from cad2sim.plugins.strategies.policies import is_registered_strategy_or_extension

            if not is_registered_strategy_or_extension(hub, item["value"]):
                return _conflict_resp(cur_rev, req_id, "strategy_not_found", f"目标策略不可用：{item['value']}", change_key)
            cur_strat = strategy_id
            if "old" in item and cur_strat != item["old"]:
                return _conflict_resp(
                    cur_rev,
                    req_id,
                    "old_value_mismatch",
                    f"当前默认策略为 {cur_strat}，与预期旧值 {item['old']} 不符",
                    change_key,
                )
            if cur_strat == item["value"]:
                no_op_count += 1
                continue
            strategy_id = item["value"]
            strategy_params = {}
            diff_items.append(
                {
                    "op": "set",
                    "target": "strategy",
                    "field": "id",
                    "before": cur_strat,
                    "after": item["value"],
                    "unit": item.get("unit"),
                }
            )

        # 3. Layout / equipment targets: station:<id> / conveyor:<id> / mapping:<key>
        elif target.startswith(("station:", "conveyor:", "mapping:")):
            kind, obj_id = target.split(":", 1)
            if kind == "mapping":
                if op not in ("set", "remove"):
                    return _conflict_resp(cur_rev, req_id, "unsupported_op", "不支持的映射操作", target)
                mapping = new_design.setdefault("mapping", {})
                before = mapping.get(obj_id)
                if op == "remove":
                    if obj_id not in mapping or item.get("old", before) != before:
                        return _conflict_resp(cur_rev, req_id, "mapping_mismatch", "映射不存在或旧值不符", target)
                    mapping.pop(obj_id)
                    diff_items.append({"op": "remove", "target": target, "before": before, "after": None})
                elif op == "set":
                    if "old" in item and before != item["old"]:
                        return _conflict_resp(cur_rev, req_id, "old_value_mismatch", f"{target} 旧值不符", target)
                    if before == item["value"]:
                        no_op_count += 1
                        continue
                    mapping[obj_id] = item["value"]
                    diff_items.append({"op": "set", "target": target, "before": before, "after": item["value"]})
            else:
                layout_ov = new_design.setdefault("layout", {})
                coll_key = "stations" if kind == "station" else "conveyors"
                layout = ws.read_ir("layout") or {}
                items_list = layout_ov.setdefault(coll_key, copy.deepcopy(layout.get(coll_key, [])))
                matches = [x for x in items_list if x.get("id") == obj_id]
                if len(matches) != 1:
                    return _conflict_resp(cur_rev, req_id, "target_not_found", "目标不存在或不唯一", target)
                if kind == "conveyor" and new_design.get("route_source") and field in {"start", "end", "points", "from", "to"}:
                    return _conflict_resp(cur_rev, req_id, "bound_route", "请通过路径规划更新已绑定的端点", target)
                cur_item = matches[0]
                if op == "move" and kind == "station":
                    scale = layout["unit_m"] * 1000
                    pos = item.get("position_mm", [])
                    if len(pos) not in (2, 3):
                        return _conflict_resp(cur_rev, req_id, "invalid_position", "请提供二维或三维毫米坐标", target)
                    axes = "xyz"[:len(pos)]
                    before = [cur_item.get(axis, 0) * scale for axis in axes]
                    if item.get("old", before) != before:
                        return _conflict_resp(cur_rev, req_id, "old_value_mismatch", "位置已变化", target)
                    cur_item.update({axis: v / scale for axis, v in zip(axes, pos)})
                    diff_items.append({"op": "move", "target": target, "before": before, "after": pos})
                elif op == "set" and field in cur_item and field not in {"id", "x", "y", "z", "length_m"}:
                    before = cur_item.get(field)
                    if "old" in item and before != item["old"]:
                        return _conflict_resp(cur_rev, req_id, "old_value_mismatch", f"{change_key} 旧值不符", change_key)
                    if before == item["value"]:
                        no_op_count += 1
                        continue
                    cur_item[field] = item["value"]
                    diff_items.append({"op": "set", "target": target, "field": field, "before": before, "after": item["value"], "unit": item.get("unit")})
                elif op == "remove":
                    if item.get("old", cur_item) != cur_item:
                        return _conflict_resp(cur_rev, req_id, "old_value_mismatch", "删除对象已变化", target)
                    layout_ov[coll_key] = [x for x in items_list if x.get("id") != obj_id]
                    diff_items.append({"op": "remove", "target": target, "before": cur_item, "after": None})
                else:
                    return _conflict_resp(cur_rev, req_id, "unsupported_op", "该布局操作尚不支持", target)
        else:
            return _conflict_resp(cur_rev, req_id, "unknown_target", f"无法识别的变更对象：{target}", target)

    # Validate resulting design via Pydantic Design model
    try:
        checked_design = Design(**new_design).checked()
        data = model.collect(hub, checked_design)
        from cad2sim.core.ir import deep_merge
        active = ws.load_manifest().get("active_profile", "baseline")
        data["params"] = deep_merge(data["params"], ws.profile_overrides(active))
        from cad2sim.plugins.strategies.policies import resolve_strategy_instance, require_strategy_support
        strat = resolve_strategy_instance(hub, strategy_id, strategy_params)
        require_strategy_support(strat, data["layout"], data["process"], data["params"])
        validation = hub.registry.safe_call("physics-validator", "before_simulate", data)
        if not validation["ok"]:
            raise ValueError(validation["issues"])
    except Exception as exc:
        return _conflict_resp(cur_rev, req_id, "design_invalid", f"变更后设计校验失败：{exc}", "design")

    def persist(resp, draft_record=None):
        with ws.write_lock():
            if cur_rev != _current_revision(ws) or source != model.source_key(ws) or profile != model.profile_key(ws):
                return _conflict_resp(cur_rev, req_id, "stale_draft", "基线已改变，请重新提案", "base_revision")
            if any(item.get("request_id") == req_id for item in ws.list_revisions()):
                return _conflict_resp(cur_rev, req_id, "request_id_conflict", "请求号已用于撤回", "request_id")
            req_store = ws.read_json(req_store_path, {})
            if req_id in req_store and req_store[req_id]["payload_hash"] != payload_hash:
                return _conflict_resp(cur_rev, req_id, "request_id_conflict", "请求号已存在", "request_id")
            if req_id in req_store:
                replay = copy.deepcopy(req_store[req_id]["response"])
                replay["data"]["idempotent_replay"] = True
                return replay
            if draft_record:
                ws.write_json(ws.record_path(ws.drafts_dir, draft_record["draft_id"]), draft_record)
            req_store[req_id] = {"payload_hash": payload_hash, "response": resp, "saved_at": _now_iso()}
            ws.write_json(req_store_path, req_store)
        return resp

    if not diff_items and no_op_count > 0:
        resp = {
            "status": "ok",
            "summary": "已是目标值，无需修改",
            "data": {
                "no_op": True,
                "draft_id": parent_id,
                "base_revision": cur_rev,
                "parent_draft_id": parent_id,
                "round_diff": [],
                "diff": parent.get("diff", []),
                "affected_runs": parent.get("affected_runs", []),
            },
            "issues": issues,
            "artifacts": [],
            "effective_revision": cur_rev,
            "run_id": None,
            "request_id": req_id,
        }
        return persist(resp)

    round_diff = diff_items
    diff_items = parent.get("diff", []) + round_diff
    affected_runs = [r["run_id"] for r in ws.list_runs() if r.get("model_revision") == cur_rev]
    strat_after = parent.get("strategy_after") if parent else None
    for d in round_diff:
        if d.get("target") == "strategy" and d.get("field") == "id":
            strat_after = d["after"]
    draft_record = {
        "project_id": ws.root.name,
        "profile_key": profile,
        "parent_draft_id": parent_id,
        "round_diff": round_diff,
        "reason": payload.get("reason", ""),
        "request_id": req_id,
        "base_revision": cur_rev,
        "source_key": source,
        "design": checked_design,
        "strategy_after": strat_after,
        "strategy_params_after": strategy_params,
        "diff": diff_items,
        "allowed_changes": sorted(allowed),
        "affected_runs": affected_runs,
        "issues": issues,
        "created_at": _now_iso(),
    }

    draft_id = draft_record["draft_id"] = _draft_key(draft_record)
    resp = {
        "status": "ok",
        "summary": f"已暂存局部变更草稿 {draft_id}（共 {len(diff_items)} 项变动，待确认）",
        "data": {
            "draft_id": draft_id,
            "parent_draft_id": parent_id,
            "round_diff": round_diff,
            "base_revision": cur_rev,
            "diff": diff_items,
            "affected_runs": affected_runs,
            "no_op": False,
        },
        "issues": issues,
        "artifacts": [],
        "effective_revision": cur_rev,
        "run_id": None,
        "request_id": req_id,
    }
    return persist(resp, draft_record)


def _set_strategy_params(manifest, settings):
    if settings:
        manifest["strategy_params"] = settings
    else:
        manifest.pop("strategy_params", None)


def confirm_change_draft(hub, draft_id: str) -> dict[str, Any]:
    """Atomically confirm a previously staged change draft, snapshotting previous & new revisions."""
    ws = hub.ws
    draft_path = ws.record_path(ws.drafts_dir, draft_id)
    draft = ws.read_json(draft_path)
    if not draft:
        return _conflict_resp(_current_revision(ws), None, "draft_not_found", f"未找到变更草稿：{draft_id}", draft_id)

    cur_rev = _current_revision(ws)
    if draft["base_revision"] != cur_rev:
        return _conflict_resp(
            cur_rev,
            draft.get("request_id"),
            "stale_draft",
            f"草稿 {draft_id} 基于旧版本 {draft['base_revision']}，当前已为 {cur_rev}",
            draft_id,
        )
    cur_source = model.source_key(ws)
    if draft["source_key"] != cur_source:
        return _conflict_resp(
            cur_rev,
            draft.get("request_id"),
            "source_changed",
            "原始资料已变化，请重新生成变更草稿",
            draft_id,
        )

    with ws.revision_write():
        if (_current_revision(ws) != cur_rev or cur_source != model.source_key(ws)
                or ws.read_json(draft_path) != draft
                or not _valid(draft, draft_id, ws.root.name, cur_rev, cur_source, model.profile_key(ws))):
            return _conflict_resp(cur_rev, draft.get("request_id"), "stale_draft", "草稿、来源或基线已变化", draft_id)
        ensure_resolved(ws)
        prev_conf = model.saved_design(ws)
        prev_manifest = ws.load_manifest()
        prev_strategy = prev_manifest.get("strategy", "fifo-default")
        if prev_conf.get("revision") and ws.load_revision_snapshot(prev_conf["revision"]) is None:
            ws.save_revision_snapshot(
                prev_conf["revision"],
                {
                    "revision": prev_conf["revision"],
                    "parent_revision": prev_conf.get("parent_revision"),
                    "source": prev_conf.get("source"),
                    "design": prev_conf.get("design", {}),
                    "strategy": prev_strategy,
                    "strategy_params": prev_manifest.get("strategy_params", {}),
                    "drawing": prev_conf.get("drawing"),
                    "summary": "Confirmed snapshot before change",
                    "change_diff": prev_conf.get("change_diff", []),
                },
            )
        new_strategy = draft.get("strategy_after") or prev_strategy
        new_params = draft.get("strategy_params_after", prev_manifest.get("strategy_params", {}))
        if draft.get("strategy_after") or new_params != prev_manifest.get("strategy_params", {}):
            prev_manifest["strategy"] = new_strategy
            _set_strategy_params(prev_manifest, new_params)
            ws.save_manifest(prev_manifest)
        eff_source = model.source_key(ws)
        new_rev = "rev-" + model.digest([eff_source, draft["design"], new_strategy, cur_rev, draft_id])[:12]
        new_conf = {
            "source": eff_source,
            "design": draft["design"],
            "revision": new_rev,
            "parent_revision": cur_rev,
            "drawing": prev_conf.get("drawing"),
            "content_key": model.digest([eff_source, draft["design"], new_rev]),
            "change_diff": draft["diff"],
            "confirmed_at": _now_iso(),
        }
        ws.write_json(ws.root / "design.json", new_conf)
        ws.save_revision_snapshot(
            new_rev,
            {
                "revision": new_rev,
                "parent_revision": cur_rev,
                "source": eff_source,
                "design": draft["design"],
                "strategy": new_strategy,
                "strategy_params": new_params,
                "parent_strategy": prev_strategy,
                "drawing": prev_conf.get("drawing"),
                "change_diff": draft["diff"],
                "summary": f"Confirmed change draft {draft_id} ({len(draft['diff'])} edits)",
            },
        )
        ingest_res = hub.ingest_all()
    return {
        "status": "ok",
        "summary": f"已确认新版本 {new_rev}（父版本 {cur_rev}）",
        "data": {
            "revision": new_rev,
            "parent_revision": cur_rev,
            "diff": draft["diff"],
            "ingest": ingest_res,
        },
        "issues": [],
        "artifacts": [],
        "effective_revision": new_rev,
        "run_id": None,
        "request_id": draft.get("request_id"),
    }


def restore_revision(hub, target_revision: str, request_id: str | None = None) -> dict[str, Any]:
    """Restore a historical revision as a brand-new traceable revision (never erases history)."""
    ws = hub.ws
    snap = ws.load_revision_snapshot(target_revision)
    if not snap:
        return _conflict_resp(
            _current_revision(ws),
            request_id,
            "revision_not_found",
            f"未找到历史版本：{target_revision}",
            target_revision,
        )

    cur_rev = _current_revision(ws)
    cur_source = model.source_key(ws)
    with ws.revision_write():
        if request_id:
            if request_id in ws.read_json(ws.history_dir / "requests.json", {}):
                return _conflict_resp(cur_rev, request_id, "request_id_conflict", "请求号已用于变更", "request_id")
            for item in ws.list_revisions():
                if item.get("request_id") != request_id:
                    continue
                if item["restored_from"] != target_revision:
                    return _conflict_resp(cur_rev, request_id, "request_id_conflict", "撤回请求号与目标不符", target_revision)
                return dict(status="ok", summary="该撤回已执行", data=dict(revision=item["revision"],
                            restored_from=target_revision, idempotent_replay=True), issues=[], artifacts=[], effective_revision=item["revision"],
                            run_id=None, request_id=request_id)
        restored_strategy = snap.get("strategy")
        # Verify source files match snapshot (allowing manifest.strategy itself to differ when restoring a prior strategy!)
        source_matches = snap.get("source") == cur_source
        restored_manifest = None
        if "manifest_subset" in snap:
            from cad2sim.plugins.inputs.cad_dxf import source_hash

            restored_manifest = ws.load_manifest()
            for key in ("active_profile", "plugins", "strategy", "strategy_params"):
                restored_manifest.pop(key, None)
                if key in snap["manifest_subset"]:
                    restored_manifest[key] = snap["manifest_subset"][key]
            profile = restored_manifest.get("active_profile", "baseline")
            if ((profile != "baseline" and profile not in ws.list_profiles())
                    or snap["profile_key"] != model.profile_key(ws, profile)):
                return _conflict_resp(cur_rev, request_id, "profile_changed", "目标工况文件内容已变化", profile)
            check = dict(restored_manifest)
            check.pop("reviewed_source", None)
            check.pop("name", None)
            if "sources" in check:
                check["sources"] = [e for e in check["sources"] if e.get("role") != "diff_base"]
            source_matches = model.digest([check, [(e["path"], source_hash(p)) for e, p in model.sources(ws)]]) == snap["source"]
        elif not source_matches:
            from cad2sim.plugins.inputs.cad_dxf import source_hash

            candidate_strats: list[str] = []
            if restored_strategy:
                candidate_strats.append(restored_strategy)
            else:
                # Recover historical strategy without ever mutating immutable prior snapshots:
                # inspect child snapshots' parent_strategy + known strategies, verified strictly by SHA-256 source_key!
                for rev_meta in ws.list_revisions():
                    ch = ws.load_revision_snapshot(rev_meta["revision"])
                    if ch and ch.get("parent_revision") == target_revision and ch.get("parent_strategy"):
                        candidate_strats.append(ch["parent_strategy"])
                for pid, cls in hub.registry._plugins.items():
                    if cls.manifest.kind == "strategy" and pid not in candidate_strats:
                        candidate_strats.append(pid)
            src_hashes = [(e["path"], source_hash(p)) for e, p in model.sources(ws)]
            for cand_s in candidate_strats:
                m_sim = ws.load_manifest()
                m_sim.pop("reviewed_source", None)
                m_sim.pop("name", None)
                if "sources" in m_sim:
                    m_sim["sources"] = [e for e in m_sim["sources"] if e.get("role") != "diff_base"]
                m_sim["strategy"] = cand_s
                _set_strategy_params(m_sim, snap.get("strategy_params"))
                if model.digest([m_sim, src_hashes]) == snap.get("source"):
                    restored_strategy = cand_s
                    source_matches = True
                    break
        if not source_matches or cur_source != model.source_key(ws) or _current_revision(ws) != cur_rev:
            return _conflict_resp(cur_rev, request_id, "source_changed", "资料或版本已改变，不能套用旧绑定", target_revision)
        if restored_manifest is not None:
            ws.save_manifest(restored_manifest)
            keep = [r for r in list_requirements(ws) if not r.get("template_generated")]
            ids = {r["req_id"] for r in keep}
            keep.extend(r for r in snap["template_requirements"] if r["req_id"] not in ids)
            if keep != list_requirements(ws):
                ws.write_json(ws.history_dir / "requirements.json", keep)
        elif restored_strategy:
            m = ws.load_manifest()
            m["strategy"] = restored_strategy
            _set_strategy_params(m, snap.get("strategy_params"))
            ws.save_manifest(m)
        eff_source = model.source_key(ws)
        new_rev = "rev-" + model.digest([eff_source, snap["design"], restored_strategy, cur_rev, "restore", target_revision])[:12]
        new_conf = {
            "source": eff_source,
            "design": snap["design"],
            "revision": new_rev,
            "parent_revision": cur_rev,
            "restored_from": target_revision,
            "drawing": snap.get("drawing"),
            "content_key": model.digest([eff_source, snap["design"], new_rev]),
            "confirmed_at": _now_iso(),
        }
        ws.write_json(ws.root / "design.json", new_conf)
        ws.save_revision_snapshot(
            new_rev,
            {
                "revision": new_rev,
                "parent_revision": cur_rev,
                "restored_from": target_revision,
                "request_id": request_id,
                "source": eff_source,
                "design": snap["design"],
                "strategy": restored_strategy,
                "strategy_params": snap.get("strategy_params", {}),
                "drawing": snap.get("drawing"),
                "summary": f"Restored from {target_revision}",
            },
        )
        ingest_res = hub.ingest_all()
    return {
        "status": "ok",
        "summary": f"已撤回至历史版本 {target_revision}，生成可追溯新版本 {new_rev}",
        "data": {
            "revision": new_rev,
            "parent_revision": cur_rev,
            "restored_from": target_revision,
            "ingest": ingest_res,
        },
        "issues": [],
        "artifacts": [],
        "effective_revision": new_rev,
        "run_id": None,
        "request_id": request_id,
    }


# --- Requirements Ledger (A2.5) ---
VALID_REQ_STATES = ("implemented", "pending_confirmation", "unsupported", "excluded")


def list_requirements(ws) -> list[dict[str, Any]]:
    return ws.read_json(ws.history_dir / "requirements.json", [])


def ensure_resolved(ws):
    if list_questions(ws, only_open=True) or any(
        r["status"] in ("pending_confirmation", "unsupported") for r in list_requirements(ws)
    ):
        raise ValueError("请先处理待确认问题或未支持的需求")


def upsert_requirement(ws, entry: dict[str, Any]) -> dict[str, Any]:
    status = entry.get("status", "pending_confirmation")
    if status not in VALID_REQ_STATES:
        raise ValueError(f"无效需求状态: {status}")
    if status == "implemented" and (not entry.get("check_method") or not entry.get("target_field")
                                    or entry.get("expected") is None):
        raise ValueError("已实现的要求需要目标字段、期望值和检查方法")
    if status == "implemented":
        expected = entry["expected"]
        method = entry["check_method"]
        sequence = (method == "Q04.required_sequence" and isinstance(expected, list) and expected
                    and all(isinstance(s, str) and s.strip() for s in expected))
        closure = (method == "Q06.order_tail_closure" and isinstance(expected, dict) and expected.get("order_id")
                   and all(type(expected.get(k)) is int and expected[k] > 0 for k in ("order_boxes", "boxes_per_pallet")))
        if not (sequence or closure):
            raise ValueError("检查方法或验收值不支持执行，请核对工序顺序或订单闭合条件")
    if status == "excluded" and not entry.get("reason"):
        raise ValueError("排除需求必须记录用户决定")
    req_id = entry.get("req_id") or ("req-" + model.digest([entry.get("original_text", ""), _now_iso()])[:8])
    record = {
        "req_id": req_id,
        "original_text": entry.get("original_text", ""),
        "status": status,
        "scope": entry.get("scope", "project"),
        "target_field": entry.get("target_field", ""),
        "expected": entry.get("expected"),
        "check_method": entry.get("check_method", ""),
        "reason": entry.get("reason", ""),
        "updated_at": _now_iso(),
    }
    with ws.write_lock():
        items = list_requirements(ws)
        items = [r for r in items if r.get("req_id") != req_id]
        items.append(record)
        ws.write_json(ws.history_dir / "requirements.json", items)
    return record


# --- Persistent Questions & Feedback Loop (A2.6) ---
def list_questions(ws, *, only_open: bool = False) -> list[dict[str, Any]]:
    items = ws.read_json(ws.history_dir / "questions.json", [])
    if only_open:
        return [q for q in items if q.get("status") == "open"]
    return items


def add_question(ws, *, question_id: str | None = None, target_id: str, prompt: str, consequence: str = "") -> dict[str, Any]:
    qid = question_id or ("q-" + model.digest([target_id, prompt])[:8])
    with ws.write_lock():
        items = ws.read_json(ws.history_dir / "questions.json", [])
        existing = next((q for q in items if q.get("question_id") == qid), None)
        if existing:
            if (existing["target_id"], existing["prompt"], existing["consequence"]) != (target_id, prompt, consequence):
                raise ValueError("问题编号已存在且内容不一致")
            if existing["status"] != "open":
                raise ValueError("该问题已解决，新增问题请使用新的 question_id")
            return existing
        rec = {
            "question_id": qid,
            "target_id": target_id,
            "prompt": prompt,
            "consequence": consequence,
            "status": "open",
            "answer": None,
            "rationale": "",
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        items.append(rec)
        ws.write_json(ws.history_dir / "questions.json", items)
    return rec


def resolve_question(ws, *, question_id: str, answer: Any, rationale: str = "") -> dict[str, Any]:
    with ws.write_lock():
        items = ws.read_json(ws.history_dir / "questions.json", [])
        if answer is None or (isinstance(answer, str) and not answer.strip()) or (isinstance(answer, (list, dict)) and not answer):
            raise ValueError("请填写实际答复")
        found = None
        for q in items:
            if q.get("question_id") == question_id:
                q["status"] = "resolved"
                q["answer"] = answer
                q["rationale"] = rationale
                q["updated_at"] = _now_iso()
                found = q
                break
        if found is None:
            raise ValueError(f"未找到待确认问题：{question_id}")
        ws.write_json(ws.history_dir / "questions.json", items)
    return found


def _conflict_resp(cur_rev: str, req_id: str | None, code: str, message: str, target: str) -> dict[str, Any]:
    return {
        "status": "conflict",
        "summary": message,
        "data": {},
        "issues": [{"code": code, "severity": "error", "message": message, "target": target}],
        "artifacts": [],
        "effective_revision": cur_rev,
        "run_id": None,
        "request_id": req_id,
    }


def recipe_store(ws):
    data = ws.read_json(ws.record_path(ws.history_dir, "project_recipes"),
                        {"versions": {}, "active": {}, "reviews": []})
    return dict(data, catalog_revision=model.digest(data))


def _update_recipes(ws, revision, update):
    with ws.write_lock():
        store = recipe_store(ws)
        if store.pop("catalog_revision") != revision:
            raise ValueError("配方目录版本已改变，请重新读取")
        update(store)
        ws.write_json(ws.record_path(ws.history_dir, "project_recipes"), store)
        return model.digest(store)


def save_recipe(ws, revision, recipe):
    key = recipe["recipe_id"] + "@" + recipe["version"]
    digest = model.digest(recipe)

    def save(store):
        if key in store["versions"]:
            raise ValueError("该版本已存在，请使用新版本号")
        store["versions"][key] = dict(recipe=recipe, digest=digest, verified=False)

    return dict(key=key, digest=digest, catalog_revision=_update_recipes(ws, revision, save))


def activate_recipe(ws, revision, recipe, note, params):
    name, version = recipe["recipe_id"], recipe["version"]

    def activate(store):
        entry = store["versions"][name+"@"+version]
        if entry["digest"] != model.digest(recipe):
            raise ValueError("试用版本与保存版本不同")
        entry["verified"] = True
        store["reviews"].append(dict(recipe_id=name, version=version, previous=store["active"].get(name),
                                     note=note, tested_params_digest=model.digest(params), time=_now_iso()))
        store["active"][name] = version

    return _update_recipes(ws, revision, activate)


def disable_recipe(ws, revision, name, note):
    def disable(store):
        if not note.strip() or name not in store["active"]:
            raise ValueError("请提供停用理由和已启用的工程配方")
        old = store["active"].pop(name)
        for entry in store["versions"].values():
            if entry["recipe"]["recipe_id"] == name:
                entry["verified"] = False
        store["reviews"].append(dict(recipe_id=name, version=None, previous=old, note=note, time=_now_iso()))

    return _update_recipes(ws, revision, disable)
