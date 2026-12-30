# SimBeaver 工具目录（由已注册元数据自动生成）

> 本文件由 `cad2sim/runtime/tools.py` 与 `scripts/gen_tools_doc.py` 自动生成（共 **89** 个已注册工具，按 **11** 大功能域归类），禁止手抄第二套参数定义。

## 快速导航

| 编号 | 功能域 | 工具数 | AI 选用指引 |
|---|---|---|---|
| 1 | **环境诊断与工具发现** | 6 | 开始任务前先用 check_environment 确认 Python/Node/DWG/OpenFlow3D 就绪，再按需用 find_tools/describe_tool 查契约。 |
| 2 | **工作区与工程生命周期** | 11 | 所有工程均在仓内 workspaces/<project_id>/ 下管理；继续既有工程前先调 get_context 了解版本、待答问题与历史运行。 |
| 3 | **资料导入与文档解析** | 4 | 优先用 import_source（传 base64 内容）或先复制文件到 sources/ 再调 register_source；需要提取 PPTX/MD/XLSX 正文时用 read_document。 |
| 4 | **图纸核图、空间测量与差异对比** | 7 | 涉及 CAD 图纸时先用 inspect_drawing / locate_labels 核图与定位，按需用 inspect_entities / query_region / measure_geometry 查坐标和距离。 |
| 5 | **业务台账、角色与规则核验** | 6 | 用 upsert_requirement / add_question / resolve_question 持久化需求与用户答复；未解决的待答问题会阻断正式仿真。 |
| 6 | **工艺编译、路由建模与设计确认** | 8 | 新工程冷启动可先用 list_process_templates / describe_process_template / apply_process_template 挂载工艺模板并生成必问清单，再按 plan_routes → compile_process（或 propose_design）→ confirm_design 推进；compile_scenario 用于核验引擎编译映射。 |
| 7 | **受约束局部修改与版本回退** | 3 | 已确认工程的局部调参优先走 change_propose → confirm_change，避免整块覆盖；需要撤回时调 restore_revision。 |
| 8 | **仿真执行、工况对比与单车换盘** | 3 | 箱级/输送/拆码垛仿真调 run_simulation 与 compare_profiles；托盘级单车多线换盘与充电续航研究调 simulate_exchange。 |
| 9 | **独立质量审查、事件追踪与根因分析** | 9 | 引擎跑通不等于业务正确：必须调 run_checks / audit_run / audit_exchange 审查，排查异常时只读调用 diagnose_run / get_events / trace_load / explain_wait / inspect_issue。 |
| 10 | **冻结实验管理与多方案自动寻优** | 18 | 冻结已确认版本创建隔离实验（create_experiment），先用 list_strategies / validate_strategy 查策略边界，在 Layer A 固定资源对比策略，获准后再用 optimize_experiment / compare_experiment 评估资源边界与多目标 Pareto 集；查看/导出（deliver_experiment / deliver_candidate）、复现（reproduce_candidate）、采纳提案（propose_adoption）与归档（archive_experiment）权限严格分离。 |
| 11 | **结果交付与可复用能力/配方** | 14 | 最终交付统一推荐工程根目录单文件全结果离线 HTML：原生仿真调 deliver_run(output_format='html-bundle')，定制/重构高可读浅色离线报告调 compose_report_html（并自动执行视觉规范硬校验），独立复核 HTML 视觉规范调 check_html_ui，单车换盘调 export_exchange，存量旧工程迁移调 migrate_deliverables。 |

## 1. 环境诊断与工具发现（6）

