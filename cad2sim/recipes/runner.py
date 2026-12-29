"""Schema-validated declarative recipe runner and capability lifecycle manager."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from cad2sim.core.validator import validate_document

RECIPES_DIR = Path(__file__).resolve().parent
CATALOG_PATH = RECIPES_DIR / "catalog.json"

_PLACEHOLDER_RE = re.compile(r"^\$\{([a-zA-Z0-9_.-]+)\}$")

# Customer-data / absolute-path / anonymous-block leakage guard patterns (used during capability promotion)
_LEAKAGE_PATTERNS = [
    re.compile(r"客户专用|仅限本项目|customer_private|client_specific", re.IGNORECASE),
    re.compile(r"[A-Za-z]:\\\\|[A-Za-z]:/(?:Users|work|personal|projects)", re.IGNORECASE),
    re.compile(r"(?:/Users/|/home/)[A-Za-z0-9._-]+"),
    re.compile(r"A\$C[0-9a-f]{6,}", re.IGNORECASE),
]

VALID_STATES = ("project_local", "candidate", "verified", "published", "deprecated")


def load_builtin_recipes(recipes_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load and schema-validate all built-in declarative JSON recipes."""
    base = recipes_dir or RECIPES_DIR
    loaded: dict[str, dict[str, Any]] = {}
    for path in sorted(base.glob("*.json")):
        if path.name == "catalog.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        issues = validate_document("recipe", data)
        if issues:
            raise ValueError(f"Invalid recipe {path.name}: {issues[0].path} {issues[0].message}")
        loaded[data["recipe_id"]] = data
    return loaded


def _resolve_ref(expr: str, env: dict[str, Any]) -> Any:
    """Resolve a dotted path like 'params.order_id' or 'steps.s1.data.kpis' without eval."""
    cur: Any = env
    for part in expr.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _bind_value(val: Any, env: dict[str, Any]) -> Any:
    if isinstance(val, str):
        m = _PLACEHOLDER_RE.match(val.strip())
        if m:
            value = _resolve_ref(m.group(1), env)
            if value is None and m.group(1).startswith("steps."):
                raise ValueError(f"步骤输出缺失 {m.group(1)}")
            return value
        return val
    if isinstance(val, list):
        return [v for x in val if (v := _bind_value(x, env)) is not None]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            bound = _bind_value(v, env)
            if bound is not None:
                out[k] = bound
        return out
    return val


def _evaluate_when(when_expr: str | None, env: dict[str, Any]) -> bool:
    """Declarative equality/presence check (never executes arbitrary code)."""
    if not when_expr or not when_expr.strip():
        return True
    expr = when_expr.strip()
    if "==" in expr:
        left, right = [s.strip() for s in expr.split("==", 1)]
        lval = _resolve_ref(left, env)
        rval = right.strip("\"'")
        return str(lval) == rval
    if "!=" in expr:
        left, right = [s.strip() for s in expr.split("!=", 1)]
        lval = _resolve_ref(left, env)
        rval = right.strip("\"'")
        return str(lval) != rval
    return bool(_resolve_ref(expr, env))


