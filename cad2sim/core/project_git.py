"""Local project repositories. Never discover or mutate the enclosing tool repository."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

from cad2sim import __version__

IGNORE = """# CAD2Sim local workspace
/.cad2sim/*
!/.cad2sim/history/
!/.cad2sim/out/
/.cad2sim/out/*
!/.cad2sim/out/*.html
__pycache__/
*.py[cod]
.venv/
node_modules/
*.log
*.tmp
~$*
.env*
*.pem
*.key
*.pfx
*.p12
credentials.*
secrets.*
id_rsa*
id_ed25519*
"""
ATTR = "* -text\n" + "".join(
    f"*.{ext} filter=lfs diff=lfs merge=lfs -text\n"
    for ext in ("dwg", "dxf", "pdf", "xlsx", "xls", "html", "zip", "png")
)


def git(root, *args, optional=False):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(root), *args],
        check=False,
        env=env,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    if result.returncode:
        if optional:
            return ""
        raise ValueError(result.stderr.strip() or "Git 操作失败")
    return result.stdout.rstrip("\n")


def version():
    root = Path(__file__).resolve().parents[2]
    commit = None
    dirty = None
    if (root / ".git").exists():
        commit = git(root, "rev-parse", "HEAD")
        dirty = bool(
            git(root, "status", "--porcelain", "--", "cad2sim", "pyproject.toml")
        )
    h = hashlib.sha256()
    for p in sorted((root / "cad2sim").rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            h.update(p.relative_to(root).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).digest())
    installed = {d.name.lower() for d in metadata.distributions() if d.name}
    return {
        "tool": "CAD2Sim",
        "version": __version__,
        "commit": commit,
        "dirty": dirty,
        "package_sha256": h.hexdigest(),
        "python": sys.version.split()[0],
        "dependencies": {
            p: metadata.version(p)
            for p in ("jsonschema", "openpyxl", "PyYAML", "ezdxf", "pydantic")
            if p.lower() in installed
        },
        "schema_version": "1.0",
    }


def revision(root, ref):
    if not re.fullmatch(r"[\w][\w.-]*", ref):
        raise ValueError("仅允许提交号或简单标签")
    return git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")


def restore(root, target, sha):
    if target.exists() or target.parent != root.parent:
        raise ValueError("恢复必须使用新的同级工程编号")
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".restore-") as tmp:
        dest = Path(tmp) / "copy"
        git(
            root,
            "clone",
            "--local",
            "--no-hardlinks",
            "--no-checkout",
            "--",
            str(root),
            str(dest),
        )
        git(dest, "remote", "remove", "origin")
        git(dest, "lfs", "install", "--local")
        objects = root / ".git/lfs/objects"
        if objects.exists():
            shutil.copytree(objects, dest / ".git/lfs/objects", dirs_exist_ok=True)
        git(dest, "switch", "-C", "main", sha)
        git(dest, "lfs", "fsck")
        if not (dest / "cad2sim.yml").is_file() or git(dest, "status", "--porcelain"):
            raise ValueError("工程恢复不完整")
        from cad2sim.pipeline import Cad2SimHub
        from cad2sim.core import model

        restored = Cad2SimHub(dest)
        if model.reviewed(restored.ws):
            restored.ingest_all()
        dest.rename(target)
    return {"project_id": target.name, "head": sha}


def execute(ws, action, args, target=None):
    root = ws.root
    repo = root / ".git"
    if not ws.manifest_path.is_file() or root == Path(__file__).resolve().parents[2]:
        raise ValueError("只能管理独立的 CAD2Sim 工程")
    for path in (
        repo,
        root / ".gitignore",
        root / ".gitattributes",
        root / "cad2sim.lock.json",
    ):
        if path.resolve() != path:
            raise ValueError("版本文件不能使用链接")
    if action == "init" and not repo.exists():
        git(root, "lfs", "version")
        if any((root / name).exists() for name in (".gitignore", ".gitattributes")):
            raise ValueError("已有 Git 规则，需先核对，禁止覆盖")
        git(root, "init", "-b", "main")
        (root / ".gitignore").write_text(IGNORE, encoding="utf8")
        (root / ".gitattributes").write_text(ATTR, encoding="utf8")
        git(root, "lfs", "install", "--local")
    if (
        not repo.is_dir()
        or Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root
    ):
        raise ValueError("未找到独立工程仓库，请先 project_init")
    head = git(root, "rev-parse", "--verify", "HEAD", optional=True)
    if action in ("init", "status"):
        return {
            "head": head,
            "changes": git(root, "status", "--porcelain", "-uall").splitlines(),
            "tags": git(root, "tag", "--list").splitlines(),
        }
    if action == "history":
        rows = git(root, "log", "-51", "--format=%H %cI %D %s").splitlines() if head else []
        return {"history": rows[:50], "truncated": len(rows) > 50}
    if action == "diff":
        refs = [revision(root, args[k]) for k in ("before", "after")]
        return {
            "files": git(root, "diff", "--name-status", *refs, "--").splitlines(),
            "config": (config := git(
                root,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                *refs,
                "--",
                "design.json",
                "cad2sim.yml",
                "profiles",
                "cad2sim.lock.json",
                ".cad2sim/history/questions.json",
                ".cad2sim/history/requirements.json",
            ))[:32000],
            "truncated": len(config) > 32000,
        }
    if action == "restore":
        return restore(root, target, revision(root, args["ref"]))
    if args["base_head"] != head:
        raise ValueError("工程 HEAD 已变化，请重新查询 project_status")
    if action == "tag":
        if not head or git(root, "status", "--porcelain"):
            raise ValueError("请先提交工程修改")
        git(root, "tag", "--", args["tag"], head)
        return {"head": head, "tag": args["tag"]}
    if action != "commit" or not args["message"].strip():
        raise ValueError("需要提交说明")
    if git(root, "diff", "--cached", "--name-only"):
        raise ValueError("已有暂存内容，请先处理")
    git(root, "lfs", "version")
    ignore = (root / ".gitignore").read_text("utf8")
    if (
        not ignore.startswith(IGNORE)
        or any(rule.startswith("!") for rule in ignore[len(IGNORE) :].splitlines())
        or (root / ".gitattributes").read_text("utf8") != ATTR
    ):
        raise ValueError("工程忽略规则异常")
    lock = root / "cad2sim.lock.json"
    previous = lock.read_bytes() if lock.is_file() else None
    ws.write_json(lock, version())
    try:
        git(root, "add", "-A", "--", ".")
        git(root, "commit", "-m", args["message"])
    except (ValueError, OSError):
        if previous is None:
            lock.unlink(missing_ok=True)
        else:
            ws._atomic_delivery(lock, previous)
        git(root, "reset", "--", ".")
        raise
    return {"head": revision(root, "HEAD")}