> **AI 选用指引**：开始任务前先用 check_environment 确认 Python/Node/DWG/OpenFlow3D 就绪，再按需用 find_tools/describe_tool 查契约。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `check_environment` | 诊断运行环境 | `workspace` | `read_only` | — | 可用 | 检查 Python、Node.js、DWG 解码器与 OpenFlow3D 依赖就绪情况。 |
| `find_tools` | 检索可用工具 | `workspace` | `read_only` | — | 可用 | 按中文关键词、类型或作用域搜索已注册工具及可用状态。 |
| `describe_tool` | 查看工具契约 | `workspace` | `read_only` | `tool_id` | 可用 | 返回指定工具的输入输出 Schema、副作用、别名与依赖状态。 |
| `list_plugins` | 列举已安装插件 | `workspace` | `read_only` | — | 可用 | 列出所有内建及外部插件清单、启用状态、依赖检查结果与提供能力。 |
| `engine_capabilities` | 查询仿真引擎能力边界 | `workspace` | `read_only` | — | 可用 | 列出已注册仿真引擎的能力矩阵、单位与坐标语义、缺失依赖及未建模约束。 |
| `list_checks` | 列出独立质量检查规则 | `workspace` | `read_only` | — | 可用 | 返回所有已注册的独立业务与物理质量检查规则清单。 |

## 2. 工作区与工程生命周期（11）

> **AI 选用指引**：所有工程均在仓内 workspaces/<project_id>/ 下管理；继续既有工程前先调 get_context 了解版本、待答问题与历史运行。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `list_projects` | 列出工作区工程 | `workspace` | `read_only` | — | 可用 | 返回当前工作区根目录下的所有工程列表，空目录返回空数组。 |
| `create_project` | 新建空白工程 | `workspace` | `write_draft` | `name` | 可用 | 在当前工作区创建一个空白工程，不预装默认产线或演示数据。 |
| `project_init` | 初始化本地独立仓库，指定 name 时新建工程 | `workspace` | `confirm_revision` | — | 可用 | 初始化本地独立仓库，指定 name 时新建工程 |
| `project_status` | 查看工程修改、当前提交号与标签 | `project` | `read_only` | — | 可用 | 查看工程修改、当前提交号与标签 |
| `project_commit` | 提交全部未忽略文件，base_head 取自状态，首次为空字符串 | `project` | `confirm_revision` | `base_head`, `message` | 可用 | 提交全部未忽略文件，base_head 取自状态，首次为空字符串 |
| `project_history` | 查看最近五十次工程提交 | `project` | `read_only` | — | 可用 | 查看最近五十次工程提交 |
| `project_diff` | 按提交号或标签对比两个版本的文件和配置 | `project` | `read_only` | `before`, `after` | 可用 | 按提交号或标签对比两个版本的文件和配置 |
| `project_tag` | 为已提交且无修改的工程打标签 | `project` | `confirm_revision` | `base_head`, `tag` | 可用 | 为已提交且无修改的工程打标签 |
| `project_restore` | 从提交号或标签恢复到新的同级工程，保留原工程 | `workspace` | `confirm_revision` | `ref`, `new_project_id` | 可用 | 从提交号或标签恢复到新的同级工程，保留原工程 |
| `get_context` | 读取工程上下文 | `project` | `read_only` | — | 可用 | 汇总当前工程的资料清单、确认版本、待答问题、需求台账与最近有效运行。 |
| `list_runs` | 查询历史运行记录 | `project` | `read_only` | — | 可用 | 按时间列出工程已保存的仿真运行编号、对应版本、引擎与核心指标。 |

## 3. 资料导入与文档解析（4）

> **AI 选用指引**：优先用 import_source（传 base64 内容）或先复制文件到 sources/ 再调 register_source；需要提取 PPTX/MD/XLSX 正文时用 read_document。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `import_source` | 上传项目资料 | `project` | `write_draft` | `filename`, `content_b64` | 可用 | 上传文件并保存来源版本，非订单 Excel 可显式指定 role=reference。 |
| `register_source` | 登记 sources 目录已有资料 | `project` | `write_draft` | `filename` | 可用 | 将已放入工程 sources 目录的文件登记到项目清单（仅传文件名）。 |
| `parse_sources` | 解析项目源资料生成草稿 | `project` | `write_draft` | — | 可用 | 读取已登记图纸、图层/块统计、工艺说明与当前假设，生成可审阅的设计草稿（不自动确认）。 |
| `read_document` | 读取业务资料文档 | `project` | `read_only` | `path` | 可用 | 读取 PPTX、MD、TXT、JSON 或 XLSX 资料，提取正文、表格与页码，并对图片型参数生成待核问题。 |