class RecipeRunner:
    """Executes declarative recipes against a ToolCatalog with strict schema & iteration bounds."""

    def __init__(self, catalog: Any, recipes_dir: Path | None = None) -> None:
        self.catalog = catalog
        self.recipes = load_builtin_recipes(recipes_dir)

    def list_recipes(self) -> list[dict[str, Any]]:
        return [
            {
                "recipe_id": r["recipe_id"],
                "version": r["version"],
                "title_zh": r["title_zh"],
                "description_zh": r.get("description_zh", ""),
                "state": r.get("state", "published"),
                "requires_tools": list(r.get("requires_tools", [])),
                "parameters": r.get("parameters", {}),
            }
            for r in self.recipes.values()
        ]

    def run(
        self,
        recipe_id: str,
        params: dict[str, Any] | None = None,
        ctx: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if recipe_id not in self.recipes:
            return {
                "status": "unsupported",
                "recipe_id": recipe_id,
                "error": f"未知组合配方：{recipe_id}",
                "steps": {},
            }
        recipe = self.recipes[recipe_id]
        # Verify required tools exist and are available
        missing_tools = []
        for tid in recipe.get("requires_tools", []):
            desc = self.catalog.describe_tool(tid)
            if not desc or not desc.get("available", True):
                missing_tools.append(tid)
        if missing_tools:
            return {
                "status": "unsupported",
                "recipe_id": recipe_id,
                "error": f"配方依赖工具不可用：{', '.join(missing_tools)}",
                "missing_tools": missing_tools,
                "steps": {},
            }

        # Bind parameters with defaults and required checks
        raw_params = dict(params or {})
        bound_params: dict[str, Any] = {}
        missing_params = []
        for pname, pspec in recipe.get("parameters", {}).items():
            if pname in raw_params and raw_params[pname] is not None:
                bound_params[pname] = raw_params[pname]
            elif "default" in pspec:
                bound_params[pname] = copy.deepcopy(pspec["default"])
            elif pspec.get("required"):
                missing_params.append(pname)
        if missing_params:
            return {
                "status": "failed",
                "recipe_id": recipe_id,
                "error": f"缺少必填参数：{', '.join(missing_params)}",
                "missing_params": missing_params,
                "steps": {},
            }

        import jsonschema
        unknown = set(raw_params) - set(recipe["parameters"])
        if unknown:
            return dict(status="failed", recipe_id=recipe_id, error=f"未知参数 {sorted(unknown)}", steps={})
        for key, value in bound_params.items():
            try:
                jsonschema.validate(value, {k: v for k, v in recipe["parameters"][key].items() if k != "required"})
            except jsonschema.ValidationError:
                return dict(status="failed", recipe_id=recipe_id, error=f"参数类型不符 {key}", steps={})
        env: dict[str, Any] = {"params": bound_params, "steps": {}}
        step_results: dict[str, Any] = {}
        executed = 0
        max_iter = int(recipe.get("max_iterations", 10))
        overall_status = "ok"
        failed_step: dict[str, Any] | None = None

        for step in recipe["steps"]:
            if executed >= max_iter:
                overall_status = "failed"
                failed_step = {
                    "step_id": step["step_id"],
                    "tool_id": step["tool_id"],
                    "reason": f"超出配方最大步数限制 max_iterations={max_iter}",
                }
                break
            if not _evaluate_when(step.get("when"), env):
                step_results[step["step_id"]] = {"status": "skipped", "tool_id": step["tool_id"]}
                env["steps"][step["step_id"]] = step_results[step["step_id"]]
                continue

            executed += 1
            try:
                call_args = _bind_value(step.get("args", {}), env)
                res = self.catalog.call_tool(step["tool_id"], call_args, ctx or {})
            except ValueError as exc:
                res = {"status":"failed", "summary":str(exc)}
            step_results[step["step_id"]] = {
                "tool_id": step["tool_id"],
                "status": res.get("status"),
                "summary": res.get("summary"),
                "data": res.get("data", {}),
                "issues": res.get("issues", []),
            }
            env["steps"][step["step_id"]] = step_results[step["step_id"]]

            if step["tool_id"] in ("run_checks", "audit_run") and res.get("status") == "ok":
                findings = res["data"]["checks"]
                if any(r["status"] == "fail" for r in findings):
                    overall_status = "failed"
                elif overall_status != "failed" and (not findings or any(r["status"] == "unverified" for r in findings)):
                    overall_status = "unverified"
                if overall_status != "ok":
                    failed_step = {"step_id": step["step_id"], "tool_id": step["tool_id"], "status": overall_status}
            if recipe.get("state") == "project_local" and overall_status != "ok":
                break
            if res.get("status") != "ok":
                policy = step.get("on_failure", "stop")
                failed_step = {
                    "step_id": step["step_id"],
                    "tool_id": step["tool_id"],
                    "status": res.get("status"),
                    "summary": res.get("summary"),
                }
                if policy == "stop":
                    overall_status = "failed"
                    break
                if policy == "report_unverified" and overall_status != "failed":
                    overall_status = "unverified"
                    break

        outputs = {out_path: _resolve_ref(out_path, env) for out_path in recipe.get("outputs", [])}
        if recipe.get("state") == "project_local" and overall_status == "ok" and any(
                value is None for value in outputs.values()):
            overall_status = "unverified"
            failed_step = {"reason": "输出引用缺失"}
        return {
            "status": overall_status,
            "recipe_id": recipe_id,
            "version": recipe["version"],
            "title_zh": recipe["title_zh"],
            "executed_steps": executed,
            "failed_step": failed_step,
            "steps": step_results,
            "outputs": outputs,
        }


def scan_for_customer_leakage(obj: Any) -> list[str]:
    """Scan a capability card or recipe payload for prohibited customer-specific strings."""
    text = json.dumps(obj, ensure_ascii=False)
    hits: list[str] = []
    for pat in _LEAKAGE_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


class CapabilityCatalog:
    """In-memory / file-backed capability registry supporting promotion, duplicate protection, and rollback."""

    def __init__(self, catalog_path: Path | None = None) -> None:
        self.path = catalog_path or CATALOG_PATH
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.catalog_version: str = raw.get("catalog_version", "1.0.0")
        self._entries: dict[tuple[str, str], dict[str, Any]] = {}
        for item in raw.get("capabilities", []):
            key = (item["capability_id"], item["version"])
            self._entries[key] = copy.deepcopy(item)
        self.non_promoted_private_rules: list[dict[str, str]] = list(raw.get("non_promoted_private_rules", []))

    def list_capabilities(self, *, state: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        out = []
        for (_, _), item in sorted(self._entries.items()):
            if state and item.get("state") != state:
                continue
            if kind and item.get("kind") != kind:
                continue
            out.append(copy.deepcopy(item))
        return out

    def get(self, capability_id: str, version: str | None = None) -> dict[str, Any] | None:
        if version:
            item = self._entries.get((capability_id, version))
            return copy.deepcopy(item) if item else None
        # Candidates and verified previews require an explicit version.
        matches = [
            item
            for (cid, _), item in self._entries.items()
            if cid == capability_id and item.get("state") == "published"
        ]
        if not matches:
            return None
        matches.sort(key=lambda x: tuple(int(p) for p in x["version"].split(".")))
        return copy.deepcopy(matches[-1])

    def register_candidate(self, card: dict[str, Any]) -> dict[str, Any]:
        cid = card.get("capability_id")
        ver = card.get("version")
        if not cid or not isinstance(ver, str) or not re.fullmatch(r"\d+\.\d+\.\d+", ver):
            raise ValueError("能力卡必须包含 capability_id 与 version")
        if (cid, ver) in self._entries:
            raise ValueError(f"同 ID 与版本冲突，禁止覆盖已有能力：{cid}@{ver}")
        leaks = scan_for_customer_leakage(card)
        if leaks:
            raise ValueError(f"能力卡包含客户私有信息，拒绝进入共享目录：{leaks}")
        entry = copy.deepcopy(card)
        entry.setdefault("state", "candidate")
        if entry["state"] not in ("project_local", "candidate"):
            raise ValueError(f"非法能力状态：{entry['state']}")
        self._entries[(cid, ver)] = entry
        return copy.deepcopy(entry)

    def promote(self, capability_id: str, version: str, target_state: str) -> dict[str, Any]:
        key = (capability_id, version)
        if key not in self._entries:
            raise KeyError(f"未找到能力：{capability_id}@{version}")
        if target_state not in VALID_STATES:
            raise ValueError(f"非法目标状态：{target_state}")
        entry = self._entries[key]
        allowed = {"project_local": "candidate", "candidate": "verified", "verified": "published"}
        if allowed.get(entry["state"]) != target_state:
            raise ValueError("禁止跳过候选、验证和发布评审")
        if target_state in {"verified", "published"}:
            leaks = scan_for_customer_leakage(entry)
            if leaks:
                raise ValueError(f"泄漏检查未通过，禁止晋级：{leaks}")
            if not entry.get("fixtures"):
                raise ValueError("晋级至 verified/published 必须附带脱敏验证夹具 fixtures")
            evidence = entry.get("verification") or {}
            required = ("positive", "negative", "missing_evidence", "recovery", "dependencies")
            if not all(evidence.get(k) is True for k in required):
                raise ValueError("缺少正反例、缺证、恢复或依赖验证记录")
            if target_state == "published" and (evidence.get("independent") is not True or not entry.get("review")):
                raise ValueError("缺少独立复测或显式发布评审记录")
        entry["state"] = target_state
        return copy.deepcopy(entry)

    def deprecate_and_rollback(self, capability_id: str, bad_version: str) -> dict[str, Any]:
        key = (capability_id, bad_version)
        if key not in self._entries:
            raise KeyError(f"未找到能力：{capability_id}@{bad_version}")
        self._entries[key]["state"] = "deprecated"
        fallback = self.get(capability_id)
        return {
            "deprecated": f"{capability_id}@{bad_version}",
            "active_fallback": f"{fallback['capability_id']}@{fallback['version']}" if fallback else None,
        }
