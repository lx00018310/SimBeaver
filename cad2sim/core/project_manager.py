"""Multi-Project Manager for project-centric CAD2Sim workflows (create, list, upload, reset, compile)."""

from __future__ import annotations

import re
import shutil
import yaml
from cad2sim.core import model
from cad2sim.core.workspace import ProjectWorkspace
from pathlib import Path
from typing import Any

from cad2sim.pipeline import Cad2SimHub


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "-", name.strip()).strip("-").lower()
    return slug or "new-project"


class ProjectManager:
    """Manages multiple isolated CAD2Sim projects under a workspace root."""

    def __init__(self, projects_root: str | Path):
        self.root = Path(projects_root).resolve()

    def _proj_dir(self, project_id: str) -> Path:
        if (
            not project_id
            or Path(project_id).name != project_id
            or ":" in project_id
            or project_id.startswith(".")
        ):
            raise ValueError("项目编号无效")
        path = (self.root / project_id).resolve()
        if path.parent != self.root:
            raise ValueError("项目路径越界")
        return path

    def list_projects(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.root.is_dir():
            return items
        for p in sorted(self.root.iterdir()):
            if not (p / "cad2sim.yml").is_file() or p.name.startswith(".") or p.is_symlink():
                continue
            try:
                ws = ProjectWorkspace(self._proj_dir(p.name))
                manifest = ws.load_manifest()
                build = ws.read_ir("build") or {}
                current = build.get("key") == model.digest(["shipping-1", model.source_key(ws), model.saved_design(ws)])
                layout = ws.read_ir("layout") if current else None
                trace = ws.read_ir("result") if layout else None
                sources = manifest.get("sources", [])
                stations = (layout or {}).get("stations", [])
                items.append(
                    {
                        "id": p.name,
                        "name": manifest.get("name", p.name),
                        "preset": manifest.get("preset", ""),
                        "sources_count": len(sources),
                        "has_layout": layout is not None,
                        "has_trace": trace is not None,
                        "station_count": len(stations),
                        "status": "ready" if trace is not None else ("parsed" if layout is not None else "empty"),
                        "completion_pct": (trace or {}).get("kpis", {}).get("completion_pct"),
                    }
                )
            except (ValueError, TypeError, AttributeError, KeyError, OSError, yaml.YAMLError) as exc:
                items.append({"id": p.name, "name": p.name, "status": "error", "error": str(exc)})
        return items

    def create_project(
        self, name: str, project_id: str | None = None, preset: str = ""
    ) -> dict[str, Any]:
        if not name.strip() or (project_id is not None and not re.fullmatch(r"[a-zA-Z0-9_\-\u4e00-\u9fff]+", project_id)):
            raise ValueError("工程名称不能为空，编号仅允许中英文、数字、下划线和连字符")
        pid = project_id or _slugify(name)
        pdir = self._proj_dir(pid)
        if pdir.exists():
            raise ValueError("该项目名已存在，请使用新名称")
        hub = Cad2SimHub(pdir)
        hub.ws.ensure_dirs()
        manifest = hub.ws.load_manifest()
        manifest["name"] = name.strip() or pid
        manifest["preset"] = preset
        manifest["sources"] = manifest.get("sources", [])
        hub.ws.save_manifest(manifest)
        return {"id": pid, "name": manifest["name"], "path": str(pdir), "status": "empty"}

    def rename_project(self, project_id: str, new_name: str) -> dict[str, Any]:
        """Update display name without clearing persistent questions, requirements, or history."""
        hub = self.get_hub(project_id)
        with hub.ws.write_lock():
            manifest = hub.ws.load_manifest()
            manifest["name"] = new_name.strip() or project_id
            hub.ws.save_manifest(manifest)
        return {"ok": True, "id": project_id, "name": manifest["name"]}

    def reset_project(self, project_id: str, clear_sources: bool = False) -> dict[str, Any]:
        """Clear rebuildable IR, cache, and internal staging out_dir only.
        Never deletes project root, user files, published root HTML, confirmed history, runs, or experiments.
        """
        pdir = self._proj_dir(project_id)
        if not (pdir / "cad2sim.yml").exists():
            raise FileNotFoundError(f"Project not found: {project_id}")
        hub = Cad2SimHub(pdir)
        with hub.ws.write_lock():
            for d in (hub.ws.ir_dir, hub.ws.cache_dir, hub.ws.out_dir):
                if d.resolve() == hub.ws.root:
                    raise RuntimeError("拒绝清空工程根目录")
                if d.exists():
                    shutil.rmtree(d)
            if clear_sources:
                if hub.ws.sources_dir.exists():
                    shutil.rmtree(hub.ws.sources_dir)
                manifest = hub.ws.load_manifest()
                manifest["sources"] = []
                manifest.pop("design", None)
                manifest.pop("reviewed_source", None)
                (pdir / "design.json").unlink(missing_ok=True)
                hub.ws.save_manifest(manifest)
            hub.ws.ensure_dirs()
        return {"ok": True, "id": project_id, "cleared_sources": clear_sources, "status": "empty"}

    def upload_source(
        self,
        project_id: str,
        filename: str,
        content: bytes,
        plugin_id: str | None = None,
        role: str = "primary",
    ) -> dict[str, Any]:
        hub = self.get_hub(project_id)
        hub.ws.ensure_dirs()
        safe_name = Path(filename).name
        if not safe_name or ":" in safe_name or safe_name != filename or safe_name.startswith("."):
            raise ValueError("文件名无效")
        target = hub.ws.sources_dir / safe_name
        resolved_target = target.resolve()
        if resolved_target.parent != hub.ws.sources_dir.resolve():
            raise ValueError("资料路径越界")
        plug = hub.registry.detect_input_plugin(target)
        allowed_roles = ("primary", "diff_base", "reference") if plug == "doc-excel" else ("primary", "diff_base")
        if not plug or plugin_id not in (None, "auto", plug) or role not in allowed_roles:
            raise ValueError("不支持的资料类型、角色或插件")
        if target.is_symlink():
            raise ValueError("不能写入链接")

        with hub.ws.write_lock():
            import os
            from tempfile import NamedTemporaryFile
            manifest = hub.ws.load_manifest()
            if role == "diff_base" and any(
                entry["path"] == f"sources/{safe_name}" and entry.get("role") != role
                for entry in manifest.get("sources", [])
            ):
                raise ValueError("对比资料不得覆盖现有主资料，请使用不同文件名")
            # Preserve prior original snapshot when uploading duplicate filename
            if target.exists() and target.read_bytes() != content:
                import hashlib

                orig_dir = hub.ws.sources_dir / ".originals"
                if orig_dir.resolve() != orig_dir:
                    raise ValueError("原件目录不能通过链接重定向")
                orig_dir.mkdir(parents=True, exist_ok=True)
                old_bytes = target.read_bytes()
                old_hash = hashlib.sha256(old_bytes).hexdigest()[:8]
                backup = orig_dir / f"{target.stem}.{old_hash}{target.suffix}"
                if not backup.exists():
                    backup.write_bytes(old_bytes)

            with NamedTemporaryFile(dir=target.parent, delete=False) as staging:
                tmp = Path(staging.name)
            try:
                tmp.write_bytes(content)
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)

            if plug == "cad-dxf" and role == "primary":
                for s in manifest.get("sources", []):
                    if (
                        s.get("plugin") == "cad-dxf"
                        and s.get("role") == "primary"
                        and s.get("path") != f"sources/{safe_name}"
                    ):
                        s["role"] = "diff_base"
                hub.ws.save_manifest(manifest)

            if role == "diff_base":
                entry = hub.ws.register_source(f"sources/{safe_name}", plug, role=role)
                return {"ok": True, "file": safe_name, "size": len(content), "entry": entry}
            hub.ws.invalidate()
            manifest = hub.ws.load_manifest()
            manifest.pop("reviewed_source", None)
            if plug == "cad-dxf":
                manifest.pop("design", None)
            hub.ws.save_manifest(manifest)
            entry = hub.ws.register_source(f"sources/{safe_name}", plug, role=role)
        return {"ok": True, "file": safe_name, "size": len(content), "entry": entry}

    def compile_and_run(
        self,
        project_id: str,
        profile: str | None = None,
        strategy: str | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pdir = self._proj_dir(project_id)
        if not (pdir / "cad2sim.yml").exists():
            raise FileNotFoundError(f"Project not found: {project_id}")
        hub = Cad2SimHub(pdir)
        manifest = hub.ws.load_manifest()
        if not manifest.get("sources"):
            return {"ok": False, "error": "项目尚未导入任何资料（请先上传 CAD .dxf 或工艺/订单文件）"}

        if not hub.current() and hub.ws.read_ir("draft"):
            return {"ok": False, "error": "请先核对并确认当前草稿"}
        ingest_res = hub.ingest_all() if not hub.current() else None
        verify_res = hub.verify(profile, overrides)
        if not verify_res["ok"]:
            return {"ok": False, "error": verify_res["error"], "verify": verify_res}
        trace = hub.simulate(profile, strategy, overrides=overrides)
        return {
            "ok": True,
            "id": project_id,
            "ingest": ingest_res,
            "verify": verify_res,
            "kpis": trace.get("kpis", {}),
        }

    def get_hub(self, project_id: str) -> Cad2SimHub:
        pdir = self._proj_dir(project_id)
        if not (pdir / "cad2sim.yml").exists():
            raise FileNotFoundError(f"Project not found: {project_id}")
        return Cad2SimHub(pdir)