## 4. 图纸核图、空间测量与差异对比（7）

> **AI 选用指引**：涉及 CAD 图纸时先用 inspect_drawing / locate_labels 核图与定位，按需用 inspect_entities / query_region / measure_geometry 查坐标和距离。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `inspect_drawing` | 图纸核图与设备候选 | `project` | `read_only` | — | 可用 | 按图层、原图区域和重复次数核对块，返回编号 SVG、图元 ID 和反证。可排除例外。 |
| `inspect_entities` | 分页查看图纸图元坐标 | `project` | `read_only` | — | 可用 | 按图层或图块分页查看已解析图纸的原始图元及毫米坐标，用于核对映射与方向。 |
| `locate_labels` | 定位图纸标注 | `project` | `read_only` | `terms` | 可用 | 按关键词跨行匹配文字，返回图元 ID、文字和毫米锚点供人工核图。 |
| `query_region` | 查询图纸局部区域 | `project` | `read_only` | `bbox` | 可用 | 按边界框过滤并返回布局中的输送段、工位与路网节点，支持局部核对与反查。 |
| `measure_geometry` | 几何测量与连通分析 | `project` | `read_only` | `action` | 可用 | 测量点距、输送段长度与方向、设备候选与反证，或检测拓扑交叉、反向与孤立段。 |
| `diff_layouts` | 对比两版图纸布局差异 | `project` | `read_only` | `before_layout`, `after_layout` | 可用 | 比较两版布局的输送段长度、端点偏移、等长反向、端口及阻断区变化，并标记受影响绑定。 |
| `diff_cad` | 对比两版已登记 CAD 图纸 | `project` | `read_only` | `old`, `new` | 可用 | 按清单路径对比工程中两版已登记 CAD 图纸的布局与输送段容量差异。 |

## 5. 业务台账、角色与规则核验（6）

> **AI 选用指引**：用 upsert_requirement / add_question / resolve_question 持久化需求与用户答复；未解决的待答问题会阻断正式仿真。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `upsert_requirement` | 登记或更新业务要求 | `project` | `write_draft` | `original_text`, `status` | 可用 | 登记或更新业务要求，待确认或未支持的要求会阻止正式计算。 |
| `list_requirements` | 查询需求台账 | `project` | `read_only` | — | 可用 | 列出工程中所有需求项的原文、落实状态、作用范围与检查方法。 |
| `add_question` | 记录待确认问题 | `project` | `write_draft` | `target_id`, `prompt` | 可用 | 记录待确认问题，待确认或未支持的要求会阻止正式计算。 |
| `resolve_question` | 答复待确认问题 | `project` | `write_draft` | `question_id`, `answer` | 可用 | 将用户在对话或界面中确认的业务答复与理由持久化写回工程。 |
| `resolve_roles` | 解析通用设备角色映射 | `project` | `read_only` | — | 可用 | 将外部自定义设备名称映射为标准工艺角色与端口，检查必需支线完整性。 |
| `validate_rework_rule` | 核验返工循环规则 | `project` | `read_only` | `spec` | 可用 | 检查返工规则是否具备触发工位、回流路线、返工上限、异常出口与判定条件，缺失时进入待确认。 |

## 6. 工艺编译、路由建模与设计确认（8）

