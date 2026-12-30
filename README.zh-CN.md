<div align="center">

<img src="docs/assets/simbeaver-icon.png" width="136" height="136" alt="SimBeaver 标志" />

<h1>SimBeaver</h1>

<h3>CAD-to-Simulation AI · 你的 CAD 图纸。真实物理约束。任意 AI Agent。</h3>

<p>
  <strong>把真实的 DWG/DXF 工厂布局图、工艺说明与订单表交给 Claude Code、Codex、Gemini 或任意 MCP Agent。</strong><br/>
  SimBeaver 自动完成 1:1 毫米级离散事件仿真与独立质量审查，<br/>
  最终交付单个自包含离线 HTML 报告，双击浏览器即可查看全部结果。
</p>

<p>
  <img src="docs/assets/badges.svg" alt="SimBeaver v0.1.0 · Python 3.10+ · Node 20+ · 89 MCP Tools · MIT · Windows / macOS / Linux · CLI + stdio MCP" />
</p>

<p>
  <a href="#快速开始">快速开始</a> ·
  <a href="#工作原理">工作原理</a> ·
  <a href="docs/TOOLS.md">89 个工具</a> ·
  <a href="docs/ARCHITECTURE.md">架构说明</a> ·
  <a href="docs/PROGRESS.md">演进记录</a> ·
  <a href="skills/cad2sim/SKILL.md">Agent Skill</a> ·
  <a href="README.md">English</a> ·
  <strong>简体中文</strong>
</p>

</div>

---

## 什么是 SimBeaver？

**SimBeaver**（底层 Python 包与命令行：`cad2sim` / `simbeaver`）是一个开源、本地优先、**面向 AI Agent 设计的 CAD 物流离散事件仿真（DES）工具包**，适用于厂内物流、智能仓储、拆码垛、连续输送分流与 AGV/AMR 车队效率仿真。

不同于传统需要手工拖拽建模的桌面仿真软件，SimBeaver 通过 **CLI** 与 **stdio MCP** 直接赋能你的 AI Agent：AI 读取真实 AutoCAD **DWG/DXF** 图纸、Excel 订单/SKU 表与工艺文档，与你核对毫米级几何与工艺规则后，驱动双引擎（原生 DES / `openflow3d@1.0.0`）执行确定性仿真，运行独立于引擎自报的 **Q01–Q09 质量审查**，并交付**单个自包含全结果离线 HTML**（`cad2sim_offline.html`）。

## 核心特性

- **1:1 毫米级原图几何还原** — 工位、输送段与 AGV 路网严格锚定原始 DWG/DXF 毫米坐标，支持原图线稿叠加、俯视核图切换与待核路径虚线标识（投影误差门禁 `<= 0.1 px`），禁止手绘重排。
- **为 AI Agent 而生（CLI + stdio MCP）** — 89 个带严格 JSON Schema 契约的统一工具，按 11 大功能域组织；支持按需检索、受约束局部改参（`change_propose` → `confirm_change`）、冻结实验诊断与分层多目标自动寻优（`diagnose_run`、`create_experiment`、`optimize_experiment`、`compare_experiment`）与版本回退。无常驻 Web 后台，无内置反向 LLM 调用。
- **独立质量审查与防幻觉门禁** — 引擎跑通不代表业务正确。独立检查器（**Q01–Q09**）逐项审计物料守恒、空间净距、资源互斥、必经工序顺序、返工上限与订单尾托闭合；缺少证据一律返回 `unverified`，任何异常直接阻断交付。
- **单文件全结果离线 HTML** — 双击即可在断网环境下查看 2.5D/俯视核图回放、KPI 卡片、设备利用率条、班次/批次与多工况对比、独立审查与几何核验结果、可搜索折叠订单明细以及完整参数来源。
- **严格工作区与客户数据隔离** — 全部实际业务工程统一存放于本地 `workspaces/<project_id>/`（受 `.gitignore` 严格忽略），与通用工具包源码彻底隔离。

