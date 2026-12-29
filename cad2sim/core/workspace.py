"""Single-writer Project Workspace manager with cross-process lock, persistent history, and run index."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import yaml

from cad2sim.core.ir import deep_merge, enrich_layout_metrics


class ProjectWorkspace:
    """Owns all reads/writes to a cad2sim project directory."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.manifest_path = self.root / "cad2sim.yml"
        self.ir_dir = self.root / ".cad2sim" / "ir"
        self.cache_dir = self.root / ".cad2sim" / "cache"
        self.out_dir = self.root / ".cad2sim" / "out"
        # Persistent records survive cache clears (invalidate never removes history or runs)
        self.history_dir = self.root / ".cad2sim" / "history"
        self.revisions_dir = self.history_dir / "revisions"
        self.drafts_dir = self.history_dir / "drafts"
        self.runs_dir = self.root / ".cad2sim" / "runs"
        self.profiles_dir = self.root / "profiles"
        self.sources_dir = self.root / "sources"
        self.lock_path = self.root / ".cad2sim" / "workspace.lock"
        for path in (self.sources_dir, self.ir_dir, self.history_dir, self.profiles_dir, self.manifest_path,
                     self.root / "design.json", self.root / "plugins.yml"):
            if path.resolve() != path:
                raise ValueError("工程目录或配置不能通过链接重定向")

    def project_git(self, action, args, target=None):
        from cad2sim.core.project_git import execute

        with self.write_lock():
            return execute(self, action, args, target)

    def ensure_dirs(self) -> None:
        for d in (
            self.root,
            self.ir_dir,
            self.cache_dir,
            self.out_dir,
            self.history_dir,
            self.revisions_dir,
            self.drafts_dir,
            self.runs_dir,
            self.profiles_dir,
            self.sources_dir,
        ):
            if d.resolve() != d:
                raise ValueError("工程目录不能通过链接重定向")
            d.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def write_lock(self, timeout_s: float = 5.0) -> Iterator[None]:
        """Cross-process exclusive lock file for atomic workspace mutations."""
        self.ensure_dirs()
        deadline = time.monotonic() + timeout_s
        fd: int | None = None
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, f"{os.getpid()}:{time.time()}".encode("ascii"))
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"无法获取工程写入锁: {self.root.name}")
                time.sleep(0.02)
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def load_manifest(self) -> dict[str, Any]:
        if not self.manifest_path.exists():
            return {
                "name": self.root.name,
                "preset": "",
                "active_profile": "baseline",
                "strategy": "fifo-default",
                "sources": [],
                "plugins": {"enabled": [], "disabled": [], "settings": {}},
            }
        return yaml.safe_load(self.manifest_path.read_text(encoding="utf-8")) or {}

    def save_manifest(self, manifest: dict[str, Any]) -> None:
        self.ensure_dirs()
        payload = yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False)
        with tempfile.NamedTemporaryFile(
            dir=self.root, delete=False, mode="w", encoding="utf-8"
        ) as f:
            f.write(payload)
            tmp_name = f.name
        os.replace(tmp_name, self.manifest_path)

    def write_ir(self, kind: str, data: dict[str, Any]) -> Path:
        self.ensure_dirs()
        if kind == "layout":
            data = enrich_layout_metrics(data)
        target = self.ir_dir / f"{kind}.json"
        self.write_json(target, data)
        return target

    def write_json(self, path: Path, data: dict[str, Any] | list[Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with tempfile.NamedTemporaryFile(
            dir=path.parent, delete=False, mode="w", encoding="utf-8"
        ) as f:
            f.write(payload)
            tmp_name = f.name
        os.replace(tmp_name, path)

    def read_json(self, path: Path, default: Any = None) -> Any:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def invalidate(self) -> None:
        """Clear rebuildable IR cache only. Never deletes confirmed revision history or runs."""
        for kind in ("layout", "process", "params", "trace", "build", "draft", "cad", "result"):
            (self.ir_dir / f"{kind}.json").unlink(missing_ok=True)

    def read_ir(self, kind: str) -> dict[str, Any] | None:
        target = self.ir_dir / f"{kind}.json"
        if not target.exists():
            return None
        return json.loads(target.read_text(encoding="utf-8"))

    # --- Persistent revision snapshots ---
    def save_revision_snapshot(self, revision: str, snapshot: dict[str, Any]) -> Path:
        self.ensure_dirs()
        snap = dict(snapshot)
        snap.setdefault("revision", revision)
        snap.setdefault("saved_at", datetime.now(timezone.utc).isoformat())
        path = self.record_path(self.revisions_dir, revision, ".json")
        self.write_json(path, snap)
        index = self.read_json(self.history_dir / "revisions_index.json", [])
        if not any(item.get("revision") == revision for item in index):
            index.append(
                {
                    "revision": revision,
                    "parent_revision": snap.get("parent_revision"),
                    "summary": snap.get("summary", ""),
                    "request_id": snap.get("request_id"),
                    "restored_from": snap.get("restored_from"),
                    "saved_at": snap["saved_at"],
                }
            )
            self.write_json(self.history_dir / "revisions_index.json", index)
        return path

    def list_revisions(self) -> list[dict[str, Any]]:
        return self.read_json(self.history_dir / "revisions_index.json", [])

    def record_path(self, directory: Path, key: str, suffix: str = ".json") -> Path:
        path = directory / (key + suffix)
        if (not key or Path(key).name != key or ":" in key or key.startswith(".")
                or not path.resolve().is_relative_to(self.root) or path.resolve().parent != directory):
            raise ValueError("无效的工程记录编号或目录")
        return path

    def load_revision_snapshot(self, revision: str) -> dict[str, Any] | None:
        return self.read_json(self.record_path(self.revisions_dir, revision, ".json"), None)

    # --- Persistent run records ---
    def record_run(self, run_record: dict[str, Any], trace: dict[str, Any] | None = None) -> Path:
        with self.write_lock():
            return self._record_run(run_record, trace)

    def _record_run(self, run_record, trace):
        run_id = run_record["run_id"]
        meta_path = self.record_path(self.runs_dir, run_id, ".meta.json")
        if trace is not None:
            import hashlib
            path = self.record_path(self.runs_dir, run_id, ".trace.json")
            self.write_json(path, trace)
            run_record = dict(run_record, trace_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        self.write_json(meta_path, run_record)
        index = self.read_json(self.runs_dir / "index.json", [])
        index = [r for r in index if r.get("run_id") != run_id]
        index.append(run_record)
        self.write_json(self.runs_dir / "index.json", index)
        return meta_path

    def list_runs(self) -> list[dict[str, Any]]:
        return self.read_json(self.runs_dir / "index.json", [])

    def load_run_meta(self, run_id: str) -> dict[str, Any] | None:
        return self.read_json(self.record_path(self.runs_dir, run_id, ".meta.json"), None)

    def load_run_trace(self, run_id: str) -> dict[str, Any] | None:
        import hashlib
        path = self.record_path(self.runs_dir, run_id, ".trace.json")
        meta = self.load_run_meta(run_id)
        if not meta or not path.is_file():
            return None
        data = path.read_bytes()
        if meta.get("trace_sha256") and hashlib.sha256(data).hexdigest() != meta["trace_sha256"]:
            raise ValueError("历史轨迹内容与运行记录不一致")
        trace = json.loads(data)
        if trace.get("run_id") != run_id or meta["project_id"] != self.root.name or meta.get("status") != "ok":
            raise ValueError("运行编号、工程或状态不符")
        return trace

    def list_profiles(self) -> list[str]:
        if not self.profiles_dir.exists():
            return []
        return sorted(p.stem for p in self.profiles_dir.glob("*.json"))

    def load_profile(self, name: str) -> dict[str, Any]:
        path = self.record_path(self.profiles_dir, name, ".json")
        if not path.exists():
            raise FileNotFoundError(f"Profile not found: {name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def save_profile(self, name: str, data: dict[str, Any]) -> Path:
        self.ensure_dirs()
        path = self.record_path(self.profiles_dir, name, ".json")
        self.write_json(path, data)
        return path

    def resolve_params(self, profile_name: str | None = None) -> dict[str, Any]:
        """Merge base ParamsIR with the active or requested Profile overrides."""
        base = self.read_ir("params") or {}
        manifest = self.load_manifest()
        prof = profile_name or manifest.get("active_profile")
        if prof and (Path(prof).name != prof or ":" in prof or prof in (".", "..")):
            raise ValueError("无效工况名")
        if prof and prof != "baseline" and not (self.profiles_dir / f"{prof}.json").is_file():
            raise ValueError(f"工况不存在 {prof}")
        if prof and (self.profiles_dir / f"{prof}.json").exists():
            override = self.load_profile(prof)
            return deep_merge(base, override)
        return base

    def register_source(self, rel_path: str, plugin_id: str, role: str = "auto") -> dict[str, Any]:
        manifest = self.load_manifest()
        sources = manifest.setdefault("sources", [])
        entry = {"path": rel_path, "plugin": plugin_id, "role": role}
        for i, existing in enumerate(sources):
            if existing.get("path") == rel_path:
                sources[i] = entry
                break
        else:
            sources.append(entry)
        self.save_manifest(manifest)
        return entry