> **AI 选用指引**：新工程冷启动可先用 list_process_templates / describe_process_template / apply_process_template 挂载工艺模板并生成必问清单，再按 plan_routes → compile_process（或 propose_design）→ confirm_design 推进；compile_scenario 用于核验引擎编译映射。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `list_process_templates` | 列举工艺规则模板 | `workspace` | `read_only` | — | 可用 | 列出内置脱敏基础工艺场景模板与可叠加横切规则积木，支持按 kind 或 mode 过滤。 |
| `describe_process_template` | 查看工艺模板详情 | `workspace` | `read_only` | `template_id` | 可用 | 返回指定工艺模板或横切积木的完整四件套（行业默认值、必问清单、布局角色要求与默认审查绑定）。 |
| `apply_process_template` | 挂载工艺模板并编译草案 | `project` | `write_draft` | `template_id` | 可用 | 按 1 个基础模板 + N 个横切积木 + 结构化 clauses_patch 编译工艺草案，自动写入未答必问需求台账并输出布局缺项诊断。 |
| `plan_routes` | 构建物流输送拓扑 | `project` | `read_only` | — | 可用 | 按图纸中心线识别分合流、断口与环路，显式确认交点并绑定 SKU 后返回可提交路径。 |
| `compile_process` | 编译输送需求 | `project` | `write_draft` | — | 可用 | 按条款编译中文需求，resolutions 以待解原文为键补充工序、等价条款或排除理由。只生成草稿，需另行确认。 |
| `propose_design` | 提交设计参数与映射草稿 | `project` | `write_draft` | `patch` | 可用 | 暂存工艺需求、CAD 映射、工艺规则与仿真参数草稿；输送工序用 rules.operations，分流用 rules.paths。 |
| `confirm_design` | 确认当前设计草稿 | `project` | `confirm_revision` | `revision` | 可用 | 在用户明确核对草稿版本后，确认指定 revision 的设计草稿并生成正式模型版本。 |
| `compile_scenario` | 编译仿真引擎场景 | `revision` | `read_only` | — | 可用 | 将已确认工程模型编译为指定引擎的场景，输出双向对象映射、单位换算与语义差异。 |

## 7. 受约束局部修改与版本回退（3）

> **AI 选用指引**：已确认工程的局部调参优先走 change_propose → confirm_change，避免整块覆盖；需要撤回时调 restore_revision。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `change_propose` | 提出受约束局部变更 | `revision` | `write_draft` | `project_id`, `base_revision`, `request_id`, `changes` | 可用 | 按稳定对象 ID、单位、旧值与 allowed_changes 提出局部变更草稿并预览影响。 |
| `confirm_change` | 确认局部变更草稿 | `revision` | `confirm_revision` | `draft_id` | 可用 | 核对父版本与资料摘要后原子确认已审核的变更草稿，生成新版本快照。 |
| `restore_revision` | 撤回至历史版本 | `revision` | `confirm_revision` | `target_revision` | 可用 | 从持久历史快照恢复指定确认版本，生成可追溯的新版本且保留全部历史。 |

## 8. 仿真执行、工况对比与单车换盘（3）

> **AI 选用指引**：箱级/输送/拆码垛仿真调 run_simulation 与 compare_profiles；托盘级单车多线换盘与充电续航研究调 simulate_exchange。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `run_simulation` | 执行仿真运行 | `revision` | `simulate` | — | 可用 | 在原生引擎或 OpenFlow3D 引擎上运行已确认版本或单次试算，保留完整运行元数据与事件。 |
| `compare_profiles` | 多工况 KPI 对比 | `project` | `simulate` | — | 可用 | 对比已确认工程中所有工况方案的核心 KPI（完成箱数、小时产能、完成率与利用率）。 |
| `simulate_exchange` | 单车多线换盘与充电仿真 | `project` | `simulate` | `scenario` | 可用 | 按双工位交替生产模拟单车取满、送满、取空、补空、返回五段作业。四次移载、可打断浅充，时钟按秒，电量按百分数。 |

## 9. 独立质量审查、事件追踪与根因分析（9）

