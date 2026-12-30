---
name: cad2sim
description: 操作 SimBeaver（cad2sim）物流仿真工具包，在仓内 workspaces/ 下完成从资料导入、图纸核图、局部参数编辑、仿真运行到独立质量审查与单文件离线 HTML 交付的闭环工作流。
---

# SimBeaver Agent 操作技能

**有 CAD 的仿真默认执行[原尺寸、原位置 2.5D 规范](../../docs/standards/cad-25d.md)。** 完整入门、工作区红线与 89 个工具分类索引见 [`README.md`](../../README.md) 与自动生成的 [`docs/TOOLS.md`](../../docs/TOOLS.md)；复杂中文工艺条款、冻结实验与换盘路网契约见 [`docs/AI.md`](../../docs/AI.md)。

## 核心规则

1. **统一工作区**：所有工程均创建于本仓库 `workspaces/<project_id>/` 下（CLI `tool` / `mcp` 默认指向 `workspaces/`）；禁止直接手改 `.cad2sim/`、`design.json`、`cad2sim.yml`。
2. **先查上下文再动手**：先调用 `check_environment`、`get_context` 核对工具依赖、已登记资料、当前确认版本与未决问题。
3. **核图不猜设备**：用 `inspect_drawing` / `locate_labels` / `measure_geometry` / `query_region` 获取几何证据；歧义记录为 `add_question`，获用户答复后 `resolve_question`。
4. **局部改参走受约束变更**：已确认工程的修改必须走 `change_propose`（带 `base_revision`、`changes`、`allowed_changes`）→ 核对 `diff` → `confirm_change`；撤回走 `restore_revision`。
5. **独立审查门禁**：仿真完成后必须调用 `run_checks` / `audit_run` / `audit_exchange`；任何 `fail` 或 `unverified` 禁止宣布正式结论。
6. **工程根目录单文件离线 HTML 交付与浅色视觉工具门禁**：所有正式 HTML 均使用 `<project_root>/cad2sim_offline.html` 作为唯一入口。原生仿真调用 `deliver_run(output_format="html-bundle", run_id=...)` 更新主仿真；定制、重构或汇总优化结论页必须调用统一工具 **`compose_report_html`**（程序化锁死黑字浅底、**仅允许绿色强调与红色警示两种颜色**、全页纵向滚动、独立圆角矩形板块框与统一标题层级；涉及 CAD 图纸与建模图形的 `<svg>` / `<canvas>` / `.cad-figure` / `data-cad-visual="true"` 区域自动豁免配色限制，以图纸最佳清晰度为准），并用 **`check_html_ui`** 复核通过（详见 [`docs/standards/ui-readability.md`](../../docs/standards/ui-readability.md)）；实验对比调用 `deliver_experiment(experiment_id=...)` 更新对比页，候选回放调用 `deliver_candidate` 增加页面；单车换盘调用 `export_exchange(run_id=..., layout=...)` 更新换盘页。新增页面不得丢失其他已验证页面；存量已登记交付通过 `migrate_deliverables(consolidate_root=true)` 合并，保留手工文件及历史资料；交付前尽可能运行 `scripts/check_offline.py` 与对应 2.5D 几何核验脚本（`check_native_view.py` / `check_compare_view.py`）。

## 关键接续要点

- **瓶颈诊断与多方案分层寻优**：先用 `diagnose_run` 只读剖析现有运行瓶颈 → `create_experiment` 冻结版本与快照 → `optimize_experiment` / `compare_experiment` 先在 Layer A 固定资源对比六维调度策略，获准后再在 Layer B 探测资源边界与 Pareto 集 → `deliver_experiment` 发布对比页 → 人工决策后走 `propose_adoption` → `confirm_change` → 正式仿真核对 → `deliver_run`；复核走 `reproduce_candidate`，撤回走 `restore_revision`。

- **多轮工艺编译**：有向输送先 `parse_sources` → `plan_routes`（逐交点给 `join`/`separate`）→ `compile_process`；续编带 `base_revision` 与 `resolutions`，仅用户明确排除的条件记作 `exclude_reason`。
- **多轮局部修改**：每轮 `change_propose` 使用新 `request_id` 与同一确认版 `base_revision`，接上前稿带 `parent_draft_id`；跨会话通过 `get_context.change_drafts` 接续。
- **只读异常排查**：`list_runs` → `run_checks` / `audit_run` → `get_events` / `trace_load` / `explain_wait` / `inspect_issue`，无需重跑仿真。
- **单车换盘隔离**：使用 `simulate_exchange` → `audit_exchange` → `export_exchange`，通过 `get_context.exchange_runs` 追踪，不污染箱级 `design.json`。
- **可复用能力与配方**：优先通过 `list_capabilities`、`list_recipes`、`run_recipe` 复用通用能力；工程私有配方走 `extract_recipe` → `save_recipe` → `review_recipe`，禁止自动发布。
