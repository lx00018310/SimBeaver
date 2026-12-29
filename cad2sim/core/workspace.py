"""Single-writer Project Workspace manager with cross-process lock, persistent history, and run index."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import yaml

from cad2sim import __version__
from cad2sim.core import offline
from cad2sim.core.ir import deep_merge, enrich_layout_metrics

_SAFE_DELIVERY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX_DIGEST_RE = re.compile(r"^[0-9a-fA-F]{12,64}$")
_EXCHANGE_FILENAME_RE = re.compile(r"^(exchange-[0-9a-fA-F]+)-([0-9a-fA-F]{12})\.html$")
_OF3D_FILENAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]{0,127})_openflow3d\.html$")
DELIVERY_KINDS = (
    "html-bundle",
    "report-html",
    "exchange",
    "openflow3d-html",
    "experiment-compare",
    "experiment-candidate",
)


class DeliveryConflictError(ValueError):
    """Raised when publishing a formal HTML deliverable would overwrite an unknown or hand-edited file."""

    def __init__(
        self,
        message: str,
        *,
        filename: str,
        existing_sha256: str,
        expected_sha256: str | None = None,
        reason: str = "untracked_or_modified",
    ) -> None:
        super().__init__(message)
        self.filename = filename
        self.existing_sha256 = existing_sha256
        self.expected_sha256 = expected_sha256
        self.reason = reason

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "existing_sha256": self.existing_sha256,
            "expected_sha256": self.expected_sha256,
            "reason": self.reason,
            "resolution_options": ["overwrite", "backup_and_replace"],
        }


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
        self.experiments_dir = self.root / ".cad2sim" / "experiments"
        self.deliveries_ledger_path = self.history_dir / "deliveries.json"
        self.profiles_dir = self.root / "profiles"
        self.sources_dir = self.root / "sources"
        self.lock_path = self.root / ".cad2sim" / "workspace.lock"
        for path in (self.sources_dir, self.ir_dir, self.history_dir, self.profiles_dir, self.manifest_path,
                     self.out_dir, self.runs_dir, self.experiments_dir,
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

    @contextlib.contextmanager
    def revision_write(self):
        with self.write_lock():
            files = (self.manifest_path, self.root / "design.json", self.history_dir / "revisions_index.json")
            cached = [*self.ir_dir.glob("*.json"), *self.revisions_dir.glob("*.json")]
            saved = {p: p.read_bytes() for p in [*files, *cached] if p.is_file()}
            try:
                yield
            except BaseException:
                for p in [*files, *self.ir_dir.glob("*.json"), *self.revisions_dir.glob("*.json")]:
                    if p not in saved:
                        p.unlink(missing_ok=True)
                    elif not p.exists() or p.read_bytes() != saved[p]:
                        with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as tmp:
                            tmp.write(saved[p])
                        os.replace(tmp.name, p)
                raise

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
        for kind in ("layout", "process", "params", "trace", "build", "draft", "draft_cad", "cad", "result"):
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

    # --- Root-level formal HTML publishing & legacy migration ---
    @staticmethod
    def _validate_delivery_id(value: str | None, label: str) -> str:
        if (
            not isinstance(value, str)
            or not _SAFE_DELIVERY_ID.fullmatch(value)
            or ".." in value
            or "/" in value
            or "\\" in value
            or ":" in value
        ):
            raise ValueError(f"无效的{label}: {value!r}")
        return value

    def delivery_filename(self, kind: str, **ids) -> str:
        if kind != "analysis":
            self._legacy_filename(kind, **ids)
        return offline.FILENAME

    def _legacy_filename(
        self,
        kind: str,
        *,
        run_id: str | None = None,
        layout_digest: str | None = None,
        experiment_id: str | None = None,
        candidate_id: str | None = None,
    ) -> str:
        if kind not in DELIVERY_KINDS:
            raise ValueError(f"不支持的正式交付类型: {kind}")
        if kind == "html-bundle":
            return "cad2sim_offline.html"
        if kind == "report-html":
            return "kpi_report.html"
        if kind == "exchange":
            rid = self._validate_delivery_id(run_id, "换盘运行编号")
            if not isinstance(layout_digest, str) or not _HEX_DIGEST_RE.fullmatch(layout_digest):
                raise ValueError("无效的布局摘要")
            return f"{rid}-{layout_digest[:12]}.html"
        if kind == "openflow3d-html":
            rid = self._validate_delivery_id(run_id, "OpenFlow3D 运行编号")
            return f"{rid}_openflow3d.html"
        if kind == "experiment-compare":
            return "cad2sim_compare.html"
        exp = self._validate_delivery_id(experiment_id, "实验编号")[:16]
        cand = self._validate_delivery_id(candidate_id, "候选编号")[:16]
        return f"cad2sim_{exp}_{cand}.html"

    def delivery_target(self, filename: str) -> Path:
        if (
            not isinstance(filename, str)
            or not filename.endswith(".html")
            or Path(filename).name != filename
            or filename.startswith(".")
            or ".." in filename
            or ":" in filename
            or "/" in filename
            or "\\" in filename
        ):
            raise ValueError(f"非法交付文件名: {filename!r}")
        if self.root.resolve() != self.root:
            raise ValueError("工程根目录不能通过链接重定向")
        target = self.root / filename
        if target.is_symlink():
            raise ValueError(f"交付目标不能是符号链接: {filename}")
        resolved = target.resolve()
        if resolved.parent != self.root or not resolved.is_relative_to(self.root):
            raise ValueError(f"交付目标越界: {filename}")
        if target.exists() and target.is_dir():
            raise ValueError(f"交付目标不能是目录: {filename}")
        return target

    def load_deliveries(self) -> dict[str, Any]:
        return self.read_json(self.deliveries_ledger_path, {})

    def _registered_pages(self, ledger: dict, conflict_policy: str, replacing=None):
        """Under the project lock, read only registered, verified files with known names."""
        pages, retire = {}, {}
        target = self.delivery_target(offline.FILENAME)
        original = target.read_bytes() if target.exists() else None
        if original is None and target.name in ledger:
            raise ValueError("登记的主交付文件缺失，拒绝静默丢失页面")
        backup = None
        if original is not None:
            prev = ledger.get(target.name)
            sha = hashlib.sha256(original).hexdigest()
            if prev and prev.get("sha256") == sha:
                pages.update(offline.unpack(original, prev))
            else:
                if conflict_policy == "reject" or (prev and not prev.get("pages") and offline.page_id(prev) != replacing):
                    raise DeliveryConflictError(
                        f"{target.name} 已被手动修改或未登记，已保留原件。请检查后显式指定冲突策略。",
                        filename=target.name, existing_sha256=sha,
                        expected_sha256=prev.get("sha256") if prev else None,
                        reason="modified_by_user" if prev else "untracked_existing_file",
                    )
                if prev and prev.get("pages"):
                    # Explicit replacement of the shell must still preserve every registered page.
                    pages.update(offline.unpack(original, dict(prev, sha256=sha)))
                if conflict_policy == "backup_and_replace":
                    folder = self.history_dir / "delivery_backups"
                    if folder.resolve() != folder:
                        raise ValueError("备份目录不能通过链接重定向")
                    folder.mkdir(parents=True, exist_ok=True)
                    backup = folder / f"{target.stem}.{sha}.bak"
                    self._atomic_delivery(backup, original)
        for name, rec in ledger.items():
            if name == target.name:
                continue
            path = self.delivery_target(name)
            if not path.exists():
                raise ValueError(f"登记的旧交付文件缺失，拒绝静默丢失页面: {name}")
            match = _EXCHANGE_FILENAME_RE.fullmatch(name)
            expected = self._legacy_filename(
                rec["kind"], run_id=rec.get("run_id"), layout_digest=match[2] if match else None,
                experiment_id=rec.get("experiment_id"), candidate_id=rec.get("candidate_id"),
            )
            if name != expected or rec.get("audit_status") not in ("pass", "warn"):
                raise ValueError(f"旧交付文件名或审查状态异常: {name}")
            data = path.read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            if sha != rec.get("sha256"):
                raise DeliveryConflictError(
                    f"旧页面已修改，无法合并: {name}", filename=name, existing_sha256=sha,
                    expected_sha256=rec.get("sha256"), reason="modified_by_user",
                )
            key = offline.page_id(rec)
            if key in pages and pages[key][1] != data:
                raise ValueError(f"旧交付存在同编号的不同页面: {key}")
            pages[key] = (rec, data)
            retire[path] = data
        return pages, retire, original, backup

    @staticmethod
    def _atomic_delivery(path: Path, data: bytes) -> None:
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, delete=False, prefix=".cad2sim_pub_", suffix=".tmp"
            ) as f:
                tmp = Path(f.name)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _store_pages(self, pages, retire, original, key):
        """Commit the file and page ledger together, restoring prior bytes on I/O failure."""
        target = self.delivery_target(offline.FILENAME)
        content = offline.pack(pages)
        record = dict(pages[key][0], filename=target.name, size_bytes=len(content),
                      sha256=hashlib.sha256(content).hexdigest())
        if len(pages) > 1:
            record["pages"] = {k: rec for k, (rec, _) in pages.items()}
            record["kind"] = "offline-pages"
        if target.exists() != (original is not None) or (original is not None and target.read_bytes() != original):
            raise ValueError("合并期间主文件已变化，已终止发布")
        self._atomic_delivery(target, content)
        removed = []
        try:
            if retire:
                restored = offline.unpack(target.read_bytes(), record)
                if restored.keys() != pages.keys() or any(restored[k][1] != pages[k][1] for k in pages):
                    raise ValueError("合并后的页面与原件不一致")
                for path, data in retire.items():
                    if path.is_symlink() or path.resolve() != path or path.read_bytes() != data:
                        raise ValueError(f"合并期间旧文件发生变化: {path.name}")
                    path.unlink()
                    removed.append(path)
            self.write_json(self.deliveries_ledger_path, {target.name: record})
        except Exception:
            if original is None:
                target.unlink(missing_ok=True)
            else:
                self._atomic_delivery(target, original)
            for path in removed:
                self._atomic_delivery(path, retire[path])
            raise
        return {
            "path": str(target), "filename": target.name, "sha256": record["sha256"],
            "size_bytes": len(content), "kind": pages[key][0]["kind"], "record": record,
            "page_id": key, "page_sha256": pages[key][0]["sha256"], "page_ids": list(pages),
        }

    def consolidate_deliveries(self) -> dict[str, Any]:
        """Fold registered root deliveries and exact, verifiable internal copies into one file."""
        with self.write_lock():
            pages, retire, original, _ = self._registered_pages(self.load_deliveries(), "reject")
            if not pages:
                raise ValueError("没有已登记的正式交付")
            if "html-bundle" in pages:
                rec, raw = pages["html-bundle"]
                duplicate = self.out_dir / offline.FILENAME
                if duplicate.is_file() and duplicate.resolve() == duplicate and duplicate.read_bytes() == raw:
                    retire[duplicate] = raw
                sheet = self.cache_dir / "verification.html"
                if sheet.is_file() and sheet.resolve() == sheet:
                    from cad2sim.plugins.middleware.verification_gate import VerificationGatePlugin

                    embedded = self._extract_embedded_html_bundle_meta(raw.decode("utf-8"))
                    data = sheet.read_bytes()
                    if embedded and VerificationGatePlugin.render(embedded) == data.decode("utf-8").replace("\r\n", "\n"):
                        if b'CAD2Sim Verification Gate' not in raw:
                            info = dict(rec, kind="verification", filename=sheet.name,
                                        sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
                            pages["verification"] = (info, data)
                        retire[sheet] = data
            key = "html-bundle" if "html-bundle" in pages else next(iter(pages))
            if not retire and original is not None:
                return dict(migrated=False, already_current=True, filename=offline.FILENAME,
                            path=str(self.root / offline.FILENAME), sha256=hashlib.sha256(original).hexdigest(),
                            page_ids=list(pages))
            return dict(self._store_pages(pages, retire, original, key), migrated=True, already_current=False)

    def publish_html(
        self,
        staged_path: str | Path,
        kind: str,
        *,
        run_id: str | None = None,
        layout_digest: str | None = None,
        experiment_id: str | None = None,
        candidate_id: str | None = None,
        model_revision: str | None = None,
        source_key: str | None = None,
        audit_status: str = "pass",
        conflict_policy: str = "reject",
        verify_under_lock: Callable[[], None] | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically publish a validated staged HTML artifact to the project root."""
        if conflict_policy not in ("reject", "overwrite", "backup_and_replace"):
            raise ValueError(f"不支持的冲突处理策略: {conflict_policy}")
        staged = Path(staged_path)
        if not staged.exists() or staged.is_symlink() or not staged.is_file():
            raise ValueError("暂存交付文件缺失或类型非法")
        content = staged.read_bytes()
        if not content:
            raise ValueError("暂存交付文件为空，拒绝发布")
        if audit_status not in ("pass", "warn"):
            raise ValueError(f"审查未通过（{audit_status}），拒绝正式发布")

        filename = self.delivery_filename(
            kind,
            run_id=run_id,
            layout_digest=layout_digest,
            experiment_id=experiment_id,
            candidate_id=candidate_id,
        )
        with self.write_lock():
            if verify_under_lock is not None:
                verify_under_lock()
            new_sha256 = hashlib.sha256(content).hexdigest()
            record: dict[str, Any] = {
                "filename": filename,
                "kind": kind,
                "sha256": new_sha256,
                "size_bytes": len(content),
                "run_id": run_id,
                "experiment_id": experiment_id,
                "candidate_id": candidate_id,
                "model_revision": model_revision,
                "source_key": source_key,
                "audit_status": audit_status,
                "tool_version": __version__,
                "published_at": datetime.now(timezone.utc).isoformat(),
            }
            if extra_meta:
                record["meta"] = extra_meta
            key = offline.page_id(record)
            pages, retire, original, backup_path = self._registered_pages(self.load_deliveries(), conflict_policy, key)
            pages[key] = (record, content)
            out = self._store_pages(pages, retire, original, key)
        if backup_path is not None:
            out["backup_path"] = str(backup_path)
        return out

    @staticmethod
    def _extract_embedded_html_bundle_meta(html_text: str) -> dict[str, Any] | None:
        marker = "window.__CAD2SIM_DATA__ = "
        pos = html_text.find(marker)
        if pos < 0:
            return None
        start = pos + len(marker)
        decoder = json.JSONDecoder()
        try:
            data, _ = decoder.raw_decode(html_text, start)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def migrate_legacy_deliverable(
        self,
        filename: str = "cad2sim_offline.html",
        *,
        cleanup_legacy: bool = False,
        conflict_policy: str = "reject",
    ) -> dict[str, Any]:
        """Explicitly verify and migrate a single legacy .cad2sim/out/*.html deliverable to project root."""
        self.delivery_target(filename)
        target = self.delivery_target(offline.FILENAME)
        legacy_path = self.out_dir / filename
        if legacy_path.is_symlink() or (legacy_path.exists() and legacy_path.resolve().parent != self.out_dir.resolve()):
            raise ValueError(f"旧交付路径非法: {filename}")

        kind: str
        run_id: str | None = None
        layout_digest: str | None = None
        model_revision: str | None = None
        source_key: str | None = None
        audit_status = "pass"

        if filename == "cad2sim_offline.html":
            kind = "html-bundle"
        elif filename == "kpi_report.html":
            kind = "report-html"
        elif m := _EXCHANGE_FILENAME_RE.fullmatch(filename):
            kind = "exchange"
            run_id, layout_digest = m.group(1), m.group(2)
        elif m := _OF3D_FILENAME_RE.fullmatch(filename):
            kind = "openflow3d-html"
            run_id = m.group(1)
        else:
            raise ValueError(f"仅支持迁移已知命名规则的正式交付物，不支持任意文件名: {filename}")

        key = offline.page_id({"kind": kind, "run_id": run_id})
        current = self.load_deliveries().get(target.name, {})
        page = current.get("pages", {}).get(key)
        if current.get("kind") == kind and offline.page_id(current) == key:
            page = current
        verified = (page and target.is_file()
                    and hashlib.sha256(target.read_bytes()).hexdigest() == current["sha256"])
        if not legacy_path.exists() or not legacy_path.is_file():
            if verified:
                return dict(migrated=False, already_current=True, filename=target.name,
                            path=str(target), sha256=current["sha256"], legacy_cleaned=False)
            return {
                "migrated": False,
                "already_current": False,
                "filename": filename,
                "reason": f"未在 .cad2sim/out/ 找到旧交付文件 {filename}",
                "legacy_path": str(legacy_path),
            }

        legacy_bytes = legacy_path.read_bytes()
        if not legacy_bytes:
            return {
                "migrated": False,
                "already_current": False,
                "filename": filename,
                "reason": "旧交付文件为空，已保留原件，请通过 deliver_run 重新导出",
                "legacy_path": str(legacy_path),
            }
        legacy_sha = hashlib.sha256(legacy_bytes).hexdigest()

        # Verify provenance and audit records before migrating
        if kind == "html-bundle":
            text = legacy_bytes.decode("utf-8", errors="replace")
            embedded = self._extract_embedded_html_bundle_meta(text)
            if not embedded or not isinstance(embedded.get("trace"), dict):
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": "旧 HTML 缺少有效内置运行数据，无法验证归属，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            proj_id = (embedded.get("project") or {}).get("id")
            if proj_id != self.root.name:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"旧 HTML 工程归属不符（内嵌 {proj_id!r} != 当前 {self.root.name!r}），已保留原件",
                    "legacy_path": str(legacy_path),
                }
            emb_trace = embedded["trace"]
            run_id = emb_trace.get("run_id")
            if not run_id:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": "旧 HTML 缺少 run_id，无法核验运行记录，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            try:
                saved_trace = self.load_run_trace(run_id)
            except ValueError as exc:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"历史运行记录核验失败（{exc}），已保留原件",
                    "legacy_path": str(legacy_path),
                }
            if not saved_trace:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"未找到对应的有效历史运行 {run_id}，已保留原件，建议重跑并重新导出",
                    "legacy_path": str(legacy_path),
                }
            audits = {a.get("plugin") for a in saved_trace.get("audits", []) if a.get("ok")}
            if not {"physics-validator", "conservation-guard", "verification-gate"} <= audits:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"运行 {run_id} 缺少必要审查记录，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            if emb_trace.get("kpis") != saved_trace.get("kpis"):
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"旧 HTML 内嵌 KPI 与历史运行 {run_id} 不一致，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            snapshot = saved_trace.get("snapshot")
            if snapshot:
                from cad2sim.core.design import process_mode
                from cad2sim.quality.geometry import check_run

                try:
                    if process_mode(snapshot["process"]) == "conveyor" or snapshot["process"].get("rules", {}).get("loading_fleet"):
                        from cad2sim.quality.audit import audit_trace

                        rep = audit_trace(saved_trace)
                        if rep["summary"]["overall_status"] != "pass":
                            return {
                                "migrated": False,
                                "already_current": False,
                                "filename": filename,
                                "reason": f"运行 {run_id} 独立审查未通过，已保留原件",
                                "legacy_path": str(legacy_path),
                            }
                    else:
                        check_run(saved_trace)
                except ValueError as exc:
                    return {
                        "migrated": False,
                        "already_current": False,
                        "filename": filename,
                        "reason": f"运行 {run_id} 几何/快照核验失败（{exc}），已保留原件",
                        "legacy_path": str(legacy_path),
                    }
            model_revision = saved_trace.get("model_revision")
        elif kind == "openflow3d-html":
            try:
                saved_trace = self.load_run_trace(run_id)
            except ValueError as exc:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"OpenFlow3D 运行记录核验失败（{exc}），已保留原件",
                    "legacy_path": str(legacy_path),
                }
            if not saved_trace or saved_trace.get("engine") != "engine-openflow3d":
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"未找到对应的 OpenFlow3D 有效运行 {run_id}，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            of_res = saved_trace.get("openflow3d_result") or {}
            if of_res.get("status") != "ok" or (of_res.get("openflow_check") or {}).get("status") not in ("pass", "warn"):
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"OpenFlow3D 运行 {run_id} 审查未通过，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            audit_status = of_res["openflow_check"]["status"]
            model_revision = saved_trace.get("model_revision")
        elif kind == "exchange":
            from cad2sim.core import model
            from cad2sim.quality.exchange import audit_exchange

            rec = self.read_json(self.record_path(self.runs_dir, run_id, ".exchange.json"))
            if not rec or rec.get("project") != self.root.name or run_id != "exchange-" + model.digest(rec)[:24]:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"未找到对应的有效换盘运行 {run_id}，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            aud = audit_exchange(rec["scenario"], rec["trace"])
            if aud["status"] != "pass":
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": f"换盘运行 {run_id} 审查未通过，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            source_key = rec.get("source")
        elif kind == "report-html":
            text = legacy_bytes.decode("utf-8", errors="replace")
            if "<title>CAD2Sim KPI Report</title>" not in text:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": "旧 kpi_report.html 不是可验证的 CAD2Sim KPI 报告，已保留原件",
                    "legacy_path": str(legacy_path),
                }
            runs = [r for r in self.list_runs() if r.get("status") == "ok"]
            if not runs:
                return {
                    "migrated": False,
                    "already_current": False,
                    "filename": filename,
                    "reason": "工程无有效运行记录可佐证 kpi_report.html，已保留原件，建议通过 deliver_run 重新导出",
                    "legacy_path": str(legacy_path),
                }
            run_id = runs[-1].get("run_id")
            model_revision = runs[-1].get("model_revision")

        from cad2sim.core import model

        source_key = source_key or model.source_key(self)

        already_same = bool(verified and page["sha256"] == legacy_sha)
        if not already_same:
            published = self.publish_html(
                legacy_path,
                kind,
                run_id=run_id,
                layout_digest=layout_digest,
                model_revision=model_revision,
                source_key=source_key,
                audit_status=audit_status,
                conflict_policy=conflict_policy,
                extra_meta={"migrated_from": str(legacy_path.relative_to(self.root).as_posix())},
            )
            if published["page_sha256"] != legacy_sha:
                raise RuntimeError("迁移后字节摘要核对失败")
        else:
            published = dict(path=str(target), sha256=current["sha256"], size_bytes=current["size_bytes"])

        cleaned = False
        if cleanup_legacy:
            with self.write_lock():
                record = self.load_deliveries()[target.name]
                restored = offline.unpack(target.read_bytes(), record)
                if (key in restored and restored[key][1] == legacy_bytes and legacy_path.is_file()
                        and legacy_path.resolve() == legacy_path and legacy_path.read_bytes() == legacy_bytes):
                    legacy_path.unlink()
                    cleaned = True

        return {
            "migrated": not already_same,
            "already_current": already_same,
            "filename": target.name,
            "path": published["path"],
            "sha256": published["sha256"],
            "page_sha256": legacy_sha,
            "size_bytes": published["size_bytes"],
            "run_id": run_id,
            "model_revision": model_revision,
            "legacy_path": str(legacy_path),
            "legacy_cleaned": cleaned,
        }