> **AI 选用指引**：引擎跑通不等于业务正确：必须调 run_checks / audit_run / audit_exchange 审查，排查异常时只读调用 diagnose_run / get_events / trace_load / explain_wait / inspect_issue。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `verify_project` | 校验已确认模型与参数 | `project` | `read_only` | — | 可用 | 对已确认工程运行物理校验、守恒检查与可视化核验门禁，返回是否可正式仿真。 |
| `run_checks` | 执行独立质量审查 | `run` | `read_only` | — | 可用 | 独立于引擎自报结论，按证据核查必经工序、返工上限、尾托闭合、变更范围与回放一致性。 |
| `audit_run` | 复核运行快照 | `run` | `read_only` | `run_id` | 可用 | 从历史模型独立核对数量、逐箱路径、加工时序、并行能力与全部回放帧。 |
| `audit_exchange` | 复核换盘仿真 | `run` | `read_only` | `run_id` | 可用 | 按工程运行编号读取换盘快照，复核电量、工位、时长和任务数量。details=true 返回逐段轨迹。 |
| `diagnose_run` | 独立仿真诊断与瓶颈证据分析 | `run` | `read_only` | — | 可用 | 只读重算指定 run_id 的事件、运输链、装车线占线与实际作业、并行等待并集、产能必要下限与可证伪假设，不触发新运行。 |
| `get_events` | 查询统一运行事件 | `run` | `read_only` | — | 可用 | 按运行编号、物件、资源、订单、动作与时间窗口只读查询归一化事件流。 |
| `trace_load` | 追踪单个箱托轨迹 | `run` | `read_only` | `object_id` | 可用 | 返回单个箱件或托盘的完整事件时间线、经过工位序列与箱托父子关系。 |
| `explain_wait` | 解释物件或资源等待原因 | `run` | `read_only` | `target_id` | 可用 | 基于运行事件流分析阻塞、缺料、故障、等空托或互斥段等待，严格区分事件实证与推测线索。 |
| `inspect_issue` | 定位运行首个异常与上下文事件 | `run` | `read_only` | `checks_report` | 可用 | 按运行事件与检查结论定位首个异常对象、发生时刻与前后上下文事件。 |

## 10. 冻结实验管理与多方案自动寻优（18）