## 工作原理

```text
DWG/DXF 图纸 + Excel 订单表 + 工艺说明
        │
        ▼  1. 资料导入与核图（import_source / parse_sources / inspect_drawing / measure_geometry）
  毫米级 CAD 证据 + 可审阅草稿 IR + 待确认问题清单
        │
        ▼  2. 人工确认与版本冻结（propose_design / compile_process → confirm_design）
  已确认正式模型版本（design.json）
        │
        ▼  3. 确定性离散事件仿真（run_simulation / compare_profiles / simulate_exchange）
  原生 DES / OpenFlow3D 1.0.0 运行轨迹与统一事件流
        │
        ▼  4. 独立质量与几何审查（verify_project / run_checks / audit_run）
  Q01–Q09 审查实证 + 几何绑定核验报告
        │
        ▼  5. 单文件离线交付（deliver_run html-bundle / export_exchange）
  workspaces/<project_id>/cad2sim_offline.html（2.5D/俯视回放 + KPI + 审查 + 订单明细）
```

## 快速开始

### 1. 安装依赖（Python 3.10+，DWG/OpenFlow3D 需 Node.js 20+）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .

# 如需解析二进制 DWG 或使用 OpenFlow3D 1.0.0 引擎：
npm.cmd ci --ignore-scripts
```

### 2. 环境诊断与工具发现

```powershell
# 检查 Python / Node / DWG 解码器 / OpenFlow3D 就绪状态
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli doctor

# 按 11 大功能域列出全部 89 个工具
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool list

# 按中文或英文关键词搜索工具
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool find "核图"

# 查看单个工具的完整 JSON Schema 契约
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool describe deliver_run

