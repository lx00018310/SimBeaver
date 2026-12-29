# CAD2Sim 架构设计与模块边界

## 1. 模块分层与调用关系

```text
用户 / 外部 AI Agent
  ├── stdio MCP (cad2sim/plugins/outputs/mcp_server.py)
  ├── CLI (cad2sim/cli.py: doctor / tool / mcp)
  └── 离线单文件全结果 HTML (cad2sim/gui/static/viewer_25d.html & exchange.html)
        │
        ▼
统一工具目录与调用层 (cad2sim/runtime/tools.py + registry.py)
  ├── 标准工具 (86 个统一工具 · 11 大功能域索引，由 scripts/gen_tools_doc.py 生成)
  ├── 插件工具 (输入解码 / 六维调度策略 / 引擎适配器 / 输出插件)
  ├── 声明式组合配方 (cad2sim/recipes/*.json)
  └── 独立质量审查与实验诊断 (cad2sim/quality/)
        │
        ▼
工程服务与版本管理 (core/project_manager.py, core/workspace.py, core/changes.py, core/experiments.py, core/model.py)
  ├── 仓内统一工作区 (workspaces/<project_id>/，Git 忽略)
  ├── 资料与图纸证据 (sources/, .cad2sim/ir/)
  ├── 确认模型与变更台账 (design.json, .cad2sim/history/revisions/, .cad2sim/history/requirements.json)
  ├── 冻结实验与寻优账本 (.cad2sim/experiments/<exp_id>/{spec,snapshots,candidates,checkpoints,comparison,reproduction})
  └── 运行索引与根目录交付 (.cad2sim/runs/, 根目录 cad2sim_offline.html / cad2sim_compare.html / kpi_report.html)
        │
        ▼
仿真引擎适配边界 (plugins/engines/)
  ├── 内置原生引擎 (kernel/engine.py — 连续输送、单线、双线配零、单车换盘)
  └── OpenFlow3D 适配器 (锁定 1.0.0，通过受控 Node 子进程调用公开 API/CLI)
```

## 2. 关键模块职责

| 模块 | 职责与约束 |
|---|---|
| `cad2sim/cli.py` | 主入口为 `doctor`、`tool (list\|find\|describe\|call)`、`mcp`；默认工作区按 `--dir` > `CAD2SIM_WORKSPACE_DIR` > 仓内 `workspaces/` 解析；只读元信息命令不创建目录 |
| `cad2sim/plugins/outputs/mcp_server.py` | 面向外部 AI Agent 的 stdio JSON-RPC MCP 服务，从 `ToolCatalog` 动态生成全部工具清单并复用同一校验路径 |
| `cad2sim/runtime/tools.py` + `cad2sim/runtime/tool_defs/` | 按功能域注册并汇总为唯一权威工具目录（86 个工具 · 11 大功能域），提供 `TOOL_CATEGORIES` 与 `list_tools_grouped()` / `generate_tools_markdown()` |
| `cad2sim/core/experiments.py` & `kernel/optimization.py` | 冻结实验快照隔离、串并行账本恢复、确定性分层自动寻优（Layer A / B）、多目标 Pareto 选集与采纳/复现/归档服务 |
| `cad2sim/core/changes.py` & `model.py` | 拆分只读解析、需求台账与受约束对象级变更（含参数、工序、规则、策略与历史版本无损撤回） |
| `cad2sim/pipeline.py` | 编排纯函数 `evaluate_bundle`、校验、仿真、独立审计与原子交付；`deliver()` 强制绑定有效 `run_id`，默认拒绝隐式重算 |
| `cad2sim/gui/` | 纯离线单文件 HTML 渲染资产目录（`viewer_25d.html`、`compare_25d.html`、`generic_25d.js`、`exchange.py`、`exchange.html`），无常驻 HTTP 服务 |
| `cad2sim/plugins/outputs/html_bundle.py` & `compare_html.py` | 将单次运行与多方案实验对比/回放分别注入工程根目录 `cad2sim_offline.html` 与 `cad2sim_compare.html` |

## 3. 参数优先级与工程演化规则

1. **参数覆盖优先级**（由低到高）：登记资料 → 确认设计 (`design.json`) → 命名工况 (`profiles/<name>.yml`) → 单次试算覆盖 (`overrides`)。单次试算不得污染基准。
2. **版本与历史隔离**：原始资料只读登记；确认版本快照持久化在 `.cad2sim/history/revisions/`；运行轨迹持久化在 `.cad2sim/runs/`；临时核验页等可重建缓存归口于 `.cad2sim/cache/`，`.cad2sim/out/` 保留为内部暂存与非 HTML 结构化产物（如 `playback_payload.json`）；正式离线 HTML 统一通过原子发布入口写入工程根目录，并在 `.cad2sim/history/deliveries.json` 登记摘要与归属。
3. **非目标边界**：不内置常驻 Web 建模工作台、不内置反向调用大模型 HTTP 客户端、不打包独立 Windows ZIP 软件发行包；全部建模决策与分析均由外部 AI Agent 组合调用 CAD2Sim Tools 完成。
