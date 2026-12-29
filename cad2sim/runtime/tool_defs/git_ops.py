"""Tool definitions for local project Git operations."""

from __future__ import annotations

from cad2sim.runtime.tool_defs._common import ok_response


class GitOpsHandlersMixin:
    pass


def register(catalog) -> None:
    def local_git(action, args, ctx):
        pm = ctx.get("pm")
        target = None
        if action == "restore":
            if not pm or ctx.get("hub") or ctx.get("project_id"):
                raise ValueError("恢复工程需在工作区下运行")
            target = pm._proj_dir(args["new_project_id"])
        if action == "init" and args.get("name"):
            if not pm or ctx.get("hub") or ctx.get("project_id"):
                raise ValueError("新建工程需在工作区下运行")
            args = dict(args, project_id=pm.create_project(args["name"], args.get("project_id"))["id"])
        hub = catalog._resolve_hub(args, ctx)
        data = hub.ws.project_git(action, args, target)
        data.setdefault("project_id", hub.ws.root.name)
        return ok_response("工程版本操作完成", data)

    for action, title, fields in (
        ("init", "初始化本地独立仓库，指定 name 时新建工程", ()),
        ("status", "查看工程修改、当前提交号与标签", ()),
        ("commit", "提交全部未忽略文件，base_head 取自状态，首次为空字符串", ("base_head", "message")),
        ("history", "查看最近五十次工程提交", ()),
        ("diff", "按提交号或标签对比两个版本的文件和配置", ("before", "after")),
        ("tag", "为已提交且无修改的工程打标签", ("base_head", "tag")),
        ("restore", "从提交号或标签恢复到新的同级工程，保留原工程", ("ref", "new_project_id")),
    ):
        props = {k: {"type": "string", "minLength": int(k != "base_head")} for k in ("project_id", *fields)}
        if action == "init":
            props["name"] = {"type": "string", "minLength": 1}
        if action == "tag":
            props["tag"]["pattern"] = "^[a-zA-Z0-9][a-zA-Z0-9._-]*$"
        catalog.register(
            dict(
                tool_id="project_" + action,
                provider="cad2sim.core",
                version="1.0.0",
                kind="standard",
                title_zh=title,
                description_zh=title,
                scope="workspace" if action in ("init", "restore") else "project",
                side_effect="read_only" if action in ("status", "history", "diff") else "confirm_revision",
                input_schema=dict(type="object", properties=props, required=list(fields), additionalProperties=False),
                output_schema={"type": "object"},
            ),
            lambda args, ctx, action=action: local_git(action, args, ctx),
        )