# 调用任意工具（默认工作区为仓内 workspaces/，可用 --dir 或 CAD2SIM_WORKSPACE_DIR 覆盖）
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool call list_projects --args '{}'
```

### 3. 接入 stdio MCP（Claude Desktop / Claude Code / Codex / Cursor）

将 `<repo-root>` 替换为本仓库绝对路径（默认自动指向仓内 `workspaces/`）：

```json
{
  "mcpServers": {
    "simbeaver": {
      "command": "<repo-root>/.venv/Scripts/python.exe",
      "args": ["-B", "-X", "utf8", "-m", "cad2sim.cli", "mcp"]
    }
  }
}
```

## AI Agent 硬性规则

1. **工作区位置**：所有项目必须创建和操作于本仓库 `workspaces/<project_id>/` 下；严禁在仓库根目录建工程，严禁改写 `cad2sim/` 通用层来硬编码具体工厂数据。
2. **状态唯一入口**：禁止直接手改 `.cad2sim/`、`design.json`、`cad2sim.yml`；所有状态读写必须走 Tool 调用。
3. **几何规范**：有 CAD 的仿真强制执行 [`docs/standards/cad-25d.md`](docs/standards/cad-25d.md)（原尺寸、原位置 2.5D，禁止手绘重排或等距代替真实间距）。
4. **独立审查门禁**：引擎运行通过不代表业务正确；必须调用 `run_checks` / `audit_run` / `audit_exchange`，任何 `fail` 或 `unverified` 禁止宣布正式产能或交付结论。
5. **唯一最终交付物**：统一输出单个自包含全结果离线 HTML（原生仿真调用 `deliver_run(output_format="html-bundle", run_id=...)`；单车换盘调用 `export_exchange(...)`）。

## 89 个工具功能索引（11 大功能域）

工程独立版本管理需要 Git 和 Git LFS。使用 `project_init` 初始化独立仓库，详见[操作说明](docs/AI.md#本地工程版本)。

完整参数契约与必填字段请查阅自动生成的权威索引 [`docs/TOOLS.md`](docs/TOOLS.md)。

| 编号 | 功能域 | 包含工具（共 89 个） | 核心用途 |
|---:|---|---|---|
| **1** | **环境诊断与工具发现（6）** | `check_environment`, `find_tools`, `describe_tool`, `list_plugins`, `engine_capabilities`, `list_checks` | 探测运行依赖、检索工具契约、查询引擎与审查能力边界 |
| **2** | **工作区与工程生命周期（11）** | `list_projects`, `create_project`, `get_context`, `list_runs`, `project_init`, `project_status`, `project_commit`, `project_history`, `project_diff`, `project_tag`, `project_restore` | 管理 `workspaces/` 内工程、读取上下文与历史运行 |
| **3** | **资料导入与文档解析（4）** | `import_source`, `register_source`, `parse_sources`, `read_document` | 导入 CAD/表格/文档、读取 PPTX/XLSX/MD 正文并生成初稿 |
| **4** | **图纸核图、空间测量与差异对比（7）** | `inspect_drawing`, `inspect_entities`, `locate_labels`, `query_region`, `measure_geometry`, `diff_layouts`, `diff_cad` | 编号核图、查图元坐标、定位标注、量距与两版图纸差异对比 |
| **5** | **业务台账、角色与规则核验（6）** | `upsert_requirement`, `list_requirements`, `add_question`, `resolve_question`, `resolve_roles`, `validate_rework_rule` | 持久化业务需求与待答问题、映射设备角色、核验返工规则 |
| **6** | **工艺编译、路由建模与设计确认（8）** | `plan_routes`, `compile_process`, `propose_design`, `confirm_design`, `compile_scenario`, `list_process_templates`, `describe_process_template`, `apply_process_template` | 切分路由、编译中文工艺条款、提交草稿并确认正式版本 |
| **7** | **受约束局部修改与版本回退（3）** | `change_propose`, `confirm_change`, `restore_revision` | 按对象 ID 与 `allowed_changes` 安全局部改参/改规则/换策略，支持无损回退历史版本 |
| **8** | **仿真执行、工况对比与单车换盘（3）** | `run_simulation`, `compare_profiles`, `simulate_exchange` | 执行原生/OpenFlow3D 仿真、多工况对比与单车多线换盘测算 |
| **9** | **独立质量审查、事件追踪与根因分析（9）** | `verify_project`, `run_checks`, `audit_run`, `audit_exchange`, `diagnose_run`, `get_events`, `trace_load`, `explain_wait`, `inspect_issue` | 独立质量门禁审查、区间并集诊断与产能下限核算、事件流追踪与异常根因定位 |
| **10** | **冻结实验管理与多方案自动寻优（18）** | `list_strategies`, `validate_strategy`, `create_strategy_extension`, `create_experiment`, `propose_candidates`, `run_experiment`, `optimize_experiment`, `compare_experiment`, `deliver_experiment`, `deliver_candidate`, `propose_adoption`, `verify_adopted_run`, `reproduce_candidate`, `experiment_status`, `pause_experiment`, `resume_experiment`, `archive_experiment`, `distill_strategy` | 冻结快照隔离实验、六维可插拔调度策略、A/B 分层自动寻优与 Pareto 选集、根目录对比回放、采纳草稿、复现清单与脱敏能力卡提炼 |
| **11** | **结果交付与可复用能力/配方（14）** | `deliver_run`, `compose_report_html`, `check_html_ui`, `export_project`, `export_exchange`, `migrate_deliverables`, `list_capabilities`, `list_recipes`, `run_recipe`, `extract_recipe`, `project_recipes`, `save_recipe`, `review_recipe`, `disable_recipe` | 原子更新根目录唯一 `cad2sim_offline.html` 的各页面、验证合并旧工程交付及管理声明式组合配方 |

## 五类端到端 AI 执行剧本

1. **输送 / 分流 / 多工序仿真** — `check_environment` → `create_project` → `import_source` → `parse_sources` → `inspect_drawing` → `plan_routes` → `compile_process` → `confirm_design` → `run_simulation` → `audit_run` & `run_checks` → `deliver_run(output_format="html-bundle")`。
2. **拆垛 / 码垛 / AGV / 双线调度仿真** — `create_project` → `import_source`（CAD + 订单 XLSX + 工艺说明）→ `read_document` → `inspect_drawing` / `measure_geometry` → `propose_design` → `confirm_design` → `verify_project` → `run_simulation` / `compare_profiles` → `run_checks` → `deliver_run(output_format="html-bundle")`。
3. **单车多线换盘与充电续航研究** — `import_source` → `parse_sources` → `locate_labels` → `simulate_exchange` → `audit_exchange(details=true)` → `export_exchange`。
4. **已确认工程受约束局部改参、验证与撤回** — `get_context` → `change_propose(allowed_changes=[...])` → `confirm_change` → `run_simulation` → `run_checks`（如需撤回调用 `restore_revision`）。
5. **只读排查既有 `run_id` 异常根因（不重跑仿真）** — `list_runs` → `run_checks` / `audit_run` → `get_events` + `trace_load` + `explain_wait` + `inspect_issue`。

## 交付前离线 HTML 核验命令

```powershell
# 通用离线交互与零外链探针
.\.venv\Scripts\python.exe -B -X utf8 scripts/check_offline.py "<html路径>"