> **AI 选用指引**：冻结已确认版本创建隔离实验（create_experiment），先用 list_strategies / validate_strategy 查策略边界，在 Layer A 固定资源对比策略，获准后再用 optimize_experiment / compare_experiment 评估资源边界与多目标 Pareto 集；查看/导出（deliver_experiment / deliver_candidate）、复现（reproduce_candidate）、采纳提案（propose_adoption）与归档（archive_experiment）权限严格分离。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `list_strategies` | 列出可用调度策略与决策钩子能力矩阵 | `workspace` | `read_only` | — | 可用 | 只读列出内置策略与当前工程私有扩展策略的版本、支持引擎、支持决策钩子、参数契约与代码摘要。 |
| `validate_strategy` | 校验调度策略声明与拓扑适用性 | `workspace` | `read_only` | `strategy` | 可用 | 按工程当前确认拓扑或指定 engine_mode 只读校验策略 ID、参数契约与决策钩子支持矩阵，不注册且不执行任意代码。 |
| `create_strategy_extension` | 受控创建实验私有调度策略扩展 | `project` | `write_draft` | `strategy_id`, `name`, `proposal`, `policies` | 可用 | 基于结构化提案在工程私有实验目录创建冻结的声明式策略扩展（不执行本地脚本），不修改全局默认策略。 |
| `create_experiment` | 创建冻结对照实验 | `revision` | `write_draft` | — | 可用 | 冻结当前已确认工程版本、工况、需求台账与输入快照，创建隔离的私有实验台账，不修改正式设计或主交付物。 |
| `propose_candidates` | 提案并校验实验候选方案 | `project` | `write_draft` | `experiment_id`, `proposals` | 可用 | 按固定资源层（A）与获准资源层（B）校验候选方案、按规范配置去重并记录拒绝理由，不执行仿真且不修改确认设计。 |
| `run_experiment` | 在预算内隔离执行实验候选 | `project` | `simulate` | `experiment_id` | 可用 | 以冻结快照和有界预算执行实验基准与待算候选（支持顺序或有界进程并行），逐项运行独立审查与诊断，绝不覆盖正式运行与主页面。 |
| `optimize_experiment` | 执行确定性分层自动寻优 | `project` | `simulate` | `experiment_id` | 可用 | 在冻结快照与预算内运行多轮确定性寻优（基准→Layer A 单因素→依赖结果的组合与细化→获准 Layer B 资源探测与边界回测→独立复核种子），记录停止原因与未覆盖空间。 |
| `compare_experiment` | 分层多目标比较与 Pareto 选集 | `project` | `write_draft` | `experiment_id` | 可用 | 基于已审查候选按 A/B 层输出指标对比、非支配 Pareto 集、最快/最省资源/最低成本/最低能耗/综合推荐及排除项，缺失指标不按零值参与比较。 |
| `deliver_experiment` | 更新离线 HTML 的方案对比页 | `project` | `export` | `experiment_id` | 可用 | 核验所有嵌入轨迹与独立审查摘要后，更新根目录 cad2sim_offline.html 中的方案对比页，保留主仿真和其他页面。 |
| `deliver_candidate` | 更新离线 HTML 的候选回放页 | `project` | `export` | `experiment_id`, `candidate_id` | 可用 | 将已验证候选作为单独页面写入 cad2sim_offline.html，保留其他页面，不修改确认设计。 |
| `propose_adoption` | 基于已验证候选生成正式采纳变更草稿 | `revision` | `write_draft` | `experiment_id`, `candidate_id` | 可用 | 核对实验未过期、候选已过审且策略可用后，通过既有 changes 草稿机制生成最小差异与验证清单，不直接改写确认设计或主页面。 |
| `verify_adopted_run` | 核对正式运行与已采纳候选 | `project` | `read_only` | `experiment_id`, `candidate_id`, `formal_run_id` | 可用 | 核验首工况首种子的审查证据并比较正式运行 KPI。 |
| `reproduce_candidate` | 生成候选复现清单或执行预算内复算 | `project` | `simulate` | `experiment_id`, `candidate_id` | 可用 | 评估复现等级（同版本精确复算 / 跨版本可比较 / 仅历史只读）并持久化 reproduction.json；默认只读不耗预算，传 execute=true 时在预算内重跑并核对摘要与 KPI。 |
| `experiment_status` | 查询实验状态与剩余预算 | `project` | `read_only` | — | 可用 | 只读查询实验排队、完成、失败、跳过计数、剩余预算、过期状态及候选列表。 |
| `pause_experiment` | 暂停实验执行 | `project` | `write_draft` | `experiment_id` | 可用 | 在任务边界标记实验为暂停状态，保留已提交的原子尝试记录与检查点。 |
| `resume_experiment` | 核验快照并恢复实验 | `project` | `write_draft` | `experiment_id` | 可用 | 恢复前校验冻结快照与已完成尝试摘要，自动隔离损坏产物并仅重排未完成项。 |
| `archive_experiment` | 受保护归档实验记录 | `project` | `write_draft` | `experiment_id` | 可用 | 显式将非运行态实验标记为归档状态，完整保护冻结快照、审计证据及被根目录交付物引用的数据。 |
| `distill_strategy` | 脱敏提炼策略通用能力卡提案 | `project` | `write_draft` | `experiment_id`, `candidate_id`, `capability_id`, `title_zh`, `applicable_conditions`, `non_applicable_conditions`, `parameter_ranges`, `maintenance_cost_note`, `negative_case_evidence`, `second_topology_evidence`, `legacy_regression_verified` | 可用 | 核验正例决策差异、反例/反向场景、第二拓扑验证、旧策略回归与客户信息泄漏扫描后，生成待评审能力卡草稿（绝不自动改写全局目录或默认策略）。 |

## 11. 结果交付与可复用能力/配方（14）

> **AI 选用指引**：最终交付统一推荐工程根目录单文件全结果离线 HTML：原生仿真调 deliver_run(output_format='html-bundle')，定制/重构高可读浅色离线报告调 compose_report_html（并自动执行视觉规范硬校验），独立复核 HTML 视觉规范调 check_html_ui，单车换盘调 export_exchange，存量旧工程迁移调 migrate_deliverables。

