# SimBeaver 迭代进度与演进记录（Progress）

## 2026-12-29 · 单工程唯一离线 HTML

- 所有受支持的 HTML 交付统一写入工程根目录 cad2sim_offline.html，按页面身份更新主仿真、方案对比、候选、核验、KPI 与其他引擎回放。多页压缩嵌入，按需解压切换，避免同时加载多个大回放。
- 迁移仅处理已登记且逐页摘要一致的旧交付以及可证实的重复内部文件，保留历史证据和手工文件；台账失败会恢复旧内容。补充主文件缺失时拒绝发布的反例，避免历史页面被无声覆盖。
- 用户规范、AI Skill、架构、交付工具说明和中英文 README 已同步。历史计划中的多个 HTML 约定由现行单文件规则取代。
- 最终冻结源代码全量回归 184 项通过（含单文件专项 5 项）；14 份契约、86 项工具目录一致性与静态检查通过。首轮运行中修改源码触发实验版本冲突，独立复跑及最终全量均通过。
- 实际工程合并后仅一个正式 HTML，四份不同原始页面逐字节核验通过；在断网浏览器通过方案切换、原生几何/回放、播放暂停和时间跳转检查，比较页无 JS 错误、无外网请求。此项只验证交付内容，不代表现场仿真参数获得新确认。实际资料及产物留在独立工程仓。

## 2026-12-29 · PLAN-5 与 PLAN-6 合并复审

- [逐提交审查与修复记录](REVIEW-PLAN-5-6.md)覆盖主线六个提交和目标分支八个提交。合并保留主线寻优策略、权重、失败重试与分支的 CAD 识别、分域工具和模板。
- 修复工况串值、证据校验、超时与并发写入、候选排名、交付台账回滚及模板确认等问题。历史实验在当前版本采纳前需重新冻结并复算。
- 隔离全量回归 178 项通过。全量启动后新增的双线容量与仿真回归在 32 项专项测试中通过，两组有重叠。14 份契约通过，工具文档重新生成无差异，临时 wheel 独立加载 86 个工具与 8 份模板。
- 使用独立工程副本复算基准与历史清场最快方案，核验已完成轨迹和离线对比页。模型检查通过与满足订单时限分别判定。


## 工程根目录 HTML 交付、仿真诊断与多方案自动寻优（PLAN-5）