# 原生 2.5D 几何像素核验（俯视等比、待核虚线、底座中心、投影误差 <= 0.1px）
.\.venv\Scripts\python.exe -B -X utf8 cad2sim/quality/check_native_view.py "<html路径>"

# 多方案对比页离线 2.5D 回放与时间跳转一致性核验
.\.venv\Scripts\python.exe -B -X utf8 cad2sim/quality/check_compare_view.py "<cad2sim_offline.html路径>"

# 单车换盘 2.5D 几何核验
.\.venv\Scripts\python.exe -B -X utf8 cad2sim/quality/check_exchange_view.py "<html路径>"
```

## 文档与规范索引

- 权威工具契约总表（自动生成）：[`docs/TOOLS.md`](docs/TOOLS.md)
- 系统架构与模块边界：[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- 演进历程与里程碑：[`docs/PROGRESS.md`](docs/PROGRESS.md)
- 深度工艺条款与换盘路网参考：[`docs/AI.md`](docs/AI.md)
- Agent Skill 触发指南：[`skills/cad2sim/SKILL.md`](skills/cad2sim/SKILL.md)
- 工程规范：[`cad-25d.md`](docs/standards/cad-25d.md) · [`tools.md`](docs/standards/tools.md) · [`plugins.md`](docs/standards/plugins.md) · [`quality.md`](docs/standards/quality.md) · [`reuse.md`](docs/standards/reuse.md)

## 常见问题（FAQ）

**SimBeaver 和 FlexSim、Plant Simulation 等传统仿真软件有什么区别？**
传统离散事件仿真软件依赖人工 GUI 拖拽建模与商业授权；SimBeaver 是专为 AI Agent 设计的无头本地工具包，通过 CLI/MCP 直接读取真实 DWG/DXF 图纸与业务表格，完成可复核的 2.5D/3D 仿真并输出单文件离线 HTML。

**是否需要启动 Web 后台或配置云端大模型 API？**
不需要。SimBeaver 100% 本地运行，无常驻 Web 后台、无内置反向 LLM 调用，直接由你正在使用的 AI Agent（Claude、Codex、Gemini 等）驱动全部工具。

**支持直接读取二进制 AutoCAD `.dwg` 图纸吗？**
支持。`.dxf` 由 Python 原生解析（`ezdxf`），二进制 `.dwg` 通过本地 Node.js（`@mlightcad/libredwg-web`）离线解码。

**如何避免 AI 在工厂仿真中“拍脑袋”或产生幻觉？**
所有参数与布局必须经草稿确认（`confirm_design`）、确定性内核仿真以及独立于引擎自报的 Q01–Q09 质量审查和几何核验；证据不足直接返回 `unverified`，审查不通过禁止宣布正式产能或交付结论。

## 许可证

MIT — 详见 [`pyproject.toml`](pyproject.toml)。