| `tool_id` | 中文名称 | 作用域 | 副作用 | 必填参数 | 状态 | 说明 |
|---|---|---|---|---|---|---|
| `deliver_run` | 按运行编号导出交付物 | `run` | `export` | `output_format` | 可用 | 基于已存在的 run_id 导出工程根目录单文件离线 HTML（html-bundle/report-html/openflow3d-html）或内部 2.5D 结构化回放（web-25d），无结果时拒绝悄悄重算。 |
| `compose_report_html` | 按浅色视觉规范组装离线 HTML 报告 | `project` | `export` | `output_path` | 可用 | 强约束页面外壳与正文视觉层（黑字浅底、仅绿/红双强调色、全页纵向滚动、独立圆角矩形板块框、统一标题层级），同时对内容维度零限制；图纸与建模图形（<svg>/<canvas> 及 .cad-figure / data-cad-visual='true' 容器）自动豁免浅底与双色限制，以图纸最佳清晰度为准；仅发布到工程根目录 cad2sim_offline.html 的图形分析页。 |
| `check_html_ui` | 校验 HTML 是否符合浅色视觉规范 | `project` | `read_only` | `html_path` | 可用 | 程序化门禁校验单个 HTML 或多页签离线门户（含内嵌 gzip 页签）是否满足黑字浅底、绿/红双强调色、全页滚动与圆角板块框规范（自动豁免 <svg>/<canvas> 及 .cad-figure / data-cad-visual='true' 图纸建模图形区域），返回结构化违规列表。 |
| `export_project` | 导出当前有效运行交付物 | `project` | `export` | `target` | 可用 | 为当前有效运行导出单文件全结果离线 HTML（推荐 html-bundle）或 2.5D 结构化回放数据。 |
| `export_exchange` | 导出可重算的换盘回放 | `project` | `export` | `run_id`, `layout` | 可用 | 按 CAD 原尺寸和位置导出单文件 HTML 到工程根目录。绑定图纸指纹、毫米节点和双向路段，校验原图线段覆盖。home 等待、dock 充电、drop 放满、empty 取空，slots 绑定双工位。elevations 按原图 ID 和来源生成 2.5D，缺少标高时仅供俯视核图。 |
| `migrate_deliverables` | 迁移旧工程正式 HTML 至根目录 | `project` | `export` | — | 可用 | consolidate_root=true 合并台账登记的根目录页面，逐页验证后清理已合并旧文件及核验一致的内部副本。指定 filename 可迁移 .cad2sim/out/ 的历史交付。唯一入口为 cad2sim_offline.html。 |
| `list_capabilities` | 列出已沉淀通用能力卡 | `workspace` | `read_only` | — | 可用 | 查询通用能力目录（含版本、适用范围、校验夹具）以及明确不推广的私有规则边界。 |
| `list_recipes` | 列出声明式组合配方 | `workspace` | `read_only` | — | 可用 | 返回已通过契约验证且不含客户数据的声明式组合工具清单。 |
| `run_recipe` | 执行声明式组合配方 | `project` | `simulate` | `recipe_id` | 可用 | 按声明式步骤与参数上限调用既有工具链，失败时精确归因到子步骤与子工具。 |
| `extract_recipe` | 提取可复用步骤 | `project` | `read_only` | `recipe_id`, `version`, `calls` | 可用 | 将只读调用记录转换为无原始参数值的声明式候选，返回预览。 |
| `project_recipes` | 查看工程配方 | `project` | `read_only` | — | 可用 | 读取工程私有版本、启用记录和目录版本。 |
| `save_recipe` | 沉淀项目配方 | `project` | `write_draft` | `catalog_revision`, `recipe` | 可用 | 保存参数化查询或复核组合，版本不可覆盖，默认不启用。 |
| `review_recipe` | 验证、启用或回退配方 | `project` | `confirm_revision` | `recipe_id`, `version`, `params` | 可用 | 用指定参数试用私有版本，通过并显式评审后才能切换。 |
| `disable_recipe` | 停用工程配方 | `project` | `confirm_revision` | `recipe_id`, `catalog_revision`, `review_note` | 可用 | 停用后禁止默认执行及指定版本执行。重新启用需再次试用。 |