- **根目录原子交付与冲突保护（P1）**：所有正式离线 HTML 统一通过 `ProjectWorkspace.publish_html` 原子发布至工程根目录（`cad2sim_offline.html`、`kpi_report.html`、`cad2sim_compare.html`、`cad2sim_<短实验ID>_<短候选ID>.html`、`<run_id>_openflow3d.html`、`<run_id>-<布局摘要>.html`），内部暂存与非 HTML 产物保留在 `.cad2sim/out/`；交付台账登记摘要并拦截陌生文件或手改文件覆盖冲突（支持 `reject` / `backup_and_replace` / `overwrite`）；提供 `migrate_deliverables` 显式核验迁移旧交付；清缓存与重置不触碰根目录正式 HTML 与实验历史。
- **冻结实验隔离、独立诊断与防篡改审查（P2–P3）**：新增第 13 份权威契约 `cad2sim/spec/experiment.schema.json`；抽出纯函数 `evaluate_bundle` 与内容寻址只读快照，实现实验与主工程完全隔离；新增 `diagnose_run` 按原始事件与区间并集重算等待、装车线占线与实际作业、产能必要下限与可证伪假设；扩展独立实验审查拦截篡改 KPI、缺车、跨车队、错线与 Layer A 越权改资源。
- **六维可插拔调度钩子与串并行账本（P4–P5）**：将入场排序、分批均衡、拆垛余料优先、码垛选位、AGV 派单与装车延迟占线（`first_pallet_ready` / `kit_ratio` / `sync_estimated` + 真实 WIP 缓冲反压与死锁检测）解耦为可验证钩子，支持 `list_strategies` / `validate_strategy`、拓扑能力矩阵与 `unsupported` 显式拒绝；实现顺序与 Windows `spawn` 有界并行一致的实验执行、预算截断、版本冲突校验与损坏摘要隔离恢复。
- **分层自动寻优、多目标 Pareto 选集与受控策略扩展（P6–P8）**：新增 `cad2sim/kernel/optimization.py`，实现诊断驱动的确定性多轮分层寻优（基准 → Layer A 单因素 → 依赖结果的组合细化 → 获准 Layer B 资源探测与边界回测 → 独立复核种子）、精确 Pareto 非支配集（硬约束优先、缺失成本/能耗标为未知不填零、物理无效排除排名）及受控声明式扩展（`create_strategy_extension`）与脱敏能力卡提炼（`distill_strategy`，带客户信息防泄漏扫描）。
- **离线对比回放、方案采纳与复现闭环（P9–P10）**：新增 `CompareHtmlPlugin`（`compare-html`）与 `compare_25d.html`，发布自包含根目录 `cad2sim_compare.html` 及单候选导出 `deliver_candidate`，支持 2.5D 原图交互回放、单步事件、时间跳转一致性与基准/候选轨迹隔离（配套 `cad2sim/quality/check_compare_view.py` 断网 Playwright 核验）；分离查看/导出与 `propose_adoption`（走既有 `changes.py` 草稿→`confirm_change`→正式复算核对→`restore_revision` 无损回退），支持 `reproduce_candidate` 复现等级评估与 `archive_experiment` 保护性归档。
- **工具目录扩展至 83 个统一工具（11 大功能域）**：全量契约检查、跨拓扑泛化（双线混合出货 + 连续输送）与 `docs/TOOLS.md` 自动生成同步通过。

## 2026-12-29 · PLAN-6：CAD 识图鲁棒性治理、双线内核与工具目录拆解、工艺规则模板库

- **专项 A · CAD 识图鲁棒性治理**：构建 8 份脱敏边界 DXF 夹具与 `tests/test_cad_robustness.py`；在 `dwg.mjs` 补齐 `LWPOLYLINE` bulge 圆弧离散化、`blockBox` 非零 `basePoint` 扣除、`ATTRIB`/嵌套文字与 `LEADER`/`MLEADER` 提取；在 `cad_dxf.py` 统一文字归一化、重构带空间网格聚类与 T 型容差打断的 `build_road_network` / `roads(snap_mm=5.0)` 与 `topology_diagnostics`，并新增 `compile_cad` 尺度合理性预检与 `unit_override_reason` 受控覆盖通道；在 `recognition.py` 升级为包围盒/多段线最短距离 + 引线箭头优先归属，以及基于 `local_size`/OBB 的旋转不变容差模板匹配。
- **专项 B · 超大单文件零漂移拆解**：先以 `tests/test_dual_line_refactor_parity.py` 冻结双线仿真确定性哈希基线，将 `cad2sim/kernel/dual_line.py` 拆解为 `cad2sim/kernel/dual_line/` 包（`topology`、`models`、`fleet`、`admission`、`supply_feed`、`transport`、`wip_handover`、`simulation` + 显式 `SimContext`），补齐 `tests/test_dual_line_admission_unit.py` 且保持导入 100% 兼容、数值与事件流零漂移；将 `cad2sim/runtime/tools.py` 按 10 大功能域拆解为 `cad2sim/runtime/tool_defs/`（瘦身后 `tools.py` 约 280 行，拆解提交 `docs/TOOLS.md` 零差异）。
- **专项 C · 工艺规则模板库与编译器升级**：新增第 14 份契约 `cad2sim/spec/process_template.schema.json` 并纳入 `scripts/check_contracts.py`；在 `cad2sim/templates/process/` 沉淀 4 个脱敏基础场景模板（`continuous_conveyor`、`palletizing_agv`、`dual_line_zero_pick`、`multi_line_exchange`）与 4 个可叠加横切积木（`amr_charging`、`tail_pallet_policy`、`shift_cutoff`、`rework_loop`）；升级 `cad2sim/core/process_compiler.py` 支持多模式模板组合、结构化 `clauses_patch` 单位归一化与冲突拦截、未答必问自动写入需求台账及布局角色缺失诊断，保留旧 `parse_clause()` 向后兼容；在统一工具目录新增 `list_process_templates`、`describe_process_template`、`apply_process_template`（合并后共 86 个工具），同步 `docs/TOOLS.md`、`docs/AI.md` 与 `docs/standards/reuse.md`，并补齐 `tests/test_process_templates.py`。


## 双线调度与逐车装车

- 排车明细保留逐车整板和配零数量，支持纯整板车次。双线调度可启用三组专职 AGV，按车次独占装车线。旧配置保持原有车队模式。
- 离线回放显示各线在装车次、车队利用率、分批吞吐要求和逐车记录。独立审查按运输记录核对车队、端口占用、中转托盘、装车线及整车箱数。
- 精细标注支持显式绑定 CAD 设备和托位图块。设备基座与 AGV 作业点分别核验。参见[配置与口径](AI.md#双线调度与逐车装车)。

## 工程版本管理

新增 7 项本地 Git 操作，目录共 64 个工具。工程历史和 LFS 对象留在忽略目录，恢复采用新工程副本。见[操作说明](AI.md#本地工程版本)。

本文档汇总 SimBeaver（原名 CAD2Sim，底层包名保持 `cad2sim`）从初始原型到面向 AI Agent 本地物流仿真工具包的演进里程碑，保留关键架构决策、能力演进与验证节点。

## 2026-12-28 · 面向 AI Agent 的本地工具包重构与单文件离线报告

- **统一仓内工作区与数据隔离**：将仿真工程目录统一收口至仓内 `workspaces/<project_id>/`（通过 `.gitignore` 严格隔离，仅保留 `workspaces/.gitkeep`）；移除历史内置样例工程目录，将脱敏测试样例迁至 `tests/fixtures/palletizing-hub/`。
- **收敛为纯本地 AI 工具包**：移除常驻 Web 后端（`server.py` / `workbench.html`）、旧启动批处理、Windows ZIP 打包脚本及内置反向 LLM 调用；精简依赖（移除 `fastapi`、`uvicorn`、`httpx`）；CLI 主入口收口为 `doctor` / `tool` / `mcp`，新增 `cad2sim tool list` 分类输出与只读命令无副作用隔离。
- **单文件离线全结果报告**：新建纯离线单页视图 `cad2sim/gui/static/viewer_25d.html`，将 2.5D/俯视核图回放、KPI 与利用率、班次/批次统计、多工况对比、独立质量审查、几何核验、需求台账、路径与输送段容量、可搜索折叠订单明细、生效参数与源资料清单整合于单个离线 HTML（`.cad2sim/out/cad2sim_offline.html`）。
- **57 工具全保留与 10 域索引**：在不破坏 `tool.schema.json` 契约的前提下保留全部 57 个工具，补齐旧桥接工具中文元数据与外部只读 10 域分类索引，自动生成 `docs/TOOLS.md` 并同步 `README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/AI.md` 与 Agent Skill。
- **全量验证与公开化脱敏**：完成代码复审修复、通用化防泄露规则与全量脱敏清理；12 份 JSON Schema 契约与全量单元测试全部通过。

## 2026-12-28 · 统一几何核验、CAD 原尺寸原位置 2.5D 规范与换盘离线仿真

- **CAD 原尺寸原位置 2.5D 交付规范**：确立“先按原图毫米坐标还原设备、工位与路网，再叠加有依据高度与动态回放”的硬规范，禁止手绘重排或等距替代；新增俯视核图切换、待核路径虚线标识与原图线稿叠加。
- **全流程分阶段几何核验**：将原生输送、AGV 搬运、拆码垛、单车多线换盘及 OpenFlow3D 串行输送全部纳入统一几何核验，按运行快照复核图元绑定、底座中心与投影重合度，并封存原生工程线稿。
- **按 CAD 路网导出可调参离线换盘仿真**：支持展开平面 DWG/DXF 设备块、校验图纸指纹与工位连通性、双工位独立里程计算与浏览器内离线参数重算，补充跨引擎一致性与按图量距诊断。

## 2026-12-27 · 单车多线换盘、输送拓扑与需求编译落地

- **托级换盘离线仿真契约**：区分 Excel 参考表与订单表，支持多行文字定位图纸标注；新增托级换盘建模与审查契约（`exchange` / `exchange_map`），覆盖双位生产阻塞、车辆任务、充放电测算与班末边界。
- **输送拓扑、需求编译与受约束多轮修改**：增加按图纸身份绑定的路径候选与分流选择；支持将中文工艺条款与结构化补充编译为可审阅草稿并保留未决问题；支持局部变更分支、历史版本快照回退与逐箱复核（路径、节拍、停机、交接与回放）。
- **只读配方生命周期**：支持声明式配方的提取、Schema 校验、候选登记、晋升发布、回退与停用。

## 2026-12-26 · 多工程隔离复审与独立审查回归

- **多工程隔离与证据分离**：清理隔离重建中的预置答案，分离历史对照、布局扰动与空白核图证据；补充按订单审查、工序追问、运行快照冻结、禁用检查器拦截、断网回放校验与版本恢复幂等测试。

## 2026-12-25 · 工程化治理（A0–A4 / B / C / D 阶段）

- **A0–A1 契约与基线**：隔离示例测试并补充脱敏故障夹具；建立架构文档、5 份核心工程规范及 12 份权威 JSON Schema（IR、工具、变更、审查、运行、配方、换盘）与自动化契约检查脚本 `scripts/check_contracts.py`。
- **A2 统一运行时与工具目录**：落地 `ToolCatalog` 统一发现/描述/校验/调用框架、插件生命周期状态机、受约束局部变更与回退机制、业务需求与待答问题台账，支持零工程冷启动。
- **A3–A4 双引擎与独立质量审查**：锁定集成 `openflow3d@1.0.0`，打通原生引擎与 OpenFlow3D 双引擎及统一事件流；落地独立于引擎自报的 Q01–Q09 质量审查体系（守恒、空间净距、资源互斥、必经工序、返修闭环、订单尾托闭合等），完善 CLI / stdio MCP 与 Agent Skill 接入。
- **B–C 通用复用与声明式能力目录**：完成复杂双线配零场景 52 项输出指标对齐与隔离重建回归；沉淀声明式能力目录（`cad2sim/recipes/`）与防客户数据泄露门禁，验证跨厂区命名/旋转布局的零硬编码复用。

## 2026-12-23 · 物流 CAD 建模确认、双线事件调度与离线交付

- **端到端 CAD 建模与确认闭环**：支持读取 DWG/DXF、工艺说明与订单表，结合块尺寸、邻近文字与属性提供语义证据与冲突确认；按时间事件记录驱动 2.5D 回放，并支持离线单文件 HTML 导出。
- **双线拆码垛事件调度引擎**：实现整车切批、逐层拆垛、供料预拉、半托中转、空托补位、成品交接及多组单策略；区分班次统计指标与全量清尾时间轴，支持 SKU 路径、并行工序与停机窗口校验。

## 2026-12-21 · 项目初始化与核心框架原型（v0.1 – v1.0）

- **核心插件总线与规范 IR（v0.1）**：建立插件注册表、规范中间表示（Layout / Process / Params / Trace）与离散事件仿真内核原型。
- **工程级 2.5D 参数化渲染器（v0.2 – v0.3）**：实现按 1:1 物理尺寸绘制的等轴测 2.5D 工厂组件库与大规模离散事件时间轴回放。
- **多工程工作区抽象（v1.0）**：确立以项目目录为核心的多工程隔离结构，完成多场景通用仿真验证。
