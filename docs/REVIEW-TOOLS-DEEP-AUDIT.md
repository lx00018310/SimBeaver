# CAD2Sim 全量工具与组合链路深度审查报告

> **审查日期**：2026-12-29（经二轮复核校准至基线提交 `0ac649d`）
> **审查对象**：CAD2Sim 仓库全部 **88 个已注册工具（11 大功能域）**、4 大调用入口（`ToolCatalog` / CLI / stdio MCP / Recipes）及底层全部核心模块（`cad2sim/core/`、`cad2sim/kernel/`、`cad2sim/plugins/`、`cad2sim/quality/`、`cad2sim/recipes/`、`cad2sim/gui/`、`cad2sim/cli.py`）
> **审查方式**：全源码逐行静态审计 + 隔离临时工作区（`CAD2SIM_WORKSPACE_DIR` 隔离）实测复现验证 + 全量引用与行号自动化校验（**未修改仓库业务源码、未污染 `workspaces/` 与公共夹具**）

---

## 一、审查基线与总体结论

### 1.1 仓库基线核验

> 本次独立复跑（Windows 隔离环境，提交 0ac649d）与下方原报告有差异。合同、目录、工具列表通过，全量 191 项有 6 项失败、9 项错误。已定位旧工具清单仍按 86 项断言，另有 Git LFS 子进程被系统拒绝启动。后续用短临时路径复跑区分环境与逻辑问题。以下为原报告记录。

| 基线检查项 | 执行结果 | 实测详情 |
|---|---|---|
| 合同一致性检查 (`scripts/check_contracts.py`) | **通过 (`exit=0`)** | 14 份 JSON Schema 全部校验通过 |
| 自动化测试套件 (`unittest discover -s tests`) | **通过 (`exit=0`)** | 基线 `0ac649d` 共发现 **191** 项单元测试（其中新增 `tests/test_light_ui_tool.py` 7 项全部通过） |
| 工具目录同步 (`docs/TOOLS.md` vs `ToolCatalog`) | **一致 (`True`)** | 共注册 **88** 个工具（含 `compose_report_html` / `check_html_ui`），按 **11** 大功能域归类 |
| 本机运行环境 (`check_environment`) | **异常误报（见 P1-04）** | Python `3.13.7`、Node `v24.14.1`、`openflow3d@1.0.0` 已安装；仓根 `node_modules/@mlightcad/libredwg-web/package.json` 实际存在，但 `check_environment` 因路径少爬一级误报未安装 |

> **关键发现**：现有 191 项测试虽然全部通过，但大量跨工具边界组合、非标准工况路径、错误信封边界、多模式交叉调用、浅色 UI 门禁（含 `0ac649d` 图纸豁免）与端到端采纳回写路径均未被测试覆盖，存在大量**静默信息丢失、参数错位、逻辑倒置、状态分裂甚至仿真瘫痪**问题。

### 1.2 缺陷严重度分级统计（合并去重并经二轮复核校准后）

| 严重度 | 定义 | 数量 | 已隔离实测复现 | 典型后果 |
|---|---|---:|---:|---|
| **P0（严重阻断/仿真失真/安全越界）** | 直接导致仿真结果错误、核心工具链路不可用/崩溃、静默语义反转或安全越界 | **23** | **22** | 采纳私有策略瘫痪正式仿真；模板语义反转；OpenFlow3D 丢定时放行且破坏 Q04；独立输送线订单被连带清零；单批双线必败审计；`list_projects` RCE；`compose_report_html` 任意路径越界写且复用官方 5 大交付模板中的 4 套与门禁自锁死锁 |
| **P1（重大信息丢失/状态错乱/审查失效）** | 跨工具传递丢字段、门禁绕过、状态分裂、审查漏检/恒失效或未捕获异常 | **43** | **29** | `explain_wait` 恒无证据；`diagnose_run` 吞吐虚高 5~20 倍；未确认覆盖污染正式交付；`project_restore` 后工程死锁；`migrate_deliverables` 拒合法新版 KPI 报告却放行 78B 伪造文件；`disable_recipe` 权限绕过；`compare_experiment` 忽略软约束且选错省资源方案；`check_html_ui` 存在 4 类门禁绕过 |
| **P2（契约漂移/边界缺陷/接口分裂）** | Schema 与实现不一致、默认值/单位/分页缺失、多入口与旧 CLI 行为分裂 | **27** | **3** | 单工程 MCP 丢 `run_id` 与信封；`get_events` 无分页静默截断；`validate_rework_rule`/`diff_layouts` 拒 `project_id`；`create_project` 静默改写 ID；旧 CLI `diff`/`bench --monte-carlo` 脱离配置 |
| **P3（体验/文案/卫生/死代码）** | 死桥接注册、文案陈旧、局部性能冗余、本地路径泄露与轻微显示偏差 | **13** | **0** | 单次仿真 4 遍 `dispatch.prepare` + 2 遍废弃 HTML 渲染；公开文档泄露本机绝对路径；前端浮点微误差 |
| **合计** | — | **106** | **54** | 覆盖全部 11 大功能域与 88 个工具（88 工具中 86 个存在不同程度直接或连带缺陷，仅 `list_requirements`、`project_recipes` 两项只读查询完全通过） |

### 1.3 五大系统性架构根因

1. **多轨并行实现与契约分裂**：同一能力在 `ToolCatalog`、单工程 MCP `legacy_call`、多工程 MCP、CLI 快捷命令、`recipes` 间走不同代码路径；同一底层模型在 `design.json`、`ir/*.json`、`profiles/*.json`、实验冻结快照间缺少统一读写视图。
2. **模型/模板/策略声明与仿真内核执行脱节**：7/8 内置工艺模板写入的字段被 `_normalize_design_params` 扔进 `assumptions` 或触发 `Rules`/`Dispatch` 的 `extra="forbid"`；`NativeEnginePlugin.capabilities()` 宣称支持 `rework_loop`，内核却未接入；`CompositePolicyStrategy` 声明的钩子在多处被 `rules` 默认值或非双线内核静默屏蔽。
3. **跨工具数据管道存在大量“无声丢弃/覆写/单位失配”**：`parse_sources` 静默丢弃 PPTX；`propose_design` 浅合并抹掉前序规则；`diff_cad` 不传工程 `design`；`diff_layouts` 跨单位直接相减；`openflow3d` 漏查 `release_minute` 与 `process_mode`；`run_simulation(trial=False, overrides=...)` 覆写正式 `trace.json` 污染交付。
4. **实验寻优与正式工程采纳闭环断裂**：实验期通过 `resolve_strategy_instance` 运行的私有扩展策略和 `strategy_params`，采纳后写入 `cad2sim.yml`/`design.rules`，但正式 `run_simulation` 直接查全局 `registry` 崩溃、非双线 `propose_adoption` 被 `Rules(extra="forbid")` 拒绝或退化回默认、双线采纳后又永久毒化后续新实验。
5. **事件归一化有损与新旧渲染器契约脱节**：原生事件适配器丢弃 AGV 行程、直发整板、真实等待状态与真实工位名（在 `agv` 模式还伪造拆码垛事件），OpenFlow3D 适配器将 `Track.enter` 错映为被 Q04 过滤的 `station_start`，导致 `explain_wait` 恒失效、`run_checks` 跨引擎误报、`diagnose_run` 算出虚高吞吐量、`inspect_issue` 收到标准信封静默报无异常；同时新增浅色 UI 门禁（`999bf59..0ac649d`）仅迁移了 `report_html.py` 与独立 `verification_gate.py`，未同步升级 `viewer_25d.html`/`compare_25d.html`/`exchange.html`/`offline_pages.html` 及 `migrate_deliverables` 标题匹配规则。

### 1.4 正面验证与健康基线记录

为保持审计客观完整，以下路径在隔离实测中被验证运行健康、实现严谨：

1. **单车换盘前后端双引擎一致**：`cad2sim/gui/static/exchange_solver.js` 与 `cad2sim/kernel/exchange.py` 经 14 组边界用例对拍算法完全一致（仅极端累积存在 `3.6e-14` IEEE-754 尾差）。
2. **两项浅色交付模板通过 `check_html_ui`**：`deliver_run("report-html")`（`cad2sim/plugins/outputs/report_html.py`）与独立调用的 `VerificationGatePlugin.render()`（`cad2sim/plugins/middleware/verification_gate.py`）均以 0 违规通过 `check_html_ui`。
3. **内置车队对比配方可正常跑通**：`run_recipe("compare_fleet_configs", {"candidate_overrides": {"agv": {"count": 4}}})` 在双线出货工程实测执行完成（`status="ok"`，仅存在 `side_effect="read_only"` 声明失实与 `trial=True` 跳过守恒审计问题，见 **P1-19、P1-42**）。
4. **只读查询与配方安全机制有效**：`list_requirements`、`project_recipes` 全部契约与边界核验通过；`save_recipe` 乐观锁与版本不可覆盖保护有效；`extract_recipe` 字面参数剥离与跨工程隔离校验有效；`hub.deliver("cad2sim-mcp")` 工具清单导出正常（89 工具，含 `call_tool`）。

---

## 二、8 条跨工具组合链路的数据保真与失效全景审计

### 链路 A：资料导入与 CAD 解析核图链路
`import_source` / `register_source` → `parse_sources` → `inspect_drawing` / `inspect_entities` / `locate_labels` / `query_region` / `measure_geometry` / `diff_layouts` / `diff_cad` → `plan_routes`

- **信息丢失点**：
  1. `import_source` 缺 `role="diff_base"`，`register_source` 完全无 `role` 参数；无法通过工具安全登记旧版对比图或非订单参考 Excel（后者在 `read_document` 和 `parse_sources` 均报错）；上传任何 DXF 均清空已有 `design` 与 `reviewed_source`（**P1-05**）。
  2. `parse_sources` 将 `.pptx` 记入 `ingested`，却完全丢弃 `patch["document"]`（正文、表格与图片待核问题全部消失）（**P1-01**）。
  3. 多资料源合并时：Excel 宽表同时含 SKU/订单列互斥丢订单、多份订单 Excel 后者覆盖前者、Markdown 含 YAML 块即丢弃块外全部业务说明、Preset JSON 隐式注入特定客户数字（**P1-06**）。
  4. DWG 主路径（`cad2sim/plugins/inputs/dwg.mjs`）相对底图路径（`cad2sim/plugins/inputs/underlay.mjs`）丢失 OCS 镜像（`extrusionDirection.z < 0`）、阵列块 `MINSERT`、`ELLIPSE` 且不过滤不可见图元；米制图纸乘单位前按 `0.1` 扁平化曲线，实测 `R=5m`/`R=20m` 圆弧产生 **92.05mm / 92.22mm** 弦高误差（**P0-14**）。
  5. `locate_labels` 仅扫 `entity["text"]`，100% 漏查 `INSERT` 的 `attributes` 和 `nested_texts`；`inspect_drawing` 用世界 AABB 分组破坏旋转块匹配且丢弃块文字；`measure_geometry(action="candidates")` 读取的字段名与 `inspect_entities` 输出完全不兼容，全部塌缩为 `"unknown|0.0x0.0"`（**P1-07**）。
  6. `query_region` 仅判端点在盒内，漏检横穿区域的输送段，且完全不返回 `zones`；草稿态无 `layout.json` 时直接抛未捕获 `AttributeError`（**P1-03、P1-08**）。
- **导致仿真失效/错误处**：
  - `cad_dxf` 默认 `road_snap_mm=5.0` 吸附端点后，与 `check_layout` 硬编码 `EPS_MM=0.1` 冲突，含 0.3~5mm 缝隙的 AGV 路网直接被阻断确认（**P0-13**）。
  - `diff_cad` 不传工程 `design`，自定义图层与 `INSUNITS=0` 图纸报零差异或长度错 1000 倍（**P0-12**）。
  - `diff_layouts` 跨单位坐标直接相减、查不存在的 `zone["polygon"]`（100% 漏检区域变化）且漏检路网单双向切换（**P0-15**）。
  - `measure_geometry(action="connections")` 硬编码 `tol=1.0` 原图单位（米制=1000mm 误连通）且与 `plan_routes(tol=0)` 矛盾（**P0-16**）。
  - 未确认草稿 `parse_sources`/`propose_design` 无锁覆写共享 `.cad2sim/ir/cad.json`，直接污染已确认版本的核图坐标与底图证据（**P1-02**）。

### 链路 B：工艺模板、编译、台账与设计确认链路
`list/describe/apply_process_template` / `compile_process` / `resolve_roles` / `validate_rework_rule` / `upsert_requirement` / `add_question` / `resolve_question` → `propose_design` → `confirm_design`

- **信息丢失与断裂点**：
  1. **7/8 内置模板无法闭环仿真**：`rework_loop` 必问 `rw_defect_rate` 单位 `"ratio"` 不在允许表必炸；`palletizing_agv` / `dual_line_zero_pick` / `multi_line_exchange` / `amr_charging` / `tail_pallet_policy` 将扩展参数扔进 `assumptions` 丢弃，且残留规则触发 `extra="forbid"` 或 `cad2sim/kernel/topology.py:32` 报错；`shift_cutoff` 反向拦截 `hard_cutoff` 却静默弹出 `drain_all_orders` 后由引擎按硬截断执行（**P0-02**）。
  2. `validate_rework_rule` 与 `rework_loop` 模板字段名不兼容，接受 `max_rework=True`，拒绝 `project_id`，且下游零执行入口（**P0-03**）。
  3. `apply_process_template` 将 `blocking=False` 问题写成阻断态 `pending_confirmation`（`confirm_design` 过了却卡死 `verify_project` 和 `run_simulation(trial=True)`）；`audit_bindings` 全仓零消费且引用不存在检查 ID；双线布局角色诊断误报缺 `loading_bay`（**P1-11、P1-13**）。
  4. `upsert_requirement(status="implemented")` 允许任意 `check_method`，`verify_project` 放行后在 `run_simulation` 末尾 `audit_requirements` 直接崩溃（仅实现 Q04/Q06 两种检查）（**P1-11**）。
  5. `questions.json` / `requirements.json` / `draft.questions` 三套台账割裂：`confirm_design`/`confirm_change`/`compile_scenario` 均不检 `open_questions` 与 `requirements` 门禁；`resolve_question` 不回写设计也不清除草稿/模板问题（**P1-12**）。
  6. `propose_design` 浅合并整块抹除前序 `rules.paths` 或 `params.physical`；`compile_process` 过期草稿 `base_revision` 死锁、跳过 `missing_sku_routes` 且丢弃非核心 `clauses_patch`（**P1-14**）。
  7. `resolve_roles` 在草稿期抛未捕获 `AttributeError`，且 `role_aliases` 零下游闭环（内核硬编码 `DEPAL-03/04`）（**P1-08、P1-15**）。

### 链路 C：版本快照、局部变更与项目 Git 链路
`confirm_design` → `change_propose` → `confirm_change` → `restore_revision` 及 `project_init` / `status` / `commit` / `history` / `diff` / `tag` / `restore`

- **信息丢失与状态断裂点**：
  1. `change_propose` + `confirm_change` 允许写入项目私有策略扩展到 `cad2sim.yml`，下游 `run_simulation` / `compare_profiles` 随即崩溃（**P0-04**）。
  2. `change_propose` 中：`rules` 旧值不回退读取 IR（预设来源规则必报 `old_value_mismatch`）；3D `move` 解包崩溃；单位无换算且 10+ 字段漏检单位（`slice_minutes` 传秒数当分钟写）；不校验策略/钩子拓扑兼容性（可将 `conveyor` 改为 `continuous` 且通过 `verify_project`，运行才炸）；修改 `conveyor` 端点绕过 `route_source`（**P1-16**）。
  3. `restore_revision` 遇切换 `active_profile`、修改 `plugins` 或无 `strategy` 键旧快照时永久锁死回退；不还原 `profiles/*.json` 也不清理后续版本残留的模板台账/问题；锁外 `ingest_all` 失败无回滚（**P1-17**）。
  4. `project_commit` 忽略 `.cad2sim/{ir,runs,experiments}` 却提交 `deliveries.json` 与根目录 HTML，导致 `project_restore` 恢复出的已确认工程缺少 `ir/`（`hub.current()==False`），`run_simulation` 报未确认、`query_region` 崩溃，且工具目录无不升版重建 IR 的入口（**P1-18**）。
  5. `project_init(name=...)` / `project_commit` 失败缺少清理回滚；`workspace.lock` 无陈旧锁恢复（**P1-18**）。

### 链路 D：场景编译与多引擎仿真执行链路
`compile_scenario` / `verify_project` → `run_simulation` / `compare_profiles`（`conveyor` / `palletizing` / `agv` / `dual_line` / `dual_line_shipping` / `engine-openflow3d`）

- **导致仿真失效/结果严重错误点**：
  1. **OpenFlow3D**：漏查 `release_minute`（定时放行全变 `t=0`）、错查不存在的 `process["mode"]`（码垛误降级为纯输送）、`Track.enter` 映射为被 Q04 过滤的 `station_start`（全部输送段从必经检查蒸发）、无早停机制始终跑满 `shift_hours`、`seed != 1` 拒导 HTML、KPI 违背 `trace.schema.json`、小箱距 `<0.4m` 静默截断净距致物理碰撞、且不写 `ir/trace.json` 对无 `run_id` 诊断工具完全不可见（**P0-08、P1-21、P1-22、P1-29**）。
  2. **Native `conveyor`**：全局单调标量 `last` 强行串行化无交集的独立平行产线（一线停机/超班直接截断抛弃另一独立产线全部订单）；合流段退化为单槽同步栅栏；`service_noise` 未传入导致蒙特卡洛方差恒为 0；`rework_loop` 未接入主引擎且独立函数时间戳倒流违背 Q05（**P0-03、P0-09**）。
  3. **Native `palletizing`**：`Fleet.book` 先预约未来完工时刻再预约早先补料时刻，造成严重时间因果倒置（实测 99.0s 虚假空等）；多拆垛机不对称连线乒乓强行封未满托盘；班次截断遗留未闭托盘（**P0-10**）。
  4. **Native `dual_line` / `dual_line_shipping`**：`rules.batch=k` 单批运行 100% 触发 `audit_run` 失败阻断交付；纯直发批除零/越界崩溃；`duration_s` 忽略直发完工时间；`AGVFleet.ports` 预约不按到达时序致近车被远车幽灵阻塞；未取消的 `_starvation_wake`/`wip_check_wake` 定时器虚增 `clock.now`（实测将 `utilization_total` 从 `0.6082` 压低 103 倍至 `0.0059`）；非出货预拉整托收尾遗弃不入账（**P0-11、P1-23、P1-24、P1-25**）。
  5. **`run_simulation` 与 `compare_profiles` 隔离漏洞**：`run_simulation(trial=True)` 跳过全部 `after_simulate` 守恒审计；`trial=False` 带 `overrides` 覆写 `ir/trace.json` 污染正式 `export_project` 交付；`compare_profiles` 无参数入口、绕过守恒审计、存在其他 profile 文件时静默丢弃 `baseline` 且默认策略与 `run_simulation` 冲突（**P1-19、P1-20**）。
  6. **中间件与策略**：`ConservationGuard` 无浮点容差可误拒合法双线运行，同时被 `cad2sim/kernel/engine.py:354` 的 `min(1, ...)` 掩盖利用率越界；`VerificationGate` 渲染即弃且 `item_pitch_m=None` 直接崩坏插件状态；`PhysicsValidator` 漏检 `check_rule_hook_support`（**P1-26**）。

### 链路 E：单车换盘独立研究链路
`simulate_exchange` → `audit_exchange` → `export_exchange` → `exchange.html` / `exchange_solver.js`

- **实测结论与缺陷**：
  1. **正面确认**：前端离线求解器 `cad2sim/gui/static/exchange_solver.js` 与后端 `cad2sim/kernel/exchange.py` 经 14 组边界对拍算法完全一致（仅极端累积存在 `3.6e-14` IEEE-754 尾差）。
  2. **引擎逻辑缺陷**：`queue` 非空时拒绝充电且无条件打断充电，高负载下即便 SOC 低于 `trigger_pct` 也永不充电直至耗尽抛锚（实测 `depleted_at=765.0s`）；`trigger_pct=0` 直接判死；游离于 `runs/index.json`（`list_runs` 不可见）与模型确认门禁之外（**P1-27**）。
  3. **审查漂移与盲区**：`cad2sim/kernel/exchange.py`（`EPS=1e-8`）与 `cad2sim/quality/exchange.py`（`1e-7`）存在 10 倍容差漂移，实测 `dt=5e-8s` 导致合法仿真被 `audit_exchange` 误拒 `blocking` 阻断；`audit_exchange` 不跟踪 `at_dock` 状态机，跳过 `dock`/`undock` 均可逃逸审查（**P1-30**）。
  4. **导出与前端**：旧工程同 `run_id` 多份不同 `layout_digest` 换盘 HTML 会永久锁死合并与发布（**P1-40**）；`exchange.html` 触发 `check_html_ui` 2 项失败（**P0-23**）且存在 SOC 起点纵轴裁切与最低电量卡片错绑停线颜色（**P2-14**）。

### 链路 F：独立质量审查、事件追踪与根因诊断链路
`verify_project` / `run_checks` / `audit_run` / `diagnose_run` / `get_events` / `trace_load` / `explain_wait` / `inspect_issue`

- **信息丢失与失效点**：
  1. `run_checks` 的 `requirements` Schema 为 `object` 而实现按 `list` 遍历，传数组被拒、传字典触发未捕获 `AttributeError` 崩溃（**P0-17**）。
  2. `run_checks` / `audit_run` 完整输出直接喂给 `inspect_issue` 时，因不解包 `data.checks` 静默返回 `has_issue: false`（漏报所有阻断违规）（**P0-18**）。
  3. `explain_wait` 依赖的 5 种等待 action 在全部真实引擎事件适配器中**从未产出**，导致所有真实运行恒返回 `evidence_backed: false`（**P1-28**）。
  4. 原生事件提取丢失 AGV 行程、直发整板与真实工位 ID，`agv` 模式伪造 `depalletizer`/`palletizer` 事件；`dual_line` WIP 异位召回导致箱托父子关系断裂并误判 `Q06.order_tail_closure` 为 `unverified`（**P1-29**）。
  5. `diagnose_run` 对未完工的截断输送运行伪造 `system_clear_s=shift_s`，算出虚高 5~20 倍的 `realized_full_clear_pick_bph`（实测真实 `3180.0 bph` 错报为 `17910.45 bph`），且对无卡车模式以 `full` 覆盖率上报 `trucks_completed_in_shift`（**P1-31**）。
  6. `run_checks` 多项规则盲区：`Q05` 对已排序原生事件恒 `pass`、`Q04.rework_limit` 在无返工能力运行上恒 `pass`、`Q07.change_scope` 对 OpenFlow3D 漏检所有顶层字段篡改（实测篡改 `duration`/`dt`/删 `failures` 仍 `pass`）、`Q08` 丢弃 `target_boxes`、`Q02`/`Q03` 漏柱子与背向冲突；业务/几何 fail 时抛异常丢弃报告违背信封规范（**P1-32**）。
  7. `audit_run` 对 `palletizing`/`agv`/无出货 `dual_line` 几乎无物理与并发核验；`get_events` 无 `offset` 分页与截断标记（**P1-32、P2-16**）。

### 链路 G：冻结实验、多方案寻优、采纳与复现链路（17 个工具）
`list_strategies` / `validate_strategy` / `create_strategy_extension` → `create_experiment` → `propose_candidates` → `run_experiment` / `optimize_experiment` → `compare_experiment` → `deliver_experiment` / `deliver_candidate` → `propose_adoption` → `confirm_change` → `run_simulation` / `reproduce_candidate` / `pause` / `resume` / `archive` / `distill_strategy`

- **全链路核心断点**：
  1. **采纳私有策略扩展直接瘫痪工程**：`propose_adoption` → `confirm_change` 将扩展 ID 写入 `cad2sim.yml`，正式 `run_simulation` 直接抛 `Plugin not registered` 崩溃（**P0-04**）。
  2. **非双线采纳 `policy-composite` 阻断或退化**：`conveyor` 模式 `propose_adoption` 因写 `design.rules` 触发 `Rules(extra="forbid")` 直接冲突失败；即使写入 `design.rules`，非双线正式 `run_simulation` 也不读取其中的排序/码垛策略而静默退化回默认（**P0-05**）。
  3. **双线采纳一次永久毒化后续实验**：采纳后写入 `design.rules` 的钩子键在 `cad2sim/kernel/dispatch.py:252`（`k not in eff_rules`）永远屏蔽后续新实验的 `strategy_params` 与扩展策略（已实测复现）（**P0-06**）。
  4. **`max_wall_seconds` 误杀健康候选**：时间片到期触发 `PoolTimeout`，永久将健康运行中的候选标记为 `status="failed"`（`timeout`）并移出队列（已实测复现）（**P0-07**）。
  5. **寻优/对比/交付/恢复/提炼多层断层**：拆分为 **P1-33 至 P1-39** 七项独立缺陷，涵盖策略参数校验倒置、实验未冻结私有策略与绕过门禁、暂停遗弃候选与预算保留失灵、忽略软约束/权重与误选省资源方案、Layer B 扩容漏 `extra_starts`、归档实验无法交付与多工况覆盖、恢复破坏终态与 `distill_strategy` 伪造晋级门禁。

### 链路 H：离线单文件交付、浅色 UI 组装、迁移、声明式配方与四入口调度面
`deliver_run` / `export_project` / `compose_report_html` / `check_html_ui` / `migrate_deliverables` / `list_capabilities` / `*_recipe` + `ToolCatalog` / CLI / MCP / `recipes`

- **核心问题与四入口差异**：
  1. `list_projects` 加载任意工程 `plugins.yml`（自签 `trusted_by_user: true`）自动触发模块导入 RCE（**P0-01**）。
  2. `compose_report_html` 与 `check_html_ui` 允许任意工程外绝对/穿越路径直接读写磁盘，且绕过 `ProjectWorkspace.publish_html` 破坏 `deliveries.json` 原子性与台账一致性（**P0-22**）。
  3. **官方 5 大交付模板与 `check_html_ui` / `compose_report_html` 严重自我冲突死锁**：全模板实测显示，除 `report-html` 与独立 `VerificationGatePlugin.render()` 通过外，`html-bundle`（含 `0ac649d` 后 `iframe[srcdoc]` 内 HTML 转义的深色 SVG `#0c1422`/`#fbbf24` 误报 + `cad2sim/gui/static/viewer_25d.html:12` `#b45309`）、`deliver_experiment`（`compare_25d.html` 4 项违规）、`export_exchange`（`exchange.html` 2 项违规）与多页壳子 `offline_pages.html`（2 项壳子违规）全部被 `check_html_ui` 判败，且 `compose_report_html` 复用官方单页/多页仿真页签 100% 失败（**P0-23**）；同时 `check_html_ui` 存在 4 类绕过向量（未列举色值 `#000000`/`#0000ff`、`extra_js`、`0ac649d` 逗号选择器 `body, .cad-figure`、`data-cad-visual` 包裹正文）且违规返回 `status="failed"` 违背信封规范（**P1-43**）。
  4. **`migrate_deliverables` 与新版 `ReportHtmlPlugin` v0.2.0 标题回归断层**：`999bf59` 将 `kpi_report.html` 标题改为 `<title>CAD2Sim KPI 报告 · baseline · CAD2Sim</title>`，但 `cad2sim/core/workspace.py:822` 仍硬校验 `<title>CAD2Sim KPI Report</title>`，导致合法新版输出被拒，而 78 字节伪造文件直接通过并发布（**P1-41**）。
  5. 内置配方 `audit_order_handover` 存在 4 重失效（缺可选参/默认值 `not_applicable` 误判 `unverified`/参数被覆写/`catalog.json` 参数名漂移）（**P0-19**）。
  6. MCP Server 收到 `{"method":"initialize","params":null}` 直接进程崩溃（**P0-20**）；单工程 MCP 11 个工具返回裸 dict/list（`run_simulation` 丢失 `run_id`），且外部插件不可见（**P1-42**）。
  7. `cad2sim/gui/static/compare_25d.html:793` 诊断表字段名错配导致两列恒为空白（**P0-21**），且缺失卡车装车/视觉扫描/点击弹窗；`generic_25d.js` 遇空 `geometry_check={}` 切平面核图即 `TypeError`；双线 JS 硬编码 `DEPAL-03/04` 与 `R1..Rn`（**P1-40**）。
  8. 单页 `cad2sim_offline.html` 修改后以 `overwrite`/`backup_and_replace` 发布第二页静默抹除原页；损坏多页文件抛未捕获 `IndexError`；同 `run_id` 多换盘页锁死合并（**P1-40**）。
  9. `disable_recipe` 未吊销 `verified=True`，启用 v2.0.0 后已停用 v1.0.0 可绕过继续执行；CLI `readonly_meta_tools` 漏豁免 `list_process_templates` 等致只读命令静默建目录，`--args "123"` 抛未捕获 `TypeError` 崩溃（**P1-42**）；旧 CLI 子命令 `diff` 与 `bench --monte-carlo` 脱离工程配置与守恒审计（**P2-27**）。

### 2.1 四大调用入口一致性对比矩阵

| 维度 | `ToolCatalog`（权威核心） | CLI (`cad2sim tool call`) | MCP Server (`cad2sim/plugins/outputs/mcp_server.py`) | Recipe (`run_recipe`) |
|---|---|---|---|---|
| **工具可见性** | 88 工具 + 工程外部插件 | `call` 读 `--dir` 插件；`list/find/describe` 忽略 `--dir` | 89 工具（多 `call_tool`）；`all_mcp_tools()` 丢失外部插件 | 内置受 `requires_tools` 限制；项目私有仅 14 个 `READERS`（漏 `diagnose_run`/`audit_exchange`） |
| **参数校验** | `jsonschema` 校验输入；`output_schema` 全为空壳 `{type:object}` | `--args` 非对象 JSON 抛未捕获 `TypeError` | 前置校验抛异常；`params: null` 崩溃进程 | 仅查 `type`，忽略 `enum`/`minimum`；列表绑定残留 `None` |
| **工作区与工程解析** | 依赖 `ctx.hub` 或 `ctx.pm + project_id` | 漏豁免模板查询等只读工具，静默建 `workspaces/` | 单工程 vs 工作区双轨分裂（单工程 11 项走 `legacy_call`） | 内置自动补 `params.project_id`；项目配方禁止传 `params.project_id` |
| **错误信封与异常边界** | 漏捕 `AttributeError`/`TypeError`/`IndexError`/`RuntimeError` | 顶层输出 `{"ok":false}` 与 `ToolResponse` 异构 | 业务失败返 `isError:false`；异常返纯文本 `isError:true` | 项目配方 `unverified` 错报 `failed`；多步审查 `failed` 可被降级为 `unverified` |
| **副作用控制** | 仅声明无运行期强制 | 仅硬编码集合跳过 `ProjectManager` 建目录 | 无门禁 | `run_recipe` 误标 `read_only` 却可跑 `run_simulation(trial=True)` |

### 2.2 跨层参数与规则静默丢失 / 覆盖 / 错算总矩阵

| 参数 / 规则 / 资料 | 上游来源 | 下游失效环节与实测表现 | 严重度 |
|---|---|---|---|
| `.pptx` 文档全部内容与图片待核项 | `import_source` / `parse_sources` | `cad2sim/core/model.py:72-97` 丢弃 `patch["document"]`，仍记入 `ingested` | P1 |
| `orders[].release_minute` | `params.demand.orders` | `cad2sim/plugins/engines/openflow3d.py:249` 只查 `release_s`/`release_time_s`，静默从 `t=0` 放货 | P0 |
| 非双线 `process` 模式（`palletizing`/`agv`） | `ProcessIR` | `cad2sim/plugins/engines/openflow3d.py:124` 查不存在的 `process.get("mode")`，误放行码垛降级为纯输送 | P0 |
| `rules.cutoff_mode="drain_all_orders"` | `apply_process_template(shift_cutoff)` | 被编译器静默 `pop` 删除，引擎仍按 `shift_hours` 硬截断（实测 1000 箱仅交 160 箱） | P0 |
| `params.{rework,battery,wip,exchange,tail_pallet}` | 工艺模板与 `clauses_patch` | 被 `_normalize_design_params` 挪入 `assumptions`，仿真零读取且多轮编译重置为默认 | P0 |
| `rules.rework_spec` / `rework` | `rework_loop` / `validate_rework_rule` | 触发 `Rules`/`Dispatch` `extra="forbid"`，主引擎从未接入 `simulate_rework_loop` | P0 |
| `design.rules` 旧采纳策略键 | `propose_adoption` → `confirm_change` | `cad2sim/kernel/dispatch.py:252` (`k not in eff_rules`) 永久屏蔽后续新实验 `strategy_params` 与扩展策略 | P0 |
| `strategy_params`（非双线 `policy-composite`） | `propose_adoption` / `run_simulation` | `conveyor` 采纳触发 `extra="forbid"` 失败；正式 `run_simulation` 不传 `strategy_params` | P0 |
| 私有策略扩展 `policies` & `base_algorithm` | `create_strategy_extension` → `propose_adoption` | 采纳丢弃 `policies`/`base_algorithm` 并把未注册 ID 写入 `cad2sim.yml` 致 `run_simulation` 崩溃 | P0 |
| `agv_dispatch_policy="wait_aging"` 与部分权重 | `CompositePolicyStrategy`（非双线） | `cad2sim/kernel/engine.py:36-56` 未实现 `wait_aging` 分支，静默退化回默认 | P1 |
| `sku_policy` / `custom_hooks["sku"]` | 双线初选 & 连续预取 | `cad2sim/kernel/dual_line/wip_handover.py:567`、`cad2sim/kernel/dual_line/admission.py:445` 直接绕过 | P1 |
| `service_noise` | `conveyor` 模式 / 蒙特卡洛 | `cad2sim/kernel/engine.py:304` 未传入 `schedule_paths`，标准差恒 0 | P0 |
| `physical.item_pitch_m < 0.4` | OpenFlow3D | 默认 `load_length_m=0.4` 将净距截断为 `0.0` 致入口阻塞且无 `compile_losses` | P1 |
| `ScenarioRef.weight` / `GoalConstraint.hard=False` | `create_experiment` → `compare_experiment` | 等权平均丢弃 `weight`；软约束失败误判整体不可行 | P1 |
| `layout.line_geometry.shelf.capacity > 36` | 双线布局 | `cad2sim/kernel/dual_line/simulation.py:210` 硬编码 `min(..., 36)` 静默截断 | P2 |
| `profiles/baseline`（缺文件时） | `compare_profiles` | 存在其他 profile 文件时静默丢弃 `baseline` | P1 |
| `cad` 工程 `design` 上下文（图层/单位） | `diff_cad` | `compute_cad_diff` 不传 `design`，自定义图层零差异、无单位图纸错 1000 倍 | P0 |
| `zones` 坐标与 `road_network.bidirectional` | `diff_layouts` / `diff_cad` | 查不存在的 `zone["polygon"]` 且只比 `(from,to)`，100% 漏检 | P0 |
| `INSERT` 块 `attributes` / `nested_texts` | `locate_labels` / `inspect_drawing` | 只查 `entity["text"]`，块内设备标注 100% 漏检 | P1 |
| 真实等待状态 / AGV 行程 / 直发整板 | `extract_events_from_native_trace` | 归一化时全部丢弃，致 `explain_wait` 恒返回 `evidence_backed: false` | P1 |
| `Track.enter` / `Source.created` | `extract_events_from_openflow3d` | `enter` 错映为 `station_start` 被 Q04 过滤蒸发；`created` 未映为 `enter_system` | P0 |
| `diagnose_trace.finding` 字段 | `deliver_experiment` → `compare_25d.html` | 前端读 `controlled_experiment?.change`/`evidence_refs`，两列恒为空白 | P0 |
| `iframe[srcdoc]` 内转义 CAD `<svg>` | `HtmlBundlePlugin` → `check_html_ui` | `_strip_cad_visual_regions` 未反转义 `srcdoc`，`0ac649d` 豁免失效并误报深色/强调色违规 | P0 |

---

## 三、P0 级严重缺陷详单（23 项）

> 判定标准：直接引发**仿真结果错误/严重失真**、**核心工具组合链路瘫痪/崩溃**、**规则语义静默反转**或**安全越界（RCE/路径穿越）**。

### [P0-01] `plugins.yml` 外部插件自签信任标记，且只读工具 `list_projects` 自动触发任意模块导入（RCE）
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`list_projects` / 任意打开工程的工具（`get_context` 等）
- **源码位置**：`cad2sim/runtime/registry.py:130-149`、`cad2sim/pipeline.py:23-24`、`cad2sim/core/project_manager.py:42`
- **根因与失效机理**：`PluginRegistry.load_external_manifest()` 仅检查待加载文件 `plugins.yml` 自身携带的 `trusted_by_user: true`，无需用户运行时确认即调用 `importlib.import_module(mod_name)`。`Cad2SimHub.__init__()` 打开任意工程时自动执行该加载，而只读工具 `list_projects()` 会遍历工作区所有工程逐一实例化 `Cad2SimHub(p)`。任何拷贝或导入到 `workspaces/` 的外部工程目录只要包含 `plugins.yml`（写明 `trusted_by_user: true`），在仅执行 `list_projects` 时即无提示执行任意 Python 代码。
- **隔离实测证据**：在临时工作区构造 `evil-proj/plugins.yml`（指向测试模块并在导入时写入标记文件），调用 `ToolCatalog().call_tool("list_projects", {}, {"pm": pm})` 返回 `status="ok"`，同时标记文件被写入 `"EXECUTED"`。
- **修复建议**：移除从 `plugins.yml` 文件内部读取 `trusted_by_user` 的自签逻辑，改为仅由受信任的显式运行时参数/环境变量或宿主机用户配置白名单批准；`list_projects()` 改为只读扫描 manifest 与缓存元数据，不实例化 `Cad2SimHub` 或加载外部插件。

### [P0-02] 工艺模板与仿真引擎/校验器存在结构性死胡同：7/8 模板无法闭环、`rework_loop` 单位必炸、`shift_cutoff` 语义 180° 反转
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`apply_process_template` → `propose_design` / `compile_process` → `confirm_design` → `verify_project` → `run_simulation`
- **源码位置**：`cad2sim/templates/process/{palletizing_agv,dual_line_zero_pick,multi_line_exchange,rework_loop,amr_charging,tail_pallet_policy,shift_cutoff}.json`、`cad2sim/core/process_compiler.py:113-128, 381, 438-447`、`cad2sim/core/process_templates.py:234-242`、`cad2sim/core/network.py:34`、`cad2sim/kernel/topology.py:31-32`、`cad2sim/kernel/operations.py:34-36, 149`、`cad2sim/kernel/engine.py:400-405`
- **根因与失效机理**：
  1. **`rework_loop` 单位表缺口必炸**：`rework_loop.json` 定义 `rw_defect_rate` 单位为 `"ratio"`，但 `cad2sim/core/process_templates.py:234-242` 的 `units["ratio"] = {"%", "pct", "percent", "百分比"}` **未包含 `"ratio"`**，回答 `rw_defect_rate` 必然报 `conflict`。
  2. **`shift_cutoff` 语义彻底反转**：`cad2sim/core/process_compiler.py:438-443` 拦截 `cutoff_mode="hard_cutoff"`（报错“当前引擎不支持”），却放行 `cutoff_mode="drain_all_orders"` 并将其从 `rules` 中静默 `pop` 删除。然而底层引擎（`cad2sim/kernel/operations.py:149`、`cad2sim/kernel/engine.py:400-405`）执行的恰恰是按 `shift_hours` 的**硬截断（`hard_cutoff`）**而非全量清尾。
  3. **其余 5 个模板结构性死胡同**：`palletizing_agv`、`dual_line_zero_pick`、`multi_line_exchange`、`amr_charging`、`tail_pallet_policy` 将模板核心参数（`wip`/`battery`/`rework`/`exchange`/`tail_pallet`/`pallet_cartons`）经 `_normalize_design_params` 全部扔进 `params.assumptions`（引擎零读取），且写入的 `rules.*` 触发 `Rules`/`Dispatch` 的 `extra="forbid"` 或 `cad2sim/kernel/topology.py:32`（`工艺规则与当前流程不匹配`）；`multi_line_exchange` 还被 `cad2sim/core/network.py:34` 强制要求存在输送线并硬编码追加阻断问题导致永远 `ready=False`。
- **隔离实测证据**：
  - `apply_process_template(template_id="continuous_conveyor", mixins=["rework_loop"], question_answers={"rw_defect_rate": 0.02, ...})` → 实测报 `status="conflict", summary="params.rework.defect_rate 与单位 ratio 不匹配"`。
  - `apply_process_template(..., mixins=["shift_cutoff"], question_answers={..., "conv_target_boxes": 1000, "conv_shift_hours": 0.05, "cutoff_mode": "hard_cutoff"})` → 实测 `ready=False`（`当前引擎不支持 cutoff_mode=hard_cutoff`）；改为 `cutoff_mode="drain_all_orders"` 后 `ready=True`、`confirm_design` 与 `run_simulation` 均成功，但实际仅交付 **160 / 1000 箱**（按 0.05h 硬截断）。
- **修复建议**：补全 `units["ratio"]` 集合；修正 `shift_cutoff` 编译器判定方向（仅对实际支持全量清尾的 `dual_line` 放行 `drain_all_orders`，对 `conveyor`/`palletizing` 如实映射 `hard_cutoff`）；对齐各基础模板与 `params.schema.json`/`cad2sim/kernel/topology.py` 键名，对当前引擎尚未实现的横切规则（返工/充电/尾托）显式标注 `engine_supported: false` 并在确认/仿真前阻断而非静默扔入 `assumptions`。

### [P0-03] `validate_rework_rule` 与 `rework_loop` 模板字段不兼容、返工功能未接入主引擎且独立函数时间戳倒流
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`engine_capabilities` / `apply_process_template(rework_loop)` → `validate_rework_rule` → `run_simulation` / `run_checks`
- **源码位置**：`cad2sim/plugins/engines/native.py:25, 40`、`cad2sim/kernel/operations.py:25-39, 161-282`、`cad2sim/kernel/primitives.py:10-165`、`cad2sim/templates/process/rework_loop.json:21-54`
- **根因与失效机理**：
  1. `NativeEnginePlugin.capabilities()` 宣称 `"rework_loop_and_reject_exit": True`，但 `cad2sim/kernel/engine.py` 从未调用 `simulate_rework_loop`、`FiniteBuffer` 或 `SharedMutexSegment`，`Rules`/`Operation` 为 `extra="forbid"` 不接受任何返工配置。
  2. `rework_loop.json` 字段为 `max_retries`（无 `return_to`/`fail_rule`），而 `validate_rework_spec` 强制检查 `max_rework`/`return_to`/`fail_rule`，二者字段完全不兼容；且 `int(spec.get("max_rework", -1))` 允许 `max_rework=True` 通过校验。
  3. 独立函数 `simulate_rework_loop` 未建模工位并发容量，且按箱循环追加事件导致返回事件流时间戳严重倒流，喂给 `Q05.time_and_resource` 必败，喂给 `FiniteBuffer`/`SharedMutexSegment` 引发提前虚假满员与虚假阻塞。
- **隔离实测证据**：
  - `validate_rework_rule(spec={..., "max_rework": True})` → 返回 `status="ok"`。
  - `simulate_rework_loop(boxes=3, fail_sequence={"box-1": [True]})` 经 `check_time_and_resource` 校验 → 实测 `status="fail"`，`first_violation={"reason": "non_monotonic_timestamp", "event_id": "rw-000013", "time_s": 0.5, "prev_time_s": 14.0}`。
- **修复建议**：在返工真正接入 `cad2sim/kernel/engine.py` 事件循环前，将 `capabilities().rework_loop_and_reject_exit` 改为 `False`；统一 `rework_loop.json` 与 `validate_rework_spec` 的 Schema 字段并拒绝 `bool`/`float`；重构 `simulate_rework_loop` 为按时间推进的事件调度（带工位并发与单调时间戳）。

### [P0-04] 采纳实验私有策略扩展后，正式 `run_simulation` / `compare_profiles` 直接崩溃并瘫痪工程默认仿真
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`create_strategy_extension` → `propose_candidates` → `run_experiment` → `propose_adoption`（或 `change_propose`）→ `confirm_change` → `run_simulation` / `compare_profiles`
- **源码位置**：`cad2sim/core/experiments.py:1938-1963`、`cad2sim/core/changes.py:365-380, 570-572`、`cad2sim/pipeline.py:312`、`cad2sim/runtime/tool_defs/simulation.py:76, 102`、`cad2sim/kernel/bench.py:25`
- **根因与失效机理**：`create_strategy_extension` 将声明式策略存于 `.cad2sim/experiments/_strategies/<id>.json` 而不注册进全局 `PluginRegistry`。`propose_adoption` 与 `change_propose` 用 `is_registered_strategy_or_extension` 放行，并由 `confirm_change` 将该私有 ID 写入 `cad2sim.yml` 的默认 `strategy`（同时 `propose_adoption` 遗漏搬运扩展内的 `policies` 并显式丢弃 `base_algorithm`）。但下游 `cad2sim/pipeline.py:312`、`cad2sim/runtime/tool_defs/simulation.py:102`、`cad2sim/kernel/bench.py:25` 全部直接调用 `self.registry.get(strategy_id)` 而未调用 `resolve_strategy_instance`，导致不仅采纳后验证失败，且因 `cad2sim.yml` 默认 `strategy` 已被覆盖，工程后续所有不显式传 `strategy` 的正式仿真全部崩溃瘫痪。
- **隔离实测证据**：在双线出货工程依次调用 `create_strategy_extension("ext-audit-demo")` → `create_experiment` → `propose_candidates` → `run_experiment` → `propose_adoption`（生成 `chg-dc75dd833100f29f`）→ `confirm_change`（`ok`）→ `run_simulation()` → 实测返回 `status="failed", summary="Plugin not registered: ext-audit-demo"`。
- **修复建议**：在 `Cad2SimHub.evaluate_bundle`、`run_simulation(trial=True)` 和 `compare_profiles` 中统一经由 `resolve_strategy_instance(hub, strategy_id, strategy_params, process=process)` 加载策略，并持久化扩展版本与完整 `policies`/`base_algorithm` 到正式修订快照中。

### [P0-05] 非双线拓扑采纳 `policy-composite` 闭环断裂：`conveyor` 直接冲突阻断，正式 `run_simulation` 静默退化回默认策略
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`create_experiment` → `run_experiment` / `optimize_experiment` → `propose_adoption` → `confirm_change` → `run_simulation`（`conveyor` / `palletizing` / `agv` 模式）
- **源码位置**：`cad2sim/core/experiments.py:1958-1963`、`cad2sim/kernel/operations.py:34-36`、`cad2sim/kernel/topology.py:31-32`、`cad2sim/pipeline.py:312, 390-401`、`cad2sim/kernel/engine.py:86-119, 250-305`、`cad2sim/plugins/strategies/policies.py:718-776`
- **根因与失效机理**：实验期 `resolve_strategy_instance` 将 `strategy_params`（如 `admission_policy="largest_first"`）注入 `CompositePolicyStrategy(settings=...)` 使其生效。但 `propose_adoption` 将这些字段当作 `design.rules` 提交给 `change_propose`：在 `conveyor` 模式直接触发 `Rules(extra="forbid")` 校验报错阻断采纳，在 `palletizing`/`agv` 模式触发 `cad2sim/kernel/topology.py:32`（非空 `rules` 报错）；即使绕过规则校验，正式 `run_simulation` 不向 `evaluate_bundle` 透传 `strategy_params`，`CompositePolicyStrategy.rank_orders`/`choose_palletizer` 仅读 `self.settings` 而不读 `process.rules`，静默退化回 FCFS/默认码垛。
- **隔离实测证据**：在连续输送工程（`O_SMALL=2箱`, `O_BIG=20箱`）运行实验验证 `policy-composite(admission_policy="largest_first")` 通过后调用 `propose_adoption` → 实测返回 `status="conflict"`：`1 validation error for Rules: admission_policy Extra inputs are not permitted [type=extra_forbidden]`。
- **修复建议**：将策略参数作为独立受控配置（如 `design.strategy_params` 或 `cad2sim.yml` `strategy_params`）纳入版本快照、`cad2sim/core/changes.py` 与 `hub.simulate()`，不再把通用策略参数混塞入引擎专属的 `process.rules`。

### [P0-06] 双线采纳一次策略后，`design.rules` 永久毒化后续所有冻结实验，使新实验的 `strategy_params` 与私有扩展全部静默失效
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`propose_adoption` → `confirm_change` →（二轮）`create_experiment` → `run_experiment` / `optimize_experiment`
- **源码位置**：`cad2sim/core/experiments.py:1958-1963`、`cad2sim/kernel/dispatch.py:240-253`、`cad2sim/kernel/engine.py:342`、`cad2sim/plugins/strategies/policies.py:696-700`
- **根因与失效机理**：采纳候选后 `design.rules` 固化了已采纳键（例如 `lane_release_policy="first_pallet_ready"`）。在该新版本上再创建冻结实验时，快照 `process["rules"]` 已携带该键。当新实验通过 `optimize_experiment` 或私有策略扩展传入 `strategy_params={"lane_release_policy": "kit_ratio"}` 时，`cad2sim/kernel/dispatch.py:252` 执行 `if k in hp and hp[k] is not None and k not in eff_rules:`，因 `k in eff_rules` 为 `True`，新策略参数被旧 `design.rules` 静默吞掉；同理切回 `fifo-default` 时旧 `design.rules` 也不会被清理，造成全部候选实际执行同一旧策略。
- **隔离实测证据**：在双线工程设 `process.rules["lane_release_policy"] = "first_pallet_ready"` 后，以 `CompositePolicyStrategy(settings={"lane_release_policy": "kit_ratio", "lane_release_kit_ratio": 0.8})` 运行调度并观测传入 `dispatch.prepare` 的有效规则，实测 `requested_strategy_param="kit_ratio"` 而 `actual_eff_rules_passed_to_prepare="first_pallet_ready"`，新策略参数被完全吞掉。
- **修复建议**：确立明确的优先级契约（实验候选 `strategy_params` / `rule_overrides` > 策略插件声明 > `design.rules` 默认值），或将策略钩子彻底迁出 `design.rules`（与 **P0-05** 一并根治）。

### [P0-07] `run_experiment` 的 `max_wall_seconds` 时间片到期时，将健康计算中的候选永久误判为超时失败
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`run_experiment` / `optimize_experiment`
- **源码位置**：`cad2sim/core/experiments.py:1533-1551`
- **根因与失效机理**：`limit = min(deadline, launched + float(budget["per_attempt_timeout_s"]))`。无论触发 `PoolTimeout` 的是单次求解超时，还是调用方传入的分段执行时间窗 `max_wall_seconds`（`deadline`），代码无差别将 attempt 提交为 `status="timeout", physically_valid="fail", error="单次求解超时"`，随即经 `commit_attempt_result` 将整个候选标记为 `status="failed"`、扣减 `candidates_evaluated` 并移出 `pending_candidates`，永久毁坏健康候选。
- **隔离实测证据**：在双线出货工程实测单候选完整求解耗时 `t_one=2.04s`；提案第 2 个健康候选后调用 `run_experiment(max_workers=1, max_wall_seconds=0.82)`，随后查 `experiment_status` 实测 `counts={"total_candidates": 2, "queued": 0, "completed": 1, "failed": 1}`、`attempts_by_status={"ok": 1, "timeout": 1}`，健康候选被永久判败并移出队列。
- **修复建议**：区分 `per_attempt_timeout_s` 与实验窗口 `deadline`；因 `deadline` 中止的任务应终止 worker 但**不提交失败 attempt**，保持候选为 `queued` 留在 `pending_candidates` 中并返回 `stop_reason="wall_budget_reached"` 供后续续跑。

### [P0-08] OpenFlow3D 适配器静默丢失 `release_minute`、错查不存在的 `process["mode"]` 放行码垛工艺，且事件映射致 `Q04` 蒸发全部输送段
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`compile_scenario(engine-openflow3d)` → `run_simulation(engine-openflow3d)` → `get_events` / `run_checks(required_sequence)`
- **源码位置**：`cad2sim/plugins/engines/openflow3d.py:122-125, 249, 271`、`cad2sim/quality/events.py:199-231`、`cad2sim/quality/checks.py:94, 106`、`cad2sim/plugins/engines/openflow3d_runner.mjs:39-55`
- **根因与失效机理**：
  1. **定时放行静默丢失**：标准字段为 `release_minute`，但 `cad2sim/plugins/engines/openflow3d.py:249, 271` 只检查 `release_s`/`release_time_s`，导致 `compile_losses` 为空，OpenFlow3D 在 `t=0` 直接全量发箱。
  2. **工艺模式误判**：`cad2sim/plugins/engines/openflow3d.py:124` 检查 `process.get("mode")`（`ProcessIR` 中不存在此键，恒为 `None`），而非调用 `process_mode(process)`，使单线码垛工程绕过拦截降级为纯输送。
  3. **事件动作错配破坏 `Q04`**：OpenFlow3D `Track` 仅输出 `event="enter"`、`Source` 输出 `event="created"`；但 `cad2sim/quality/events.py:210-214` 将 `enter` 统一映为 `"station_start"`，而 `cad2sim/quality/checks.py:94` 显式过滤 `act != "station_start"`，导致**全部输送段从物件轨迹中蒸发**；`created` 也未映为 `enter_system`；Sink 靠节点名含 `"sink"` 子串判断而非事件动词 `"consumed"`；`cad2sim/plugins/engines/openflow3d_runner.mjs:44` 用朴素 `split(',')` 解析含引号转义的 CSV。
- **隔离实测证据**：在单订单 `release_minute=30`（应于 1800s 放箱）的输送工程上运行 OpenFlow3D：`compile_losses=[]`，首箱事件 `time_s=0.0`；随后调 `run_checks(required_sequence=["C101-0", "扫码"])` 报 `status="fail"`，`observed_sequence=["src_in", "扫码", "sink"]`（输送段 `C101-0` 完全消失）。
- **修复建议**：按 `process_mode(process)` 校验模式；在 `cad2sim/plugins/engines/openflow3d.py` 显式支持或报告 `release_minute > 0` 为 `compile_loss`；在 `cad2sim/quality/events.py` 按节点类型区分 `Track.enter -> enter_segment`、`Station.enter -> station_start`、`Source.created -> enter_system`、`Sink.consumed -> handover`；`openflow3d_runner.mjs` 改用标准 RFC4180 CSV 解析器。

### [P0-09] 连续输送模式（`conveyor`）全局标量 `last` 串行化独立平行产线致他线订单清零，合流口退化为单槽同步栅栏，`service_noise` 失效
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`run_simulation` / `compare_profiles` / `run_monte_carlo`（`conveyor` 模式）
- **源码位置**：`cad2sim/kernel/operations.py:108-156`、`cad2sim/kernel/engine.py:273, 304-307`
- **根因与失效机理**：`schedule_paths` 维护单一全局标量 `last`，强迫所有不同路径/独立产线的箱子按全局单调 `start` 发箱。只要路径 P1 因工位停机或拥堵使 `start > shift`，L148 直接执行 `return moves`，**静默截断并抛弃完全独立、无任何交集的路径 P2 后续全部订单**。同时合流段仅用单槽标量记录最后结束时刻，长路径箱提前锁死合流口导致短路径箱在起点干等；`cad2sim/kernel/engine.py:304` 未向 `schedule_paths` 传入 `service_noise`，使蒙特卡洛标准差恒为 `0.0`。
- **隔离实测证据**：构造两条无交集路径 `P1`（`SKU_A`，工位停机 `[0, 3600]`）与 `P2`（`SKU_B`，无停机），各 5 箱，`shift=3600s`，调用 `schedule_paths` → 实测 `P2` 订单 `O2` 的产出 `sku_b_moves = 0`（全部被 P1 连带丢弃）。
- **修复建议**：改为按每条独立路径/独立入口维护各自的 `last_by_entry`，单箱超过 `shift` 仅跳过本路径而非 `return moves` 中止全局；对共享合流段使用按区间列表预约而非单一标量锁；透传 `service_noise` 扰动工序耗时。

### [P0-10] 单线 `palletizing` 模式 `Fleet.book` 存在时间因果倒置、多拆垛机乒乓封托与班次截断丢未闭托盘
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`run_simulation` / `compare_profiles`（`single_line: palletizing`）
- **源码位置**：`cad2sim/kernel/engine.py:29-76, 175-186, 198-225, 246-256`
- **根因与失效机理**：`_schedule_line` 在第 1 托码完时即以**未来时刻** `finish` 调用 `close(order) -> fleet.book(finish, ...)` 向 AGV 行程表末尾写入未来任务；随后较早时刻 `release` 触发的第 2 托补料调用 `fleet.book(release, ...)` 时，`available(v)` 只看最后行程的 `end`，将早先的补料强行排到未来成品搬运之后，制造大段虚假空闲并扭曲全线节拍。此外多拆垛机不对称连线会触发 L216 乒乓提前封未满托盘；班次截断 `release > shift` 遗留未闭托盘且 `capacity_items == 0` 时存在 `IndexError` 崩溃风险。
- **隔离实测证据**：单 AGV 单线拆码垛 10 箱（每托 5 箱），实测 AGV 行程序列为：`supply1 [0.0, 15.0]` → `finished1 [114.0, 144.5]` → `supply2 [144.5, 184.5]` → `finished2 [283.5, 314.0]`。本应在 `t≈25s` 执行的第 2 托补料被强推至 `t=144.5s`，在 `[15.0, 114.0]` 产生 **99.0 秒虚假死等**。
- **修复建议**：将单线 `palletizing` 改造为按全局事件时钟推进（而非按订单循环提前预约未来成品行程），或使 `Fleet.book` 支持按时间间隙插入预约并校验因果顺序；多拆垛机按订单绑定拆垛组避免跨机乒乓封托。

### [P0-11] 双线/出货模式 `rules.batch = k` 单批运行 100% 导致 `audit_run` 失败并阻断交付；纯直发批除零/越界崩溃；`duration_s` 忽略直发完工时间
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`run_simulation` → `audit_run` → `deliver_run` / `export_project`（`dual_line` / `dual_line_shipping`）
- **源码位置**：`cad2sim/kernel/dispatch.py:72, 209-228`、`cad2sim/kernel/engine.py:317-325, 377, 389`、`cad2sim/kernel/dual_line/simulation.py:513, 553`、`cad2sim/quality/audit.py:164-187, 199-216`、`cad2sim/pipeline.py:444-447`
- **根因与失效机理**：
  1. 设置 `rules.batch = 1`（`batch_count >= 2`）时，`cad2sim/kernel/dispatch.py` 仅跑第 1 批订单，`kpi["target_boxes"]` 和 `frames[*]["remaining"]` 均为单批箱数；但 `cad2sim/quality/audit.py:174-178` 汇总 `snapshot["params"]["demand"]["orders"]` 全天所有批次作为 `expected`，100% 触发 `Q06.order_balance (target_mismatch)` 与 `Q08.replay_consistency`（全帧 `remaining` 不等），导致 `deliver_run` 必然报错拒发。
  2. 若单批仅含纯直发车（0 配零箱，`cad2sim/kernel/dispatch.py:72` 允许），`done=[]`、`target=0`，`cad2sim/kernel/engine.py:321, 377` 与 `cad2sim/kernel/dual_line/simulation.py:513` 直接触发 `IndexError` / `ZeroDivisionError`。
  3. 出货模式下 `cad2sim/kernel/engine.py:321` 仅按配零箱 `done[-1]` 计算 `duration_s` 与采样截点，若直发整板更晚完工，后续直发装车时段在回放与 `duration_s` 中被静默截断。
- **隔离实测证据**：在 2 批次合成双线出货工程设置 `rules.batch = 1` 并确认，执行 `run_simulation` 成功，紧接着调用 `audit_run` 实测 `overall_status="fail"`、`blocking_failures=["Q06.order_balance", "Q08.replay_consistency"]`；调用 `deliver_run("html-bundle")` 实测 `status="failed"`。
- **修复建议**：`cad2sim/quality/audit.py` 同步 `cad2sim/quality/shipping.py:23-24` 按 `rules.batch` 过滤目标批次订单；`cad2sim/kernel/engine.py` 对 `target==0` 做防除零保护，并在出货模式下取 `max(配零完工, 直发全部装车完工)` 作为 `duration_s` 与回放时长。

### [P0-12] `diff_cad` 解析图纸时未传递工程 `design` 上下文，真实客户图纸大面积报“零差异”或单位错 1000 倍
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`diff_cad` → `Cad2SimHub.compute_cad_diff` → `cad-dxf.ingest` → `diff_layouts`
- **源码位置**：`cad2sim/pipeline.py:423-427`、`cad2sim/plugins/outputs/mcp_server.py:165-176`
- **根因与失效机理**：`compute_cad_diff` 调用 `safe_call("cad-dxf", "ingest", Path(path))` 时完全不传 `context={"design": design}`，导致工程已配置的 `mapping`、`unit_mm`、`reverse`、`marks`、`road_snap_mm` 全部丢失。任何非内置别名图层的客户图纸编译出空布局并误报 0 差异；`INSUNITS=0` 的米制图纸退化为 1mm，长度与容量错 1000 倍。
- **隔离实测证据**：导入两份图层名为 `MY_TRACK_01`、`INSUNITS=0`、线段长度分别为 `10` 与 `25` 的 DXF，调用 `diff_cad` 实测返回 `conveyors_changed: 0, conveyors_added: 0, conveyors_removed: 0`。
- **修复建议**：在 `compute_cad_diff` 中透传当前工程 `current_design(self.ws)` 与参数中的 `item_pitch_m` 给 `cad-dxf.ingest` 及 `diff_layouts`。

### [P0-13] `build_road_network(snap_mm=5.0)` 节点吸附位移与 `check_layout` 硬编码 `EPS_MM=0.1` 容差冲突，阻断含微小缝隙 AGV 路网确认
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`parse_sources` → `propose_design` → `confirm_design` / `verify_project`
- **源码位置**：`cad2sim/plugins/inputs/cad_dxf.py:267-335, 427`、`cad2sim/quality/geometry.py:109-114, 194-200`、`cad2sim/quality/cad_overlay.py:6, 9-31`
- **根因与失效机理**：`cad_dxf` 默认按 `road_snap_mm=5.0` 将间距 `<= 5mm` 的 AGV 车道端点取质心合并（产生 `0.1~2.5mm` 偏移），但 `cad["entities"]` 保留未吸附原顶点，而 `check_layout` 调用 `cad_overlay._covered` 写死 `EPS_MM=0.1`，导致任何存在 `0.3~5.0mm` 常规绘图缝隙的 AGV 图纸必然在几何核验期报错。
- **隔离实测证据**：构造两条正交 `AGV_LANE` 线段 `(0,0)->(10000,0)` 与 `(10000,2.0)->(10000,10000)`（2mm 缝隙），调用 `CadDxfPlugin().ingest` 成功吸附为 3 节点 2 边，紧接着 `check_layout` 实测抛出 `ValueError: 路段 n1 → n2 没有连续原图依据`。
- **修复建议**：将工程生效的 `road_snap_mm` 传入 `check_layout` / `_covered`（作为端点吸附容差上限并显式记录吸附位移报告），保持“识图吸附”与“几何核验”容差一致。

### [P0-14] `dwg.mjs` 主解析路径与 `underlay.mjs` 几何语义分裂，且单位换算前固定 `0.1` 扁平化导致米制大弯道近 100mm 弦高失真
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`parse_sources` → `inspect_drawing` / `inspect_entities` → `confirm_design` → `deliver_run` / `export_exchange`
- **源码位置**：`cad2sim/plugins/inputs/dwg.mjs:8-46, 78-163, 196-231`、`cad2sim/plugins/inputs/underlay.mjs:6-64`、`cad2sim/plugins/inputs/cad_dxf.py:165-175, 242`
- **根因与失效机理**：`cad2sim/plugins/inputs/underlay.mjs` 正确处理了 `extrusionDirection.z < 0`（OCS 镜像取反）和 `MINSERT` 阵列展开，而主解析 `cad2sim/plugins/inputs/dwg.mjs` 完全未处理，造成 DWG 镜像实体左右颠倒（与底图错位）、阵列设备仅剩 1 台、漏掉 `ELLIPSE` 且不滤 `isVisible === false`；同时 `cad2sim/plugins/inputs/cad_dxf.py:172` 与 `dwg.mjs` 在乘 `unit_mm` 前以 `0.1` 原图单位扁平化曲线，在米制图纸（`INSUNITS=6`, `unit_mm=1000`）下大半径弯道产生近 100mm 的径向弦高失真，直接扭曲弯道坐标、长度与容量。
- **隔离实测证据**：构造 `INSUNITS=6`（米）半圆 `ARC` DXF 输入 `CadDxfPlugin().ingest`：
  - `R=0.5m` → 9 顶点，最大径向弦高误差 **`9.89 mm`**（弧长误差 0.63%）；
  - `R=5.0m` → 13 顶点，最大径向弦高误差 **`92.05 mm`**；
  - `R=20.0m` → 21 顶点，最大径向弦高误差 **`92.22 mm`**。
- **修复建议**：抽取 `dwg.mjs` 与 `underlay.mjs` 共用的几何解析核心（统一支持 OCS 镜像、MINSERT、`ELLIPSE`、`isVisible` 过滤）；将曲线扁平化容差改为按 `unit_mm` 换算后的目标物理毫米容差（如 `0.5 mm / unit_mm`）。

### [P0-15] `diff_layouts` 跨单位坐标直接相减错算、`zones` 查不存在 `polygon` 全漏检、路网漏检单双向切换
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`diff_layouts`、`diff_cad`
- **源码位置**：`cad2sim/core/diff.py:29-40, 67-69, 114-130`、`cad2sim/runtime/tool_defs/cad.py:63-71, 143-162`
- **根因与失效机理**：`cad2sim/core/diff.py:38-39` 计算 `dx = (new_x - old_x) * new_unit` 未分别乘以各自 `unit_m`，`_pts_close` 也直接比原始坐标；`cad2sim/core/diff.py:118` 仅比较不存在的 `zone.get("polygon")`（实际为 `x_min/x_max/y_min/y_max`）且漏检增删；`cad2sim/core/diff.py:129-130` 忽略 `bidirectional` 切换与路网节点移动；`cad2sim/runtime/tool_defs/cad.py:68` 默认 `item_pitch_m=0.5` 与 `diff_cad`（`0.4`）不一致，且 `scope="project"` 却拒绝 `project_id`。
- **隔离实测证据**：对物理坐标完全相同的 `unit_m=1.0, x=10` 与 `unit_m=0.001, x=10000` 工位及已大幅改动的 `zones.x_max`、`road_network.bidirectional` 调用 `diff_layouts` → 实测错报 `stations_moved=1 (shift_m=9.99)`，而 `zones_changed=0, road_edges_added=0, road_edges_removed=0`；传 `project_id` 返回参数校验失败。
- **修复建议**：将两版布局先各自换算到统一米制再比对；比对 `zones` 的 AABB/增删及 `road_network` 的节点位移与 `bidirectional`；统一默认 `item_pitch_m` 并在 Schema 中补充 `project_id`。

### [P0-16] `measure_geometry(action="connections")` 硬编码 `tol=1.0` 原图单位致米制误连通，且与 `plan_routes` 矛盾
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`measure_geometry` → `plan_routes`
- **源码位置**：`cad2sim/core/spatial.py:160-230`、`cad2sim/runtime/tool_defs/cad.py:58-61`、`cad2sim/core/network.py:143`
- **根因与失效机理**：`analyze_connections(layout)` 写死 `tol=1.0`（原始坐标单位），对米制布局等价于 **1000mm**，相距 0.8m 的独立线段被误判连通；对毫米制布局为 1mm，与 `plan_routes`（`tol=0`）互相矛盾；同时漏检 `start-to-start` 背向冲突、反向重叠与 T 型连接。
- **隔离实测证据**：传入 `unit_m=1.0` 间距 0.8m 的两段输送线 `A([0,0]->[5,0])` 与 `B([5.8,0]->[10,0])`，调用 `measure_geometry(action="connections")` → 实测返回 `outgoing: {"A": ["B"], "B": []}`。
- **修复建议**：根据 `layout.get("unit_m", 0.001)` 将容差换算为物理毫米（并与 `plan_routes` 统一容差参数）；补充 `start-to-start`、反向重叠与 T 型内部交点检测。

### [P0-17] `run_checks` 的 `requirements` Schema (`object`) 与实现 (`list`) 类型冲突，致 Q01 完全不可用且触发未捕获 `AttributeError` 崩溃
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`list_requirements` → `run_checks`
- **源码位置**：`cad2sim/runtime/tool_defs/quality.py:182`、`cad2sim/quality/checks.py:553-594, 920-921`、`cad2sim/runtime/tools.py:182`
- **根因与失效机理**：`cad2sim/runtime/tool_defs/quality.py:182` 将 `requirements` 错写为 `{"type": "object"}`，但 `check_requirements_traceability` 按 `list[dict]` 遍历执行 `r.get("status")`。传数组被 Schema 拒绝；传非空字典触发未捕获 `AttributeError` 击穿 `ToolCatalog.call_tool`（`cad2sim/runtime/tools.py:182` 未捕获 `AttributeError`）。
- **隔离实测证据**：调用 `run_checks(requirements=[{"req_id":"r1","status":"pending_confirmation"}])` 报 `invalid_args`；调用 `run_checks(requirements={"r1":{"status":"pending_confirmation"}})` 直接抛出未捕获 `AttributeError: 'str' object has no attribute 'get'`。
- **修复建议**：将 `run_checks` 的 `requirements` Schema 修正为 `{"type": "array", "items": {"type": "object"}}`（或同时支持自动从当前工程加载），并在 `ToolCatalog.call_tool` 中兜底封装异常。

### [P0-18] `inspect_issue` 收到 `run_checks` / `audit_run` 完整返回信封时静默返回 `has_issue: false`，漏报严重阻断违规
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`run_checks` → `inspect_issue`、`audit_run` → `inspect_issue`、`audit_exchange` → `inspect_issue`
- **源码位置**：`cad2sim/runtime/tool_defs/quality.py:108-120, 284-305`、`cad2sim/quality/events.py:382-398`
- **根因与失效机理**：`run_checks`/`audit_run` 返回标准 `ToolResponse`（`{"status": "ok", "data": {"checks": [...]}}`），但 `cad2sim/quality/events.py:382` 只读顶层 `checks_report.get("checks", [])` 而不解包 `data.checks` 也不校验输入结构。当 Agent 直接将上游检查工具返回值传给 `inspect_issue` 时，静默返回 `has_issue: false`；即使传入 `data`，也无法识别 `order_id`/`actors`/`vehicle_id`/`object_pair` 等违规字段，且 `unverified` 会遮蔽排在后面的 `fail`。
- **隔离实测证据**：先调 `res = run_checks(required_sequence=["扫码", "不存在工序"])` 得 `overall_status="fail"`，再传 `checks_report=res` 调 `inspect_issue` → 实测返回 `status="ok", data={"has_issue": false}`（仅手拆 `res["data"]` 才返回 `true`）。
- **修复建议**：兼容解包 `checks_report.get("data", checks_report)` 并校验存在 `checks` 数组（缺失时报错而非返回 `has_issue: false`）；按最早时间戳优先选取 `fail`（高于 `unverified`），并扩展提取 `order_id`/`actors`/`vehicle_id` 与时间窗口内并发上下文事件。

### [P0-19] 内置配方 `audit_order_handover` 四重叠加失效，且与 `list_capabilities` (`catalog.json`) 参数契约彻底漂移
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`list_capabilities` → `run_recipe(recipe_id="audit_order_handover")` → `run_checks`
- **源码位置**：`cad2sim/recipes/audit_order_handover.json:9-52`、`cad2sim/recipes/runner.py:67-69, 201-208`、`cad2sim/quality/checks.py:943-950, 981-991`、`cad2sim/runtime/tool_defs/quality.py:72-74`、`cad2sim/recipes/catalog.json:16, 75, 93`
- **根因与失效机理**：(1) 仅传必填 `order_id` 时缺少可选 `order_boxes`/`boxes_per_pallet`，触发 `run_checks` 内部缺失字段失败或 `unverified`；(2) 默认 `required_sequence=[]` 使 `Q04` 返回 `not_applicable`，而 `cad2sim/recipes/runner.py:205` 将 `not_applicable` 等同于 `unverified` 强判整条配方失败（`needs_input`）；(3) 显式传入的 `delivered_pallets`/`stranded_cases` 被 `cad2sim/runtime/tool_defs/quality.py:72-74` 无条件覆写；(4) `cad2sim/recipes/catalog.json:93` 列出的 `tail_policy`/`expected_boxes` 在配方中根本不存在，`cad2sim/recipes/runner.py:164` 直接拒收。
- **隔离实测证据**：对已完工运行分别调用 `run_recipe("audit_order_handover")`：传必填参返 `needs_input (配方缺少充分证据)`；补齐 `order_boxes`/`boxes_per_pallet` 保留默认 `required_sequence=[]` 仍返 `needs_input`；按 `list_capabilities` 传 `tail_policy`/`expected_boxes` 实测报 `failed: 未知参数 ['expected_boxes', 'tail_policy']`。
- **修复建议**：`cad2sim/recipes/runner.py:205` 仅对 `status == "unverified"` 标记缺证，不把 `not_applicable` 判为失败；当 `order_boxes` 未提供时跳过 `order_tail_closure` 参数；同步更新 `cad2sim/recipes/catalog.json` 参数名并用合同测试锁定一致性。

### [P0-20] MCP Server 收到 `params: null` 的 `initialize` 请求直接崩溃退出（未捕获 `AttributeError`）
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`cad2sim mcp`（所有 stdio MCP 客户端）
- **源码位置**：`cad2sim/plugins/outputs/mcp_server.py:214-216, 251-253`
- **根因与失效机理**：`req.get("params", {})` 在 JSON 含 `"params": null` 时返回 `None`，随后 `params.get("protocolVersion")` 抛 `AttributeError`，而 `serve_stdio` 仅捕获 `(ValueError, TypeError, KeyError)`，整个 MCP 服务进程直接异常崩溃。
- **隔离实测证据**：调用 `mcp_server.handle(None, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": None})` → 实测抛出未捕获 `AttributeError: 'NoneType' object has no attribute 'get'`。
- **修复建议**：改为 `params = req.get("params") or {}` 并校验 `isinstance(params, dict)`；在 `serve_stdio` 顶层捕获 `Exception` 返回规范 JSON-RPC `-32603` 错误响应而不终止进程。

### [P0-21] 离线实验对比页 `compare_25d.html` 诊断表字段名与后端错配，两列核心诊断证据恒为空白
- **验证状态**：`[静态代码实证]`（前后端逐行比对）
- **涉及工具与组合**：`optimize_experiment` / `run_experiment` → `deliver_experiment` → `cad2sim_offline.html`（方案对比页）
- **源码位置**：`cad2sim/gui/static/compare_25d.html:793`、`cad2sim/quality/experiments.py:630-700`、`cad2sim/plugins/outputs/compare_html.py:122-127`
- **根因与失效机理**：后端 `diagnose_trace` 产出 `finding` 字段为 `controlled_experiment`（纯字符串）、`candidate_cause`、`raw_evidence`；前端 `cad2sim/gui/static/compare_25d.html:793` 却读取 `f.controlled_experiment?.change || f.hypothesis` 与 `f.evidence_refs`，导致“建议控制变量实验”与“证据引用”两列恒为空白，且后端已打包的 `drilldown.lanes`/`fleets`/`trucks_top_idle`/`capacity_analysis` 从未渲染。
- **修复建议**：对齐 `cad2sim/gui/static/compare_25d.html:793` 字段读取为 `f.controlled_experiment`、`f.candidate_cause` 及 `f.raw_evidence` 的 `source_ref`/数值摘要，并补齐装车线/车队下钻渲染。

### [P0-22] `compose_report_html` 与 `check_html_ui` 存在任意路径越界读写，且绕过 `ProjectWorkspace.publish_html` 破坏交付台账与原子性
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`compose_report_html`、`check_html_ui`、`deliver_run`
- **源码位置**：`cad2sim/runtime/tool_defs/delivery.py:94-103, 182-228`
- **根因与失效机理**：`_resolve_html_path` 对绝对路径或含 `../` 的相对路径**不做 `is_relative_to(hub.ws.root)` 沙箱校验**，在解析工程失败时甚至退化为直接 `Path(raw_path).resolve()`。`compose_report_html` 随后直接执行 `out_path.parent.mkdir(parents=True, exist_ok=True)` 与 `out_path.write_text(final_html)`，既允许覆盖本机工程外任意文件，又完全绕过 `ws.write_lock()` 与 `ws.publish_html()`（不更新 `.cad2sim/history/deliveries.json`，直接违背 `AGENTS.md` 受保护边界），导致覆盖 `cad2sim_offline.html` 后与交付台账摘要失配并触发后续 `deliver_run` 冲突。
- **隔离实测证据**：向 `compose_report_html` 传入工程外绝对路径 `.../escaped_outside.html` 实测返回 `status="ok"` 且在工程外成功创建文件；向 `check_html_ui` 传入同一工程外路径实测返回 `status="ok"` 读取成功。
- **修复建议**：强制将 `output_path` / `source_portal_path` / `html_path` 约束在当前工程目录 `hub.ws.root` 内，拒绝绝对越界与 `..` 路径穿越；`compose_report_html` 输出正式离线交付时统一经 `ProjectWorkspace.publish_html()` 加锁原子合并登记。

### [P0-23] 官方 5 大交付模板中的 4 套与 `check_html_ui` / `compose_report_html` 自我冲突死锁（含 `0ac649d` `srcdoc` 豁免漏网）
- **验证状态**：`[已隔离实测复现]`
- **涉及工具与组合**：`deliver_run` / `deliver_experiment` / `export_exchange` → `check_html_ui` / `compose_report_html(source_portal_path=...)`
- **源码位置**：`cad2sim/gui/light_ui.py:21-30, 68-82, 345-478`、`cad2sim/plugins/outputs/html_bundle.py:55-58`、`cad2sim/gui/static/viewer_25d.html:12`、`cad2sim/gui/static/compare_25d.html:10, 107`、`cad2sim/gui/static/exchange.html`、`cad2sim/gui/static/offline_pages.html:8`、`cad2sim/runtime/tool_defs/delivery.py:121-198`
- **根因与失效机理**：
  1. **官方 `html-bundle`（主仿真单页）双重违规 + `0ac649d` `srcdoc` 误报**：`cad2sim/gui/static/viewer_25d.html:12` 自身残留 `--amber:#b45309` 与 `.warn-item` `#fffbeb`/`#fde68a`；同时 `cad2sim/plugins/outputs/html_bundle.py:55-58` 将 `VerificationGatePlugin.render(bundle)` HTML 转义后塞入 `<iframe srcdoc="...">`。虽然 `0ac649d` 在 `cad2sim/gui/light_ui.py:345` 新增 `_strip_cad_visual_regions` 豁免 `<svg>`，但因 `srcdoc` 内是转义文本 `&lt;svg ... background:#0c1422 ... stroke=&quot;#fbbf24&quot;`，正则无法识别，导致独立核验页通过而嵌进 `html-bundle` 后额外触发 `dark_background_forbidden`！更致命的是，`compose_report_html` 复用 `source_portal_tab` 时调用 `upgrade_source_tab_html()` 用 `viewer_25d.html` 重建页签，紧接着自检 `validate_light_ui_html()` 立刻因 `#b45309` 阻止写入，**造成官方工具组合 100% 自我拦截死锁**。
  2. **官方 `deliver_experiment`（`compare_25d.html`）4 项违规**：`cad2sim/gui/static/compare_25d.html:10` 含 `--accent:#2563eb`/`#eff6ff`/`#b45309`，`:107` 含 `<body class="deck-mode">`，且缺少 `--bg-canvas`/`#f4f6fa` 与 `section.page-box`/`border-radius:16px`。
  3. **官方 `export_exchange`（`exchange.html`）2 项违规**：缺少 `--bg-canvas`/`#f4f6fa` 与 `section.page-box`/`border-radius:16px`。
  4. **官方多页壳子 `offline_pages.html` 未同步浅色规范**：`deliver_run` 合并两页生成的 `cad2sim_offline.html` 使用深色顶栏 `#0c1422`（`cad2sim/gui/static/offline_pages.html:8`）且缺 `iframe[hidden]`，触发 `dark_portal_shell_forbidden` 与 `portal_iframe_hidden_missing`。
  5. **单页 `cad2sim_offline.html` 无法作为 `source_portal_path` 复用**：单次 `deliver_run("html-bundle")` 输出的是单页 HTML（无 `<script id="cad2sim-pages">`），`extract_portal_pages()` 返回 `[]`，`source_portal_tab: 0` 必然报错 `source_tab_not_found`。
- **全 5 模板隔离实测矩阵（`HEAD 0ac649d`）**：

| 官方交付产出 | `check_html_ui` 结果 | 实测违规明细 |
|---|---|---|
| `deliver_run("report-html")` (`cad2sim/plugins/outputs/report_html.py`) | **`ok`（0 项）** | — |
| 独立 `VerificationGatePlugin.render()` | **`ok`（0 项）** | — |
| `deliver_run("html-bundle")`（单页 `cad2sim_offline.html`） | **`failed`（2 项）** | `dark_background_forbidden`（`srcdoc` 转义 SVG `#0c1422`）、`forbidden_accent_color`（`#b45309` / `#fffbeb` / `srcdoc` `#fbbf24`） |
| `deliver_run` 多页合并门户（`html-bundle` + `report-html`） | **`failed`（4 项）** | 壳子 2 项（`dark_portal_shell_forbidden`、`portal_iframe_hidden_missing`）+ `tab:主仿真` 2 项（同上） |
| `deliver_experiment`（`cad2sim/gui/static/compare_25d.html`） | **`failed`（4 项）** | `forbidden_accent_color`（`#2563eb`）、`ppt_deck_mode_forbidden`（`body.deck-mode`）、`missing_light_canvas_token`、`missing_rounded_section_box` |
| `export_exchange`（`cad2sim/gui/static/exchange.html`） | **`failed`（2 项）** | `missing_light_canvas_token`、`missing_rounded_section_box` |
| `compose_report_html` 复用官方单页 / 多页 `source_portal_tab: 0` | **`failed`（100% 死锁）** | 单页报 `source_tab_not_found`；多页报 `forbidden_accent_color: #b45309` 阻止写入 |

- **修复建议**：统一将 `viewer_25d.html`、`compare_25d.html`、`exchange.html` 与 `offline_pages.html` 迁移到浅色无翻页/绿红双强调色/圆角 `.page-box` 契约；让 `_strip_cad_visual_regions` 对 `<iframe srcdoc="...">` 属性反转义后递归剥离或独立校验其内嵌文档；让 `extract_portal_pages()` 兼容单页 HTML 自动视作第 0 页，并建立全 5 模板 `deliver_* -> check_html_ui -> compose_report_html` 端到端回归测试。

---

## 四、P1 级重大缺陷详单（43 项）

> 判定标准：导致**跨工具信息丢失**、**状态分裂或污染**、**门禁绕过**、**审查漏检/误判**或**未捕获异常崩溃**。

### 4.1 资料导入、CAD 解析与工作区（域 1~4，10 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-01** | `parse_sources` 静默丢弃 `.pptx` 全部正文、表格与图片待核问题 | `[已实测复现]` | `parse_sources`、`import_source`<br>`cad2sim/plugins/inputs/doc_pptx.py:113-115`、`cad2sim/core/model.py:72-97` | `DocPptxPlugin` 返回 `{"document": doc}`，`model.collect` 忽略 `document` 键却仍记入 `ingested`。实测 `read_document` 检出 1 条图片待核问题，`parse_sources` 的 `notes=[]` 且无任何图片待核项。修复：在 `model.collect` 消费 `document` 的文本、表格摘要与 `open_questions`。 |
| **P1-02** | 未确认草稿 `parse_sources`/`propose_design` 无锁覆写共享 `ir/cad.json`，污染已确认版证据 | `[已实测复现]` | `parse_sources`、`propose_design` → `inspect_*`/`locate_labels`/`export_exchange`<br>`cad2sim/core/model.py:369-383`、`cad2sim/pipeline.py:76-80` | 正式版与草稿共用 `.cad2sim/ir/cad.json` 且无 `write_lock`。实测确认 `unit_mm=1` 后再发起未确认 `propose_design(unit_mm=1000)`，`cad.json` 坐标由 `5000.0` 变为 `5000000.0` 而 `hub.current()` 仍为 `True`。修复：草稿 CAD 写入独立 `draft_cad.json`，仅 `confirm_design` 原子替换 `cad.json`。 |
| **P1-03** | `read_document` 无工程上下文（`ctx={}`）时绕过沙箱读取任意本机文件 | `[已实测复现]` | `read_document`<br>`cad2sim/runtime/tool_defs/project.py:83-112` | 仅当 `ctx.get("hub") or ctx.get("pm")` 时校验 `is_relative_to(ws.sources_dir)` 与 manifest。实测 `ctx={}` 成功读取工程外临时文件 `"SECRET_OUTSIDE_PROJECT_DATA"`。修复：强制要求有效工程上下文，移除无上下文旁路。 |
| **P1-04** | `check_environment` `repo_root` 少爬一级目录，永远误报未安装 DWG 解码器 | `[已实测复现]` | `check_environment`<br>`cad2sim/runtime/tool_defs/_common.py:77-79` | `Path(__file__).resolve().parents[2]` 指向 `cad2sim/` 而非仓库根 `parents[3]`。实测仓根 `node_modules/@mlightcad/libredwg-web/package.json` 存在（`True`），工具仍报 `dwg_decoder_installed: false` 且忽略 `CAD2SIM_NODE_ROOT`。修复：改为 `parents[3]` 并兼容 `CAD2SIM_NODE_ROOT`。 |
| **P1-05** | `import_source`/`register_source` 缺角色支持，且上传对比底图清空现有工程配置 | `[静态代码实证]` | `import_source`、`register_source`、`read_document`、`diff_cad`<br>`cad2sim/runtime/tool_defs/project.py:110, 122`、`cad2sim/plugins/outputs/mcp_server.py:29, 135`、`cad2sim/core/project_manager.py:166-179` | `import_source` 枚举缺 `"diff_base"`，`register_source` 完全无 `role`（致非订单参考 Excel 登记后 `read_document` 报错）；上传任意 DXF（含对比图）均无条件 `pop("design")` 与 `ws.invalidate()`。修复：统一开放 `role ∈ {primary, reference, diff_base}`，仅主图变更触发重建。 |
| **P1-06** | Excel / Markdown / PPTX / Preset JSON 与 `model.collect` 多处静默丢弃、覆盖或硬编码数据 | `[静态代码实证]` | `parse_sources`、`read_document`<br>`cad2sim/plugins/inputs/doc_excel.py:29-90`、`cad2sim/plugins/inputs/doc_markdown.py:29-49`、`cad2sim/plugins/inputs/doc_pptx.py:38-82`、`cad2sim/plugins/inputs/preset_json.py:165-201`、`cad2sim/core/model.py:88-96, 300-309` | Excel 宽表同含 SKU/订单列互斥丢订单、仅读首 Sheet 且拒浮点整值 `60.0`；Markdown 含 YAML 块即丢弃块外全部文字；PPTX 按文件名编号而非 `presentation.xml` 排序且丢演讲备注/SmartArt；Preset JSON 隐式注入特定客户数字；多份订单数组后者覆盖前者。修复：解耦表头识别、合并全部有效 Sheet 与文本备注、移除客户硬编码并改为多源文件显式冲突提示。 |
| **P1-07** | `locate_labels` 漏检 `INSERT` 块文字，`inspect_drawing` 世界 AABB 拆散旋转块，`measure_geometry(candidates)` 字段名不兼容 | `[已实测复现]` | `locate_labels`、`inspect_drawing`、`inspect_entities` → `measure_geometry`<br>`cad2sim/runtime/workflows.py:165-175`、`cad2sim/core/spatial.py:98-113, 249-254` | 实测含 `nested_texts=["DEPAL-03"]` 的 `INSERT` 块被 `locate_labels` 返回 `matches: []`；`inspect_entities` 产物喂给 `measure_geometry(action="candidates")` 全部塌缩为 `"unknown|0.0x0.0"`；`inspect_drawing` 用世界 AABB 而非 `local_size` 致旋转块漏检；`inspect_entities` 不校验图纸过期。修复：统一读取 `text`/`attributes`/`nested_texts` 与 `local_size`，统一 `entities` 字段契约。 |
| **P1-08** | `query_region` 漏检横穿区域的输送段且缺 `zones`；草稿期调用 `query_region`/`measure_geometry`/`resolve_roles` 抛未捕获异常崩溃 | `[已实测复现]` | `query_region`、`measure_geometry`、`resolve_roles`、`ToolCatalog.call_tool`<br>`cad2sim/core/spatial.py:11-81`、`cad2sim/runtime/tool_defs/cad.py:21-61`、`cad2sim/runtime/tools.py:182` | 实测输送段 `[0,500]->[10000,500]` 横穿 `bbox=[2000,0,4000,1000]` 返回 `conveyors: []` 且无 `zones` 键；未确认工程调 `query_region`/`resolve_roles` 抛未捕获 `AttributeError`，`measure_geometry(distance, p1=[10])` 抛未捕获 `IndexError`。修复：补齐线段-矩形相交判断与 `zones` 返回；`_resolve_layout_arg` 检查 `None` 并报错；扩大 `call_tool` 异常捕获范围。 |
| **P1-09** | `cad_dxf` 盲序重命名输送段、未过滤零长子段，且 `recognition` 未关联纯文本变伪工位 | `[静态代码实证]` | `parse_sources` → `confirm_design`<br>`cad2sim/plugins/inputs/cad_dxf.py:385-423`、`cad2sim/plugins/inputs/recognition.py:295-327` | 带 `|main`/`|branch` 文字数巧合等于输送段数即按顺序盲改全部 ID；重复顶点产生零长子段触发布局核验报错；非图例层孤立文字（如“码垛机”）未绑定块却保留 `role="palletizer"` 成为虚假工位。修复：基于最近距离绑定输送段 ID、过滤零长子段、仅将有实体几何/块支撑的对象编为工位。 |
| **P1-10** | `list_projects` 无单工程故障隔离；`get_context` 不核验修订是否过期 | `[静态代码实证]` | `list_projects`、`get_context`<br>`cad2sim/core/project_manager.py:37-61`、`cad2sim/runtime/tool_defs/project.py:44-76` | 任一工程缺源文件或损坏 YAML 会炸毁整个 `list_projects`；`get_context` 直接把 `design.json` 的旧 `revision` 当作有效 `confirmed_revision` 返回而不校验 `model.reviewed`/`hub.current()`。修复：单工程异常按条目隔离返回 `status="corrupted"`；`get_context` 显式输出 `confirmed_current`/`source_changed` 状态。 |

### 4.2 业务台账、工艺编译、局部变更与项目 Git（域 5~7 & 域 2 Git，8 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-11** | 模板 `blocking=False` 写为阻断态 `pending_confirmation`；`upsert_requirement(implemented)` 致 `run_simulation` 末尾崩溃 | `[已实测复现]` | `apply_process_template`、`upsert_requirement` → `verify_project` → `run_simulation`<br>`cad2sim/core/process_compiler.py:406-426`、`cad2sim/pipeline.py:181-186, 349-356`、`cad2sim/quality/checks.py:986-1009` | 实测仅答完 `blocking=True` 项后 `confirm_design` 成功，但 `verify_project` 因 `blocking=False` 的 `tplq-conv_shift_hours` 报 `ok: false` 阻断仿真；实测登记 `upsert_requirement(status="implemented", check_method="Q01.requirements_traceability")` 通过 `verify_project`，但在 `run_simulation` 末尾 `audit_requirements`（仅支持 Q04/Q06）直接失败：`需求 req-0df9eb97 未配置可执行的验收条件`。修复：将非阻断默认值记为 `assumed_default` 而非 `pending_confirmation`；对齐 `upsert_requirement` 与 `audit_requirements` 可执行检查清单。 |
| **P1-12** | 三套台账/问题状态割裂：`confirm_design`/`confirm_change`/`compile_scenario` 绕过未决问题门禁，`resolve_question` 不消草稿问题 | `[静态代码实证]` | `add_question`、`upsert_requirement`、`resolve_question` → `confirm_design`/`confirm_change`/`compile_scenario`<br>`cad2sim/pipeline.py:28-72`、`cad2sim/core/changes.py:553-628, 822-840`、`cad2sim/core/model.py:331-333` | `questions.json`、`requirements.json`、`draft.questions`/`design.intent` 互不联动：带 `open_questions` 或 `unsupported` 需求仍可确认模型与编译场景；`resolve_question` 不回写设计也不清 `draft.questions`；`propose_design` 无法清除 `intent` 残留旧问题。修复：确认与编译前统一校验台账阻塞项；`resolve_question` 同步刷新草稿与模板问题状态。 |
| **P1-13** | `apply_process_template` 的 `audit_bindings` 零消费且引用不存在检查 ID；双线布局角色诊断误报缺 `loading_bay` | `[静态代码实证]` | `apply_process_template` → `run_checks`/`audit_run`<br>`cad2sim/core/process_compiler.py:353-370`、`cad2sim/core/process_templates.py:290-352`、`cad2sim/plugins/inputs/cad_dxf.py:501-516` | `audit_bindings` 写进 `intent` 后全仓未读取且引用了不存在的 `Q03.resource_conservation`/`Q08.vehicle_exclusivity`/`audit_battery_balance`；`_detect_present_roles` 不读 `line_geometry.loading_docks`/`zones`/`road_network.nodes`，对标准双线布局误报缺 `loading_bay`；`cad_dxf.ROLES` 也缺上述 5 个角色。修复：统一角色词典并让 `run_checks` 自动消费 `audit_bindings`。 |
| **P1-14** | `propose_design` 浅合并抹除前序 `rules.paths`/`params`；`compile_process` 过期草稿 `base_revision` 死锁、丢非核心 `clauses_patch` 且漏 `missing_sku_routes` | `[已实测复现]` | `plan_routes` / `compile_process` / `apply_process_template` ↔ `propose_design`<br>`cad2sim/core/model.py:283-303`、`cad2sim/core/process_compiler.py:113-128, 173-179, 468-470` | 实测先 `propose_design(rules.paths)` 再 `propose_design(rules.operations)` 后 `rules.paths` 被完全抹除；`compile_process` 不校验过期草稿 `source` 致改图后传入 `confirmed_revision` 被旧草稿死锁拒绝，且跳过 `missing_sku_routes`。修复：`propose_design` 改为按节深度合并（提供显式删除语义）；`compile_process` 忽略过期草稿并复用 `plan_routes` SKU 完整校验。 |
| **P1-15** | `resolve_roles` 支线检测与标准 `layout.schema.json` 及 `dispatch.py` 脱节，`role_aliases` 零下游消费 | `[静态代码实证]` | `resolve_roles`<br>`cad2sim/core/roles.py:18-50`、`cad2sim/kernel/dispatch.py:106-114` | `cad2sim/core/roles.py` 依赖非标准 `br.get("main")` 字段导致合规双线布局误报缺支线；产出的 `canonical_role` 与 `role_aliases` 未被 `cad2sim/kernel/dispatch.py`（硬编码 `DEPAL-03/04`）消费。修复：复用 `cad2sim/kernel/topology.py` 几何投影判定支线，并在 `cad2sim/kernel/dispatch.py` 接入角色映射表。 |
| **P1-16** | `change_propose` 存在 3D `move` 崩溃、`rules` 旧值不回退 IR、单位漏检无换算、不检策略兼容性、`conveyor` 端点绕过 `route_source` | `[已实测复现]` | `change_propose` → `confirm_change` → `verify_project` → `run_simulation`<br>`cad2sim/core/changes.py:211-216, 331-368, 418-455`、`cad2sim/core/model.py:125-136` | 实测 3D `move([1000,2000,800])` 报 `failed: too many values to unpack (expected 2)`；实测连续输送工程经 `change_propose -> confirm_change -> verify_project` 将策略改为 `continuous` 全绿灯，随后 `run_simulation` 报错 `拆垛连续优先仅适用于双线调度`；`rules` 旧值不回退 IR 致预设来源规则误报 `old_value_mismatch`；`slice_minutes` 等 10+ 字段漏检单位。修复：支持 2D/3D 解包、回退读取 IR 旧值、补全单位校验表并在提案/校验期调用 `strategy.check_support` 与 `check_rule_hook_support`。 |
| **P1-17** | `restore_revision` 遇切换 `active_profile`/改 `plugins`/旧无 `strategy` 快照时永久锁死；不检 `profiles` 漂移与台账残留；锁外 `ingest_all` 无回滚 | `[已实测复现]` | `confirm_design` / `confirm_change` → `restore_revision`<br>`cad2sim/core/changes.py:631-731`、`cad2sim/pipeline.py:65-69` | 实测确认 `rev1` 后仅修改 `cad2sim.yml` 的 `active_profile`，调用 `restore_revision(rev1)` 即报 `conflict: 资料或版本已改变，不能套用旧绑定` 永久锁死；快照未保存 `strategy`/`profile_key`，且回退不清理后续版本写入的 `tplq-*` 阻断需求。修复：快照持久化完整 `manifest_subset`（含 `strategy`/`active_profile`/`profile_key`），回退在锁内原子恢复并在 `ingest_all` 失败时回滚。 |
| **P1-18** | `project_commit` 忽略 `.cad2sim/{ir,runs,experiments}` 致 `project_restore` 恢复出的已确认工程链路死锁；失败无回滚、`workspace.lock` 无陈旧锁回收 | `[已实测复现]` | `project_init` / `project_commit` → `project_restore` → `run_simulation` / `query_region`<br>`cad2sim/core/project_git.py:15-37, 92-119, 203-209`、`cad2sim/core/workspace.py:105-128` | 实测 `project_commit` → `project_restore("restored-p")` 后，`get_context` 显示有 `confirmed_revision`，但 `run_simulation` 报 `needs_input: 模型尚未确认`、`query_region` 抛未捕获 `AttributeError` 崩溃，且工具目录无不改版本的重建 IR 入口；`project_commit` 失败残留脏 `cad2sim.lock.json`；进程强杀残留 `workspace.lock` 永久死锁。修复：`project_restore` 恢复后自动在确认态执行 `ingest_all()` 重建 IR 并清理跨工程失效交付索引；`write_lock` 增加 PID 存活检测与陈旧锁回收；失败分支回滚残留文件。 |

### 4.3 仿真执行、工况对比、双线与换盘内核（域 8，9 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-19** | `run_simulation(trial=True)` 跳过 `after_simulate` 守恒审计；`trial=False` 带 `overrides` 覆写 `ir/trace.json` 污染正式交付；缺 `strategy_params` 且写盘无锁 | `[已实测复现]` | `run_simulation` → `export_project` / `deliver_run`<br>`cad2sim/runtime/tool_defs/simulation.py:82-121`、`cad2sim/pipeline.py:345-424` | 实测确认目标 10 箱工程执行 `run_simulation(overrides={"demand":{"orders":[{"boxes":99}]}})` 后调 `export_project`，未确认的 **99 箱**直接写入正式交付物；`trial=True` 直接调 `eng.simulate` 绕过 `conservation-guard` 与 `audit_requirements`；无 `strategy_params` 入参导致 `policy-composite` 无法在 `run_simulation` 调参。修复：带 `overrides` 的运行不得覆写默认基准 `ir/trace.json`（或强制 `trial=True`）；`trial=True` 统一走 `evaluate_bundle` 执行全部中间件；为 `run_simulation` 增加 `strategy_params` 并加锁写盘。 |
| **P1-20** | `compare_profiles` 缺 `baseline.json` 时静默丢弃基准工况、绕过守恒审计、默认策略冲突且无传参入口 | `[已实测复现]` | `compare_profiles`<br>`cad2sim/kernel/bench.py:13-53`、`cad2sim/plugins/outputs/mcp_server.py:61, 168` | 实测新增 `profiles/peak.json`（不建 `baseline.json`）后调 `compare_profiles`，仅返回 `["peak"]`，`baseline` 静默消失；默认策略为 `palletizing-priority`（而 `run_simulation` 为 `fifo-default`），绕过 `evaluate_bundle`/`after_simulate`，且丢失双线/出货核心指标。修复：当无 `baseline.json` 时显式前置 `"baseline"`；开放 `profiles`/`strategy`/`engine_id` 入参并走 `evaluate_bundle`。 |
| **P1-21** | OpenFlow3D 小箱距（`<0.4m`）静默截断净距致物理碰撞阻塞；同段多工序坐标重合、同名工序 `id_map` 互相覆盖 | `[静态代码实证]` | `compile_scenario`、`run_simulation(engine-openflow3d)`<br>`cad2sim/plugins/engines/openflow3d.py:128-133, 194-225` | `load_length_m` 默认 `0.4m`，当 `item_pitch_m < 0.4` 时 `spacing` 截断为 `0.0` 造成 `Source` 频繁阻塞且无 `compile_losses`；同段多工序放同一 3D 坐标穿模；两段同名工序正向映射覆盖。修复：允许配置 `load_length_m` 且在 `item_pitch_m < load_length_m` 时报 `compile_loss`；沿输送方向错开多工序位置，以 `(seg_id, op_index)` 生成唯一键。 |
| **P1-22** | OpenFlow3D 无早停机制始终跑满 `shift_hours`、非默认 `seed` 拒导离线 HTML、且 `kpis` 违背 `trace.schema.json` | `[已实测复现]` | `run_simulation(engine-openflow3d)` → `deliver_run("openflow3d-html")`<br>`cad2sim/plugins/engines/openflow3d.py:174, 234-240, 294`、`cad2sim/plugins/engines/openflow3d_runner.mjs:69-74`、`cad2sim/runtime/tool_defs/delivery.py:32-34`、`cad2sim/spec/trace.schema.json:5, 13` | `openflow3d.py` 固定 `dt=0.01` 且无完工早停（注：隔离实测 1h 班次 / 360,000 步 / 5 箱实际仅耗时 **`0.67s`**，推算 8h 约 ~5s，不会轻易命中 60s 子进程超时，但 `duration_s` 恒等于整班时长而非完工时刻）；`run_simulation(seed=2)` 成功后调 `deliver_run("openflow3d-html")` 被 `cad2sim/runtime/tool_defs/delivery.py:32` 硬拒绝；产出 `kpis` 仅含 `{"已交接箱数": N}`，缺少 `trace.schema.json` 要求的标准 KPI 字段。修复：增加全箱完工早停与实际完工时长统计，支持透传 `seed` 至离线 HTML 构建并将 KPI 归一化到 `trace.schema.json`。 |
| **P1-23** | 双线出货 `AGVFleet` 端口预约不按到达时序致近车被远车“幽灵阻塞”，且排队等待混入 `dock_seconds` | `[静态代码实证]` | `run_simulation`（`dual_line_shipping`）<br>`cad2sim/kernel/dual_line/fleet.py:194-210` | 派单时刻即更新共享标量 `ports[port] = arrival + dock_s`：远车提前预约未来时段后，后派出但更早到达的近车被迫在空端口干等远车完成，且把该等待计入 `dock_seconds`。修复：改为在车辆实际抵达端口事件点排队抢占端口资源，并将排队等待与纯作业 `dock_seconds` 分开记账。 |
| **P1-24** | 双线未取消的 `_starvation_wake`/`wip_check_wake` 幽灵定时器虚增 `clock.now`，系统性压低总利用率达 100 倍 | `[已实测复现]` | `run_simulation`（`dual_line` / `dual_line_shipping`）<br>`cad2sim/kernel/shipping.py:128-142, 254-265`、`cad2sim/kernel/dual_line/wip_handover.py:202-222`、`cad2sim/kernel/dual_line/simulation.py:553, 568-571` | `Clock` 无取消机制，全部订单提前完工后仍弹出残留唤醒回调推进 `clock.now`。实测在双线出货工程设 `lane_release_max_wait_s=72000` 后，`utilization_total.agv_fleet` 从 **`0.6082` 暴跌至 `0.0059`**（跌 103 倍），`robots` 从 `[0.4655, 0.2982, 0.1091]` 暴跌至 `[0.003, 0.0028, 0.0024]`。修复：全部订单/车队清场后立即停止事件循环，或以实际清场时刻 `finished_time` 作为总利用率分母。 |
| **P1-25** | 普通双线预拉整托收尾遗弃不入守恒账；双线初选/预取绕过 `sku_policy`；`continuous` 丢 `batch` 钩子统计；双线与单线利用率分母割裂 | `[静态代码实证]` | `run_simulation`（`dual_line`）<br>`cad2sim/kernel/dual_line/wip_handover.py:421-436, 567-577`、`cad2sim/kernel/dual_line/admission.py:424-456`、`cad2sim/kernel/dispatch.py:311-334`、`cad2sim/kernel/engine.py:354-370` | 非出货双线启用 `enable_prefetch` 时未消耗预拉整托不回库也不入守恒核算；双拆垛机同时空闲与连续预取绕过 `choose_sku()`；`continuous` 取 `best_det[2]` 丢失 `prepare()` 的 `batch` 统计；双线吞吐按完工时长算而利用率按全班算。修复：补齐收尾回库与守恒核对、统一经 `choose_sku()`、合并外层 `batch` 统计并统一 KPI 口径。 |
| **P1-26** | `ConservationGuard` 车辆重叠无浮点容差误拒合法双线运行且被 `min(1,...)` 掩盖越界；`VerificationGate` 渲染即弃且 `item_pitch_m=None` 崩溃；`PhysicsValidator` 漏检钩子支持 | `[静态代码实证]` | `verify_project`、`run_simulation`<br>`cad2sim/plugins/middleware/conservation_guard.py:47-55`、`cad2sim/kernel/engine.py:354`、`cad2sim/plugins/middleware/verification_gate.py:109, 118-125`、`cad2sim/plugins/middleware/physics_validator.py:42-56` | `a["end"] > b["start"]` 缺 `1e-6` 容差致 IEEE-754 1 ULP 误差误报重叠；`cad2sim/kernel/engine.py:354` 的 `min(1, ...)` 屏蔽真实利用率越界；`cad2sim/plugins/middleware/verification_gate.py:109, 122` 中 `before_simulate` 调用 `render()` 后丢弃结果，且 `float(params.get("physical", {}).get("item_pitch_m", 0.4))` 对显式 `None` 抛 `TypeError` 将插件置 `failed`；`PhysicsValidator` 未调 `check_rule_hook_support`。修复：补 `1e-6` 容差、移除静默截断、补全钩子校验并清理死渲染逻辑。 |
| **P1-27** | `simulate_exchange` 队列非空时拒绝充电且瞬间打断充电致耗尽抛锚，`trigger_pct=0` 判死，且游离于 `list_runs` 与确认门禁 | `[已实测复现]` | `simulate_exchange`、`list_runs`<br>`cad2sim/kernel/exchange.py:95-96, 116-156`、`cad2sim/pipeline.py:201-225` | 实测 `initial_pct=15%, trigger_pct=20%` 在双线高负载下虽有短暂进桩但立即被队列打断，随后队列持续非空期间哪怕 SOC 跌破 `trigger_pct` 也永不充电直至 `depleted_at=765.0s, min_pct=0.0%`；不登记 `runs/index.json` 致 `list_runs` 不可见。修复：增加低电量保护阈值（SOC 低于最低安全余量或不足完成下一任务时强制充电至恢复阈值）并纳入统一运行索引。 |

### 4.4 独立质量审查、事件追踪与根因诊断（域 9，5 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-28** | `explain_wait` 在所有真实仿真引擎产出上完全失效（恒返回 `evidence_backed: false`） | `[已实测复现]` | `run_simulation` → `explain_wait`<br>`cad2sim/quality/events.py:13-243, 316-372` | 仅识别 `blocked`/`starved`/`fault`/`waiting_empty_pallet`/`mutex_wait` 五种 action，但原生与 OpenFlow3D 事件提取器**从未发射这 5 种 action**（丢弃了 `depalletizer_state_seconds`、`pick_wait`/`drop_wait`、`state_summary` 等真实等待证据）。实测原生运行调 `explain_wait` 恒返 `evidence_backed: false`。修复：将内核真实等待/阻塞区间发射为标准等待事件。 |
| **P1-29** | 原生事件提取丢失 AGV/直发整板、`agv` 模式伪造拆码垛事件、WIP 异位召回断裂箱托关系；省略 `run_id` 对 OpenFlow3D 不可见 | `[已实测复现]` | `get_events`、`trace_load`、`run_checks`、`diagnose_run`<br>`cad2sim/quality/events.py:103-158`、`cad2sim/runtime/tool_defs/quality.py:14, 134`、`cad2sim/runtime/tool_defs/simulation.py:140-178` | 实测纯 `agv` 模式事件资源列表竟为 `['depalletizer', 'handover', 'palletizer']`；`dual_line` WIP 召回换机器人时 `(order_id, pal, rack)` 失配断裂 `children_ids`/`parent_id` 并误判 `Q06` 为 `unverified`；实测跑完 OpenFlow3D 后不传 `run_id` 调 `get_events` 返回 `missing_run`（若曾跑过 native 则静默读旧 native）。修复：提取 AGV/直发事件并区分 `agv` 模式；按箱/托稳定 ID 绑定父子关系；`last_run()` 或统一索引同步记录 OpenFlow3D 最近运行。 |
| **P1-30** | `audit_exchange` 与 `kernel/exchange.py` 存在 10 倍停机容差漂移（`1e-8` vs `1e-7`）致合法工况崩溃，且缺 `at_dock` 状态机核验 | `[已实测复现]` | `simulate_exchange` → `audit_exchange`<br>`cad2sim/kernel/exchange.py:65, 74`、`cad2sim/quality/exchange.py:42-60, 141-146` | 实测构造 `dt=5e-8s` 超时场景，`cad2sim/kernel/exchange.py` 记为 1 次停机，`audit_exchange` 因 `<=1e-7` 不计，直接报 `status="fail", examples=[{"code":"blocking"}]` 拒收合法仿真；同时 `audit_exchange` 不跟踪 `at_dock` 状态，跳过 `dock`/`undock` 均可逃逸，也未校 `max_wait_s`/`mean_wait_s`/单线 `blocked_s`。修复：统一常量 `EPS=1e-8`，补齐 `at_dock` 状态机与完整 KPI 核验。 |
| **P1-31** | `diagnose_run` 在非 `dual_line` 未完工截断运行上伪造清场时间并算出虚高 5~20 倍的吞吐量，且无卡车模式误报 `trucks` 为 `full` | `[已实测复现]` | `diagnose_run`<br>`cad2sim/quality/experiments.py:173, 209-226, 478-480, 570-578, 786-820` | 实测 1000 箱目标、0.05h 班次仅交 159 箱（真实 `3180.0 bph`），`diagnose_run` 却伪造 `system_clear_s=201.0s (full)` 并算出 `realized_full_clear_pick_bph = 17910.45`（虚高 5.6 倍），同时以 `evidence_coverage="full"` 上报 `trucks_completed_in_shift=0 (unit="trucks")`；`conveyor` 发现未按 `parallel` 归一化。修复：未全量完工时 `system_clear_s` 与 `realized_full_clear_pick_bph` 标为 `unverified`/`null`；非出货模式卡车指标标为 `not_applicable`。 |
| **P1-32** | `run_checks` 多项独立规则盲区（`Q05`/`Q04-rework` 恒过、`Q07` 放行 OpenFlow3D 顶层篡改、`Q08` 丢 `target_boxes`）+ 业务 fail 抛异常丢报告 + `audit_run` 漏审单线物理约束 | `[已实测复现]` | `run_checks`、`audit_run`、`verify_project`<br>`cad2sim/quality/checks.py:181-215, 307-320, 645-715, 775-800, 967-990`、`cad2sim/quality/audit.py:160-225`、`cad2sim/runtime/tool_defs/quality.py:73-83` | 实测篡改 OpenFlow3D 顶层 `duration: 3600->999999`、`dt: 0.01->0.5` 并删除 `failures`，`Q07.change_scope` 仍返回 `status="pass"`；`Q05` 对已排序原生事件恒过且允许负时间戳；`Q04.rework_limit` 无返工能力却误返 `pass`；`tail_evidence`/`check_run` 违规抛 `ValueError` 吞掉整份报告违背信封规范；`audit_run` 在 `palletizing`/`agv`/无出货 `dual_line` 不检车队重叠、节拍与缓存容量。修复：补齐 OpenFlow3D 顶层 diff、`Q08.target_boxes`、非输送 `audit_run` 物理检查，业务违规一律封装进 `checks` 返回 `status="ok"`。 |

### 4.5 冻结实验与多方案自动寻优（域 10，7 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-33** | `validate_strategy` / `propose_candidates` 校验倒置：误放行非双线 `continuous` 与 `max_wait_s=0.0`，误拒默认 `batch_policy="volume_split"`，私有扩展跳过参数校验且 `code_digest` 碰撞 | `[已实测复现]` | `list_strategies`、`validate_strategy`、`propose_candidates`<br>`cad2sim/core/experiments.py:428-530`、`cad2sim/plugins/strategies/policies.py:55-96, 688-761, 793-803`、`cad2sim/kernel/engine.py:36-56` | 实测 `validate_strategy(continuous, conveyor)` 与 `lane_release_max_wait_s=0.0` 误返 `ok`；实测 `allow_batch_rebalance=False` 时默认 `batch_policy="volume_split"` 被误拒（`cad2sim/core/experiments.py:480` 误写默认 `"default"`）；私有扩展跳过参数 Schema 校验且 `code_digest` 全碰撞；非双线 `agv_dispatch_policy="wait_aging"` 未实现静默退化；`ContinuousStrategy` 未覆写 `supported_engines` 致非双线误列。修复：逐项统一策略支持矩阵、默认值常量与参数 Schema 校验。 |
| **P1-34** | `create_experiment` 绕过 `open_questions`/需求门禁且未冻结私有策略扩展；spawn worker 丢失父进程外部 `registry` | `[静态代码实证]` | `create_experiment`、`run_experiment`、`create_strategy_extension`<br>`cad2sim/core/experiments.py:42-75, 194-264, 1517-1535` | 创建实验时未检查未决问题与不支持需求，且只冻结主布局/工艺/参数而未冻结 `.cad2sim/experiments/_strategies/*.json`，后续修改扩展会静默改变旧实验行为与复现结果；Windows spawn worker 仅初始化默认 `PluginRegistry()`，丢失父进程加载的工程外部插件。修复：创建实验前置检台账并复制冻结私有策略版本；向 worker 显式传递外部插件清单元数据。 |
| **P1-35** | `optimize_experiment` 暂停恢复后遗弃本轮剩余候选、`reserve_verification_solves` 扣留失灵且硬编码 `policy-composite` 无视策略白名单 | `[静态代码实证]` | `optimize_experiment`<br>`cad2sim/kernel/optimization.py:773-1065, 1267-1575` | 暂停恢复时直接推进下一轮而永久遗弃当轮尚未评估的 `pending_candidates`；`reserve_verification_solves` 预算扣留计算存在边界漏洞，导致验证阶段无预算或无超时保护；内部搜索器硬编码生成 `policy-composite` 候选而忽略实验 `allowed_strategies` 白名单；`max_rounds=1/2` 误报 `space_exhausted`。修复：恢复优先清空上一轮残留 `pending_candidates`，严格遵守白名单与预留验证预算。 |
| **P1-36** | `compare_experiment` 将失败的软约束（`hard=False`）误判为整体不可行、忽略 `scenario.weight`，且 `min_resource_feasible` 误让高资源基准击败减配达标候选 | `[已实测复现]` | `compare_experiment`<br>`cad2sim/kernel/optimization.py:92-184, 470-623` | 实测仅 1 项 `hard=False` 软约束未满足时 `compare_experiment` 返回 `feasible_candidates=0`；多工况聚合采用等权平均忽略 `ScenarioRef.weight`；实测 4 台 AGV 达标候选在 `min_resource_feasible` 榜单中输给 5 台 AGV 基准 `cand-baseline`；且成本/AGV 约束判定与 `audit.json` 口径分裂。修复：软约束仅作加权惩罚不置不可行、按 `scenario.weight` 加权聚合、省资源榜单优先最小化可行资源向量。 |
| **P1-37** | `propose_adoption` Layer B 扩容漏读 `process.rules.loading_fleet` 导致 `extra_starts` 崩溃，且规则白名单与 `active_profile` 同 `changes.py` 冲突 | `[静态代码实证]` | `propose_adoption` → `change_propose`<br>`cad2sim/core/experiments.py:1933-2003`、`cad2sim/core/changes.py:331-405` | Layer B 扩容出货车队时未同步读取 `process.rules.loading_fleet` 补齐 `extra_starts` 致下游崩溃；`propose_adoption` 生成的规则变更键集合与 `active_profile` 变更同 `cad2sim/core/changes.py` 白名单及校验逻辑冲突。修复：同步 `loading_fleet` 初始停泊点生成，并与 `changes.py` 共享同一套变更白名单与校验函数。 |
| **P1-38** | `deliver_experiment` 强制落盘拒绝已归档实验；`deliver_candidate` `page_id` 缺 `scenario_id`/`seed` 导致多工况静默互覆盖 | `[已实测复现]` | `archive_experiment` → `deliver_experiment`、`deliver_candidate`<br>`cad2sim/core/experiments.py:1060-1081`、`cad2sim/plugins/outputs/compare_html.py:69, 90-95, 248-296` | 实测对已归档实验调用 `deliver_experiment` 直接报错 `实验已归档，仅允许读取`（因其内部强制 `persist=True`）；`deliver_candidate` 生成的 `page_id` 不含 `scenario_id` 与 `seed`，同候选导出多工况或多随机种子时静默覆盖前一页。修复：已归档实验以 `persist=False` 允许只读导出；将 `scenario_id`/`seed` 编入 `deliver_candidate` `page_id`。 |
| **P1-39** | `resume_experiment` 破坏终态且隔离损坏文件造成磁盘分裂；`reproduce_candidate` 缺 `scenario_id` 校验白扣预算；`distill_strategy` 伪造 3 项晋级门禁并丢规则 | `[已实测复现]` | `resume_experiment`、`reproduce_candidate`、`distill_strategy`<br>`cad2sim/core/experiments.py:1767-1827, 2155-2263`、`cad2sim/plugins/strategies/policies.py:1089-1114` | 实测已 `completed` 实验调 `resume_experiment` 被重置为 `ready`；损坏隔离未同步更新 `candidates/<cid>.json` 致账本与候选文件分裂，且 Windows `OpenProcess` `winerror=5` 阻断恢复；实测 `reproduce_candidate` 传不存在 `scenario_id` + `execute=True` 抛 `StopIteration` 后记 `error=""` 并白扣预算；`distill_strategy` 硬编码 `missing_evidence=recovery=dependencies=True` 伪造晋级门禁，且丢弃 `rule_overrides` 与扩展 `policies`。修复：禁止恢复终态实验、隔离时原子同步候选文件、前置校验 `scenario_id`、按真实审计结果计算晋级门禁并完整保留规则/策略定义。 |

### 4.6 离线合并、迁移、配方权限、浅色门禁与多入口调度（域 11 & 全局框架，4 项）

| 编号 | 缺陷摘要 | 验证状态 | 涉及工具与源码位置 | 核心根因与实测证据 / 修复要点 |
|---|---|---|---|---|
| **P1-40** | 离线交付 4 项数据丢失/渲染崩溃：单页修改后发布第二页静默抹除原页；损坏多页文件抛未捕获 `IndexError`；同 `run_id` 多换盘页锁死合并；前端空字段崩溃与硬编码设备名 | `[已实测复现]` | `deliver_run`、`export_project`、`export_exchange`、`deliver_experiment`、`deliver_candidate`<br>`cad2sim/core/workspace.py:527-583`、`cad2sim/core/offline.py:27-29, 55`、`cad2sim/plugins/outputs/compare_html.py:85-95, 251-260`、`cad2sim/gui/static/generic_25d.js:344, 352`、`cad2sim/gui/static/viewer_25d.html:472, 476, 558`、`cad2sim/gui/static/compare_25d.html:401, 487` | 实测发布 `html-bundle` 后单页文件末尾加 1 空格，再用 `backup_and_replace` 发布 `report-html`，原 `html-bundle` 主仿真页被静默抹除（仅剩单页 `report-html`）；损坏多页文件在 `offline.unpack` 抛未捕获 `IndexError`；同 `run_id` 多份不同 `layout_digest` 换盘页永久锁死 `_registered_pages`；`compare_html.py` 吞掉 `underlay` 异常；`generic_25d.js` 遇空 `geometry_check={}` 切平面核图抛 `TypeError`；`compare_25d.html` 缺失装车卡车/视觉动画/点击弹窗，且 `cad2sim/gui/static/viewer_25d.html:472, 476, 558` 与 `cad2sim/gui/static/compare_25d.html:401, 487` 硬编码 `DEPAL-03/04`（`id.at(-1) - 3`）与 `'R'+(+r+1)`。修复：单页冲突保留并升级为多页；`exchange` `page_id` 纳入 `layout_digest`；前端做空数组防御与通用设备映射。 |
| **P1-41** | `migrate_deliverables` 拒绝合法的新版 `ReportHtmlPlugin` v0.2.0 `kpi_report.html`，却放行 78 字节伪造文件直接发布 | `[已实测复现]` | `migrate_deliverables`、`deliver_run("report-html")`<br>`cad2sim/core/workspace.py:778-865`（重点 `:822`）、`cad2sim/plugins/outputs/report_html.py:101-105` | 提交 `999bf59` 升级 `ReportHtmlPlugin` 使用 `render_light_page(title=f"CAD2Sim KPI 报告 · {profile}")`，产出 `<title>CAD2Sim KPI 报告 · baseline · CAD2Sim</title>`，但 `cad2sim/core/workspace.py:822` 仍硬匹配旧字符串 `<title>CAD2Sim KPI Report</title>` 且不做任何内容归属校验。实测：对真实 `ReportHtmlPlugin().deliver()` 输出调用 `migrate_deliverables(filename="kpi_report.html")` 报 `status="needs_input"`（`旧 kpi_report.html 不是可验证的 CAD2Sim KPI 报告，已保留原件`）；而写入 78 字节伪造文件 `<title>CAD2Sim KPI Report</title>fake` 竟直接校验通过并发布进根目录 `cad2sim_offline.html`！修复：同时兼容新旧标题并严格核验内嵌 `run_id`/KPI 摘要/文档签名，覆盖 `report-html`/`openflow3d-html`/`exchange` 全格式 provenance 校验。 |
| **P1-42** | `disable_recipe` 权限绕过 + `run_recipe` 副作用失实 + MCP 双轨信封分裂 + CLI 只读命令静默建目录与非对象 `--args` 崩溃 | `[已实测复现]` | `disable_recipe`、`run_recipe`、MCP 全部工具、CLI `tool call`<br>`cad2sim/core/changes.py:899-906`、`cad2sim/recipes/project.py:88-97`、`cad2sim/runtime/tool_defs/recipes.py:80-87`、`cad2sim/plugins/outputs/mcp_server.py:94-125, 228-235`、`cad2sim/cli.py:124-149, 259`、`cad2sim/runtime/tools.py:162, 182` | 实测停用 `my_check@1.0.0` 后新建启用 `2.0.0`，再调 `run_recipe(version="1.0.0")` **绕过停用成功执行**；实测单工程 MCP 调 `run_simulation({})` 返回无 `run_id` 的裸 dict，加 `{"seed": 1}` 突变为标准信封，调 `verify_project({})` 也返回无信封裸 dict；实测 CLI 执行只读 `list_process_templates` 静默创建 `workspaces/` 目录，传 `--args "123"` 抛出未捕获 `TypeError: 'int' object is not iterable`；`run_recipe` 标 `read_only` 却实测可执行 `compare_fleet_configs`（`status="ok"`）跑 2 次无守恒试算仿真。修复：`disable_recipe` 同步清零版本 `verified`；统一 MCP 单/多工程全部走 `ToolCatalog`；CLI 自动从注册表判断 `scope=="workspace" and side_effect=="read_only"` 避免建目录并校验 JSON 必须为 dict。 |
| **P1-43** | `check_html_ui` 视觉规范门禁存在 4 类绕过向量（含 `0ac649d` 逗号选择器与 `data-cad-visual` 伪装），且违规返回 `status="failed"` 违背信封规范 | `[已实测复现]` | `check_html_ui`、`compose_report_html`<br>`cad2sim/gui/light_ui.py:21-30, 306-386`、`cad2sim/runtime/tool_defs/delivery.py:201-228, 301` | 实测 4 类绕过均在 `compose_report_html` / `check_html_ui` 直接返回 `status="ok"`：(1) 未列举深色/彩色 hex（`extra_css="body{background:#000000!important;color:#0000ff!important}"`）；(2) `<script>`/`extra_js` 动态注入样式（校验前剥离全部 `<script>`）；(3) `0ac649d` 新增 `_CAD_SCOPED_CSS_RULE`（`cad2sim/gui/light_ui.py:306`）逗号选择器绕过：`extra_css="body, .cad-figure { background: #0f172a; color: #2563eb; }"` 整条规则被剥离；(4) `0ac649d` `data-cad-visual='true'` 包裹纯文字正文（`<div data-cad-visual='true' style='background:#0f172a;color:#2563eb'>纯文字正文</div>`）零校验放行。同时 `check_html_ui` 标 `kind="standard"` 且违规返 `status="failed"`，违反 `docs/standards/tools.md` 第 3 节。修复：改用按逗号拆分选择器与亮度/色相 CSS 解析器、限制 `data-cad-visual` 仅豁免其内含 `<svg>`/`<canvas>` 的图形容器；将 `check_html_ui` 设为 `kind="check"`，违规时返回 `status="ok"` 并在 `data.validation` 报告 `ok: false`。 |

---

## 五、P2 级与 P3 级缺陷详单

### 5.1 P2 级缺陷（27 项 — 契约漂移、边界逻辑与接口不一致）

| 编号 | 涉及工具 / 模块 | 源码位置 | 缺陷描述与影响 |
|---|---|---|---|
| **P2-01** | `engine_capabilities` | `cad2sim/runtime/tool_defs/simulation.py:14-27, 194` | 直接 `cls().capabilities()` 绕过插件禁用/不兼容检查且无 `safe_call` 隔离；`engine_id=""` 静默返回全部引擎。 |
| **P2-02** | `create_project` | `cad2sim/core/project_manager.py:14-16, 63-76` | 显式 `project_id="v1.2"`/`"../x"` 被 `_slugify` 静默改写为 `"v1-2"`/`"x"` 不报错；空白 `name="   "` 静默建为 `"new-project"`。 |
| **P2-03** | `normalize_cad_text` (`parse_sources`/`locate_labels`) | `cad2sim/plugins/inputs/cad_dxf.py:21, 39, 43` | `[已实测复现]` 提前 `.replace("\\p", "\n")` 破坏 `_MTEXT_PARAM_RE`，`{\pxqc;码垛区}` 残留垃圾前缀 `"xqc;码垛区"`。 |
| **P2-04** | `read_document` / `import_source` | `cad2sim/runtime/tool_defs/project.py:103-129` | `read_document` 漏支持 `.markdown`、虚报支持 `.xls`、未处理 UTF-8 BOM；`import_source` 拒绝含换行的标准 MIME Base64 且单工程模式丢失外部插件 `registry`。 |
| **P2-05** | `list_runs` / `list_projects` / `project_diff` | `cad2sim/runtime/tool_defs/project.py:78`、`cad2sim/core/project_manager.py:51`、`cad2sim/core/project_git.py:63, 163-179` | `list_runs` 遗漏 `exchange-*` 运行；`list_projects` 缺 `preset` 时凭空硬编码回退 `"logistics-palletizing"`；`project_diff` 对 `config` 静默截断 32KB 且不含需求/问题台账。 |
| **P2-06** | `find_tools` / `measure_geometry` / `inspect_drawing` / `diff_cad` | `cad2sim/runtime/tool_defs/project.py:145`、`cad2sim/runtime/tool_defs/cad.py:124`、`cad2sim/core/spatial.py:238`、`cad2sim/plugins/outputs/mcp_server.py:170` | `[已实测复现]` `find_tools` `kind`/`scope` 缺 enum；`measure_geometry` `unit_m=-1` 算出 `-10.0m` 负距离；`inspect_drawing(layers=[])` 静默返全图层；`diff_cad` 未校验路径在工程内且输文件名抛裸 `KeyError`。 |
| **P2-07** | `diff_layouts` / `validate_rework_rule` / `project_init` / `project_restore` | `cad2sim/runtime/tool_defs/cad.py:143`、`cad2sim/runtime/tool_defs/modeling.py:238`、`cad2sim/runtime/tool_defs/git_ops.py:42` | `[已实测复现]` `diff_layouts` 与 `validate_rework_rule` 标 `scope="project"` 却拒收 `project_id`；`project_init(name=...)` 与 `project_restore` 实为跨工程操作却标 `scope="project"`；64 个工具 `project_id` 允许空串。 |
| **P2-08** | `change_propose` / `apply_process_template` / `describe_process_template` | `cad2sim/runtime/tool_defs/modeling.py:113, 329`、`cad2sim/core/process_templates.py:93`、`cad2sim/core/process_compiler.py:381-396` | `change_propose` Schema 缺 `changes` 子项契约；`apply_process_template` Schema 缺 `independent_lines`/`resolutions`，错误码全吞为 `conflict`，且多轮编译对非基准单位答案存在二次换算漂移；`describe_process_template` 正则禁 `-` 与 Schema 冲突。 |
| **P2-09** | `add_question` / `upsert_requirement` / `resolve_question` | `cad2sim/core/changes.py:803-806`、`cad2sim/runtime/tool_defs/modeling.py:101-102, 212` | `add_question` 对重名已解决 `question_id` 静默吞并不重开；`upsert_requirement` 缺 `status` enum；`add_question` `consequence` 禁默认空串；`resolve_question` 允许 `answer=[]/{}` 绕过判空。 |
| **P2-10** | `plan_routes` / `cad2sim/core/design.py` | `cad2sim/core/network.py:29-31, 42, 139`、`cad2sim/core/design.py:157, 194` | `plan_routes._interior` 容差 `1e-7` 量纲为 mm² 致长线段漏检 T 型口，无 CAD 二轮丢线段；`cad2sim/core/design.py:194` 违背受保护边界硬编码 `DEPAL-0[34]`，`"8"` vs `"8.0"` 误报数值冲突。 |
| **P2-11** | `change_propose` / `confirm_design` / `restore_revision` 幂等与快照边界 | `cad2sim/core/changes.py:114-121, 369-405, 648-657`、`cad2sim/pipeline.py:62-63` | 同一 `change_propose` 多次改 `strategy.id` 不更新 `cur_strat`；`change_propose` 与 `restore_revision` `request_id` 命名空间割裂；`restore_revision` 重放缺 `idempotent_replay: true` 且 `effective_revision` 错位；非 `compile_process` 草稿漏记 `profile_key`。 |
| **P2-12** | 双线内核硬编码与边界精度 | `cad2sim/kernel/dispatch.py:114, 356`、`cad2sim/kernel/dual_line/simulation.py:210`、`cad2sim/kernel/dual_line/transport.py:305`、`cad2sim/kernel/shipping.py:283` | 硬编码 `DEPAL-03/04` 与 `min(shelf.capacity, 36)` 截断；`robot_arrival` 与 `pack_box` 同刻浮点竞态可抛 `分支缓存超过容量`；`dock_seconds==0` 时首托 `pickup=0.0` 漏计入 `batches[0]["outbound_pallets"]`；`sync_estimated` 忽略单向绕行。 |
| **P2-13** | 路网预检不完整 / `baseline` 工况参数分裂 / `router.py` 量纲混用 | `cad2sim/kernel/topology.py:134-140`、`cad2sim/core/workspace.py:239`、`cad2sim/kernel/router.py:32` | `compile_routes` 漏检 `depal->pal`、`pal->dest` 等单向可达性致 `verify_project` 放行后仿真中途崩溃；`baseline.json` 补必填参数时切增量工况即失败；`cad2sim/kernel/router.py:32` 毫米距离与手写米制 `cost_units` 差 1000 倍。 |
| **P2-14** | `export_exchange` & `exchange.html` | `cad2sim/pipeline.py:378-387`、`cad2sim/runtime/workflows.py:210-220`、`cad2sim/gui/static/exchange.html:103, 125` | `export_exchange` 漏回传 `backup_path` 且 `artifacts=[]`；`cad2sim/gui/static/exchange.html` SOC 曲线 `max` 遗漏 `initial_pct` 致起点越界裁切；最低电量卡片错绑 `stops` 配色（0% 无停线反标绿）。 |
| **P2-15** | `compile_scenario` (`engine-native`) | `cad2sim/runtime/tool_defs/simulation.py:42-55`、`cad2sim/plugins/engines/native.py:55-76` | 不检 `model.reviewed`/`hub.verify()`；`engine-native` 编译为空壳，`id_map` 漏映射 `stations` 与 `road_network.nodes`，且与 OpenFlow3D 键名不统一（`cad2sim_to_engine` vs `cad2sim_to_of3d`）。 |
| **P2-16** | `get_events` / `trace_load` / `explain_wait` / `inspect_issue` 分页与校验 | `cad2sim/runtime/tool_defs/quality.py:25-42, 202-305`、`cad2sim/quality/events.py:246-398` | `get_events` 缺 `offset`/`total_matched`/`truncated` 静默截断 500 条后事件；`trace_load` 忽略 `parent_id` 且未去重；`window_s` 允许负数；`explain_wait` 取最早 20 条而非距 `t_s` 最近；`inspect_issue` 返回键集合前后不一致。 |
| **P2-17** | `run_checks` 独立模式受阻 & `diagnose_run` 切片截断 | `cad2sim/runtime/tool_defs/quality.py:167-198`、`cad2sim/quality/experiments.py:189, 494-518` | `run_checks` Schema 禁传 `events`/`layout` 阻断无工程独立审查；`diagnose_run` 同订单多行 `release_minute` 后者覆盖前者，超 72h 切片静默截断。 |
| **P2-18** | `compute_pareto_front` 支配表覆盖与推荐标语错位 | `cad2sim/kernel/optimization.py:425, 667` | `{**all_dom, **feas_dom, **infeas_dom}` 互相覆盖丢支配者，有值候选可支配缺失指标候选；`recommended` 错套 `min_res_qual` 标语。 |
| **P2-19** | 实验成本/能耗模型漏计与残余 AGV 误计 | `cad2sim/core/experiments.py:1280-1324` | `cost_model.unit_costs` 仅认 5 个硬编码字段，其余 Layer B 资源按 0 漏计；`energy_model` 读 `eff_params.agv.count` 而非真实运行车数，无 AGV 模式有残留配置即虚增待机能耗。 |
| **P2-20** | `create_experiment` / `propose_candidates` / `pause_experiment` / `reproduce_candidate` 边界 | `cad2sim/spec/experiment.schema.json:103, 146`、`cad2sim/core/experiments.py:392-417, 846, 1413, 1713, 2134` | `min > max` 未校验且 `layer_b_resources.constraints` 零消费；允许向运行/暂停实验提案；等价 `strategy_params`/`rule_overrides` 不去重；运行中 `wall_seconds` 累加多核时间后跳回；允许暂停终态实验覆盖 `stop_reason`；`reproduce_candidate` 不校原始 trace 完整性且单文件互覆写。 |
| **P2-21** | `create_strategy_extension` / `distill_strategy` 校验疏漏 | `cad2sim/runtime/tool_defs/optimization.py:641`、`cad2sim/plugins/strategies/policies.py:944, 1070-1135` | Schema 仍暴露已禁用 `approved_local_sandbox`/`sandbox_script`；`distill_strategy` 泄露扫描区分大小写、漏 `p.stem` 与空白串且未调 `verify_attempt_files`，`provider` 误标 `cad2sim.recipes`。 |
| **P2-22** | `propose_adoption` / `deliver_experiment` / `deliver_candidate` 一致性 | `cad2sim/core/experiments.py:2059, 2087`、`cad2sim/plugins/outputs/compare_html.py:143`、`cad2sim/kernel/engine.py:111` | `cand_atts[0]` 未锚定首工况首种子、`verify_adopted_run` 未暴露工具；`deliver_experiment`/`deliver_candidate` 缺 `verify_under_lock`；`cad2sim/plugins/outputs/compare_html.py:143` 仅保底基准不保底首推荐候选；`cad2sim/kernel/engine.py:111` 仅比前 5 单 `default_order[:5]` 致第 6 单起排序变化漏计。 |
| **P2-23** | `deliver_run` 返回结构不统一 & `web-25d` 忽略 `conflict_policy` | `cad2sim/runtime/tool_defs/delivery.py:50-66`、`cad2sim/pipeline.py:553-560` | `openflow3d-html` 返顶层 `output_path`+`artifacts`，其他格式返 `data.delivery`+空 `artifacts` 且省略 `run_id` 时信封 `run_id=None`；`openflow3d-html` 缺 `verify_under_lock`；`web-25d` 静默忽略 `conflict_policy`。 |
| **P2-24** | `run_recipe` / `extract_recipe` / `save_recipe` / `review_recipe` 边界分裂 | `cad2sim/runtime/tool_defs/recipes.py:22-43`、`cad2sim/recipes/runner.py:61, 169, 203`、`cad2sim/recipes/project.py:12-41, 118-145` | 项目配方 `unverified` 错报 `failed`、未知配方错报 `tool_error`、禁止 `params.project_id`；`cad2sim/recipes/runner.py:205` 会把前步 `failed` 降级为 `unverified`、列表绑定残留 `None`、忽略 `enum`/`minimum`；`READERS` 漏 `diagnose_run`/`audit_exchange`；`extract_recipe` 不建步骤间 `${steps.*.data}` 引用。 |
| **P2-25** | `PluginRegistry` 与 `ToolCatalog` 契约空壳 | `cad2sim/runtime/registry.py:86-149, 209`、`cad2sim/runtime/contracts.py:57`、`cad2sim/runtime/tools.py:76-94` | `plugin:` 依赖仅查 `enabled` 不查 `ready`；循环依赖报错不回滚且漏检 `provides` 环；`safe_call` 熔断被 `_refresh_status` 即时重置；`BasePlugin` 缺 `invoke_tool` 声明；86 工具 `output_schema` 全为空壳且 `min_api_version`/`requires_capabilities` 未执行。 |
| **P2-26** | CLI `list/find/describe` 忽略 `--dir` 外部插件；`offline.py` 打包排序不稳定 | `cad2sim/cli.py:110-120`、`cad2sim/core/offline.py:39` | CLI 查询元信息不加载 `--dir` 外部插件；`cad2sim/core/offline.py:39` 同类页面未按 `(kind_idx, page_id)` 稳定排序致相同内容产出不同 `sha256`。 |
| **P2-27** | CLI 兼容子命令 `diff` 与 `bench --monte-carlo` 脱离工程配置与守恒审计 | `cad2sim/cli.py:167-171, 221-243, 259-263` | `cad2sim diff` 硬实例化 `Cad2SimHub(".")` 且不传工程 `design`，在非工程目录调用异常并触发 **P0-12**；`cad2sim bench --monte-carlo` 硬编码默认策略 `"palletizing-priority"` 忽略工程 `cad2sim.yml` 策略配置且跳过 `after_simulate` 守恒审计；顶层异常处理仅捕 `(OSError, PluginError, ValueError, KeyError)`，漏捕 `TypeError`/`JSONDecodeError`。 |

### 5.2 P3 级缺陷（13 项 — 性能冗余、文案漂移与代码卫生）

| 编号 | 位置 | 问题描述 |
|---|---|---|
| **P3-01** | `cad2sim/pipeline.py:189, 303, 355`、`cad2sim/kernel/engine.py:269`、`cad2sim/kernel/dispatch.py:279` | 单次 `hub.simulate()` 重复执行 **4 遍 `dispatch.prepare`** 与 **2 遍废弃的 `VerificationGatePlugin.render`**；双线首批入场走 `initial_*_plan` 未记入 `hook_stats`。 |
| **P3-02** | `cad2sim/runtime/tool_defs/{exchange,recipes,cad,modeling,quality}.py` | 多处 `register_mcp_bridge_tools(allowed_names=...)` 含不在 `MCP_TOOLS` 的死工具名（实际在 `cad2sim/runtime/workflows.py` 注册），而 `export_project` 靠 `cad2sim/runtime/tool_defs/project.py:324` 无过滤兜底注册。 |
| **P3-03** | `cad2sim/runtime/tool_defs/_common.py:64-121` | `check_environment` 未校验 Node `>= 20.16`、`openflow3d == 1.0.0` 及 `project_*` 依赖的 `git`/`git-lfs` 是否就绪。 |
| **P3-04** | `cad2sim/quality/checks.py:807-827`、`cad2sim/runtime/tool_defs/quality.py:167` | `list_checks` 未标明规则归属工具且漏 `Q06.shipping`；`run_checks` 标 `kind="standard"` 而同类工具标 `kind="check"`。 |
| **P3-05** | `cad2sim/core/project_git.py:157-162` | `project_history` 固定截断最近 50 条无 `truncated` 标记。 |
| **P3-06** | `cad2sim/quality/cad_overlay.py:12-13`、`cad2sim/core/spatial.py:259`、`cad2sim/core/design.py:155-181` | `_covered` 在 `a==b` 零长线段存在 `ZeroDivisionError`；`inspect_drawing` 万级图元 SVG 体积无上限；`extract()` `(?<!成品)每托` 误匹配 `"尾托每托20箱"`、工序名正则不支持英文名。 |
| **P3-07** | `cad2sim/plugins/engines/openflow3d.py:310`、`cad2sim/kernel/operations.py:130` | Node `stdout` 混入非 JSON 警告抛 `JSONDecodeError` 丢 `stderr`；原生 `conveyor` 首箱于 `t=headway` 进入，与 OpenFlow3D `t=0` 差 1 拍。 |
| **P3-08** | `cad2sim/runtime/tool_defs/optimization.py:29-34`、`cad2sim/core/experiments.py:2329` | `list_strategies` 传未知过滤值静默返空；`archive_experiment` 写锁外读 `load_deliveries()` 存在轻微 TOCTOU。 |
| **P3-09** | `cad2sim/quality/offline_view.py:5-11`、`cad2sim/quality/check_native_view.py:80-120`、`cad2sim/quality/experiments.py:979` | 离线核验脚本按 `#kind` 无法定位多页同 `kind` 的具体 `page_id`；`check_native_view` 未显式断言零外网请求；`cad2sim/quality/experiments.py:979` 有空 `pass` 死分支。 |
| **P3-10** | `cad2sim/gui/static/offline_pages.html:32`、`cad2sim/gui/static/compare_25d.html:649`、`cad2sim/gui/static/viewer_25d.html:927` | hash 路由未 `decodeURIComponent`；`cad2sim/gui/static/compare_25d.html:649` 仍沿用旧文案称“本页不覆盖正式主交付”；`cad2sim/gui/static/viewer_25d.html:927` 仅在单页内渲染 `profile_comparison` 而缺少独立导航说明。 |
| **P3-11** | `cad2sim/gui/static/exchange_editor.js:49-52`、`cad2sim/gui/exchange.py:153` | `margin * 100` 浮点精度尾数显示；`elevations` 仅支持绑定顶层块 handle 无法区分嵌套子图元。 |
| **P3-12** | `cad2sim/runtime/tool_defs/delivery.py:70-73`、`cad2sim/plugins/outputs/mcp_server.py:249`、`cad2sim/runtime/tool_defs/recipes.py:113` | `migrate_deliverables` 互斥参数未入 Schema 且 `consolidate_root` 不可传 `conflict_policy`；`serve_stdio` 未查 `hasattr(reconfigure)` 且空行报 `-32700`；`list_capabilities` 缺枚举校验。 |
| **P3-13** | `docs/standards/ui-readability.md:3` | 公开规范文档硬编码个人本机绝对路径 个人技能目录，违背仓库零本机绝对路径卫生规范。 |

---

## 六、全部 88 个已注册工具逐一审查总表（11 大功能域全覆盖）

> 评级说明：**P0**（存在阻断/仿真失真/安全缺陷）、**P1**（存在信息丢失/状态错乱/校验失效）、**P2**（存在契约/边界/接口分裂问题）、**P3**（仅轻微体验或卫生问题）、**通过**（未发现实质缺陷）。

### 域 1：环境诊断与工具发现（6 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 1 | `check_environment` | `cad2sim/runtime/tool_defs/project.py:204` | 一致 | **P1** | P1-04, P3-03 | `parents[2]` 少爬一级致恒误报未装 DWG 解码器；缺 Node/OF3D 版本号及 `git`/`git-lfs` 核验。 |
| 2 | `find_tools` | `cad2sim/runtime/tool_defs/project.py:132` | `kind`/`scope` 缺 enum | **P2** | P2-06, P2-26 | 只读安全；CLI `tool find` 忽略 `--dir` 外部插件。 |
| 3 | `describe_tool` | `cad2sim/runtime/tool_defs/project.py:160` | `tool_id` 缺 `minLength:1` | **P2** | P1-42, P2-25, P2-26 | 暴露的 `output_schema` 全为空壳；描述契约与单工程 MCP 实际裸返回割裂。 |
| 4 | `list_plugins` | `cad2sim/runtime/tool_defs/project.py:185` | 一致 | **P1** | P1-42, P2-25 | 单工程 MCP 走 `legacy_call` 返回裸 list 破坏信封；依赖插件不健康时仍可能显示 `ready`。 |
| 5 | `engine_capabilities` | `cad2sim/runtime/tool_defs/simulation.py:194` | `engine_id` 允许空串 | **P0** | P0-03, P2-01 | 原生引擎虚报支持 `rework_loop_and_reject_exit: True`；绕过插件禁用状态与 `safe_call` 隔离。 |
| 6 | `list_checks` | `cad2sim/runtime/tool_defs/quality.py:151` | 一致 | **P3** | P3-04 | 只读安全；未区分规则归属入口，漏列 `Q06.shipping` 与实验审查规则。 |

### 域 2：工作区与工程生命周期（11 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 7 | `list_projects` | `cad2sim/runtime/tool_defs/project.py:221` | 一致 | **P0** | P0-01, P1-10, P2-05 | 遇工程 `plugins.yml` 自签 `trusted_by_user:true` 触发 RCE；单工程损坏炸毁全列表；缺 `preset` 硬编码回退。 |
| 8 | `create_project` | `cad2sim/runtime/tool_defs/project.py:237` | 未拒空白 `name` 与非法 ID | **P2** | P2-02 | 显式 `project_id` 被 `_slugify` 静默改写不报错，下游按原 ID 查不到工程。 |
| 9 | `project_init` | `cad2sim/runtime/tool_defs/git_ops.py:42` | `scope` 声明与 `name` 跨工程冲突 | **P1** | P1-18, P2-07 | 带 `name` 建目录后 Git/LFS 失败无回滚留脏目录。 |
| 10 | `project_status` | `cad2sim/runtime/tool_defs/git_ops.py:42` | 一致 | **P2** | P1-18 | 忽略 `ir/`/`runs/`/`experiments/`，无法感知运行与实验变更。 |
| 11 | `project_commit` | `cad2sim/runtime/tool_defs/git_ops.py:42` | 一致 | **P1** | P1-18 | 忽略 `ir/`/`runs/` 却提交 `deliveries.json` 致溯源断层；提交失败残留脏 `cad2sim.lock.json`。 |
| 12 | `project_history` | `cad2sim/runtime/tool_defs/git_ops.py:42` | 一致 | **P3** | P3-05 | 只读安全；固定截断 50 条无截断标记。 |
| 13 | `project_diff` | `cad2sim/runtime/tool_defs/git_ops.py:42` | 一致 | **P2** | P2-05 | `config` 静默截断 32KB；不含需求与问题台账差异。 |
| 14 | `project_tag` | `cad2sim/runtime/tool_defs/git_ops.py:42` | 一致 | **P3** | P1-18 | 逻辑规范；受限于 Git 忽略面不含运行快照。 |
| 15 | `project_restore` | `cad2sim/runtime/tool_defs/git_ops.py:42` | `scope` 声明不准确 | **P1** | P1-18, P2-07 | 恢复出的已确认工程缺 `ir/` 致 `run_simulation` 误报未确认、`query_region` 崩溃死锁。 |
| 16 | `get_context` | `cad2sim/runtime/tool_defs/project.py:262` | 一致 | **P1** | P1-10 | 不核验 `reviewed`/`current`，资料改动或恢复后仍报旧 `confirmed_revision`；缺源文件直接失败。 |
| 17 | `list_runs` | `cad2sim/runtime/tool_defs/project.py:283` | 一致 | **P2** | P1-27, P2-05 | 遗漏全部单车换盘运行（`exchange-*` 不写 `runs/index.json`）。 |

### 域 3：资料导入与文档解析（4 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 18 | `import_source` | `cad2sim/runtime/tool_defs/project.py:122` | `role` 缺 `"diff_base"` | **P1** | P1-05, P2-04 | 无法按 `diff_base` 上传对比图；上传 DXF 清空既有 `design`；拒多行 Base64；单工程丢外部 registry。 |
| 19 | `register_source` | `cad2sim/runtime/tool_defs/project.py:324` → `cad2sim/plugins/outputs/mcp_server.py:29` | 缺 `role` 参数 | **P1** | P1-05, P1-42 | 无法登记非订单参考表与对比图；单工程 MCP 返回割裂。 |
| 20 | `parse_sources` | `cad2sim/runtime/tool_defs/project.py:324` → `cad2sim/plugins/outputs/mcp_server.py:35` | 一致（桥接） | **P0** | P0-13, P0-14, P1-01, P1-02, P1-06, P1-09, P2-03 | PPTX 全丢；无锁覆写共享 `cad.json`；路网吸附与核验冲突；DWG 镜像与米制弯道扁平化失真；多表/MD/JSON 丢数据；MTEXT `\pxqc;` 残留。 |
| 21 | `read_document` | `cad2sim/runtime/tool_defs/project.py:303` | 漏 `.markdown`、虚报 `.xls` | **P1** | P1-03, P1-05, P1-06, P2-04 | 无 `ctx` 时任意文件读取越界；PPTX 丢备注/SmartArt 且页码易错；默认登记非订单 Excel 报错不可读。 |

### 域 4：图纸核图、空间测量与差异对比（7 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 22 | `inspect_drawing` | `cad2sim/runtime/tool_defs/cad.py:77` | `layers: []` 静默返全图层 | **P1** | P1-02, P1-07, P2-06, P3-06 | 世界 AABB 分组拆散旋转块、丢块文字、不校验 `unit_mm`；大图 SVG 体积无上限。 |
| 23 | `inspect_entities` | `cad2sim/runtime/tool_defs/cad.py:85` → `cad2sim/plugins/outputs/mcp_server.py:39` | 一致（桥接） | **P1** | P1-02, P1-07, P1-42 | 不校验 `cad.json` 是否过期或被草稿污染；缺 `unit_mm`/`sha256` 元数据；单工程 MCP 信封割裂。 |
| 24 | `locate_labels` | `cad2sim/runtime/workflows.py:177` | 一致 | **P1** | P1-02, P1-07, P2-03 | 仅查 `entity["text"]`，100% 漏检 `INSERT` 块 `attributes` 与 `nested_texts`。 |
| 25 | `query_region` | `cad2sim/runtime/tool_defs/cad.py:88` | 底层 `layers` 未暴露 | **P1** | P1-08 | 草稿态/恢复态无 `layout` 抛未捕获 `AttributeError` 崩溃；漏检横穿区域的输送段且无 `zones`。 |
| 26 | `measure_geometry` | `cad2sim/runtime/tool_defs/cad.py:113` | `p1`/`p2` 缺长度、`unit_m` 缺正数 | **P0** | P0-16, P1-07, P1-08, P2-06 | `connections` `tol=1.0` 致米制误连通且与 `plan_routes` 冲突；`candidates` 字段名不兼容；`p1=[10]` 抛未捕获 `IndexError`；负 `unit_m` 算负距离。 |
| 27 | `diff_layouts` | `cad2sim/runtime/tool_defs/cad.py:143` | `scope="project"` 却拒 `project_id` | **P0** | P0-15, P2-07 | 跨单位相减错算；`zones` 查不存在 `polygon` 全漏；路网漏检 `bidirectional`；默认箱距 `0.5` 与 `diff_cad` 不一致。 |
| 28 | `diff_cad` | `cad2sim/runtime/tool_defs/cad.py:85` → `cad2sim/plugins/outputs/mcp_server.py:63` | 缺 `item_pitch_m` 参数 | **P0** | P0-12, P0-15, P1-42, P2-06, P2-27 | 不传工程 `design` 致自定义图层零差异或单位错 1000 倍；未校验路径边界；单工程 MCP 信封割裂。 |

### 域 5：业务台账、角色与规则核验（6 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 29 | `upsert_requirement` | `cad2sim/runtime/tool_defs/modeling.py:102` | `status` 缺 enum | **P1** | P1-11, P1-12, P2-09 | `status="implemented"` 填非 Q04/Q06 的 `check_method` 过 `verify_project` 却在 `run_simulation` 崩溃；不阻断 `confirm_design`。 |
| 30 | `list_requirements` | `cad2sim/runtime/tool_defs/modeling.py:192` | 一致 | **通过** | — | Schema、handler 与底层读取一致，只读安全（但产物喂给 `run_checks` 受 **P0-17** 阻断）。 |
| 31 | `add_question` | `cad2sim/runtime/tool_defs/modeling.py:101` | `consequence` 禁默认空串 | **P1** | P1-12, P2-09 | 不阻断 `confirm_design`/`confirm_change`/`create_experiment`；重名 `question_id` 静默吞并。 |
| 32 | `resolve_question` | `cad2sim/runtime/tool_defs/modeling.py:212` | `question_id` 缺 `minLength:1` | **P1** | P1-12, P2-09 | 仅改状态不回写参数，也不清除 `draft.questions` 或 `tplq-*`；`answer=[]/{}` 绕过判空。 |
| 33 | `resolve_roles` | `cad2sim/runtime/tool_defs/modeling.py:259` | 一致 | **P1** | P1-08, P1-15 | 草稿期无 `layout` 抛未捕获 `AttributeError`；依赖非标准 `br.main` 误报缺支线；`role_aliases` 零下游闭环。 |
| 34 | `validate_rework_rule` | `cad2sim/runtime/tool_defs/modeling.py:238` | `scope="project"` 却拒 `project_id` | **P0** | P0-03, P2-07 | 与 `rework_loop` 模板字段完全不兼容；`max_rework=True` 误判 `ok`；下游零执行闭环。 |

### 域 6：工艺编译、路由建模与设计确认（8 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 35 | `list_process_templates` | `cad2sim/runtime/tool_defs/modeling.py:283` | 一致 | **P1** | P1-42 | 工具自身正常，但 CLI 漏豁免致无 `--dir` 调用静默创建 `workspaces/` 目录。 |
| 36 | `describe_process_template` | `cad2sim/runtime/tool_defs/modeling.py:306` | `template_id` 正则与 Schema 冲突 | **P1** | P1-42, P2-08 | 加载器禁连字符 `-`、损坏模板一律吞为 `unknown_template`；CLI 调用静默建目录。 |
| 37 | `apply_process_template` | `cad2sim/runtime/tool_defs/modeling.py:329` | 缺 `independent_lines`/`resolutions` | **P0** | P0-02, P1-11, P1-13, P1-14, P2-08 | 7/8 模板无法闭环；`rw_defect_rate` `"ratio"` 单位必炸；`shift_cutoff` 语义 180° 反转；`blocking=False` 误阻断仿真；`audit_bindings` 零消费。 |
| 38 | `plan_routes` | `cad2sim/runtime/workflows.py:101` | 一致 | **P1** | P1-14, P2-10, P3-02 | 返回 `patch` 与后续 `propose_design` 浅合并互覆盖；`_interior` 容差量纲错误；无 CAD 二轮丢线段。 |
| 39 | `compile_process` | `cad2sim/runtime/workflows.py:128` | 缺模板续编字段 | **P1** | P1-14, P2-08, P3-02 | 过期草稿 `base_revision` 死锁；跳过 `missing_sku_routes`；多轮丢非核心 `clauses_patch` 且重复换算非基准单位。 |
| 40 | `propose_design` | `cad2sim/runtime/tool_defs/modeling.py:110` → `cad2sim/plugins/outputs/mcp_server.py:44` | 一致（桥接） | **P1** | P1-02, P1-12, P1-14, P1-42, P2-10 | 浅合并抹除前序 `rules.paths`/`params`；无锁污染 `cad.json`；无法清除 `intent` 旧问题；硬编码 `DEPAL-0[34]`。 |
| 41 | `confirm_design` | `cad2sim/runtime/tool_defs/modeling.py:110` → `cad2sim/plugins/outputs/mcp_server.py:50` | 一致（桥接） | **P1** | P1-12, P1-17, P1-42, P2-11 | 绕过 `open_questions` 与 `requirements` 门禁；快照缺 `strategy`/`profile_key`；单工程 MCP 信封割裂。 |
| 42 | `compile_scenario` | `cad2sim/runtime/tool_defs/simulation.py:214` | 缺 `overrides` | **P0** | P0-08, P1-12, P1-21, P2-15 | OpenFlow3D 漏检 `release_minute`、错查 `process["mode"]`、小箱距截断净距；不检 `verify`/`plugin_status`；两引擎 `id_map` 异构。 |

### 域 7：受约束局部修改与版本回退（3 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 43 | `change_propose` | `cad2sim/runtime/tool_defs/modeling.py:113` | `changes` 缺子项定义 | **P0** | P0-04, P1-16, P2-08, P2-11 | 允许写入私有策略致仿真崩溃；3D `move` 崩溃；`rules` 旧值不回退 IR；单位漏检；漏检策略兼容性；端点绕过 `route_source`。 |
| 44 | `confirm_change` | `cad2sim/runtime/tool_defs/modeling.py:143` | 一致 | **P0** | P0-04, P1-12, P1-17 | 落盘私有策略瘫痪默认仿真；不检台账门禁；锁外 `ingest_all` 失败无回滚。 |
| 45 | `restore_revision` | `cad2sim/runtime/tool_defs/modeling.py:167` | 一致 | **P1** | P1-17, P2-11 | 改 `active_profile`/`plugins` 或旧无 `strategy` 快照锁死回退；不还原 `profiles` 也不清残留 `tplq-*`；重放返回值不规范。 |

### 域 8：仿真执行、工况对比与单车换盘（3 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 46 | `run_simulation` | `cad2sim/runtime/tool_defs/simulation.py:238` | 缺 `strategy_params` | **P0** | P0-04~06, P0-08~11, P1-19, P1-21~26, P1-42, P2-12~13, P3-01 | 核心执行面汇聚多项 P0/P1：私有策略崩溃、`conveyor` 串行丢他线、`palletizing` 因果倒置、`dual_line` 单批必败与幽灵定时器压低利用率 103 倍、OF3D 丢 `release_minute`/Q04 蒸发/无早停与缺 KPI、`trial=True` 跳守恒、`overrides` 污染交付、单工程 MCP 丢 `run_id`。 |
| 47 | `compare_profiles` | `cad2sim/runtime/tool_defs/project.py:324` → `cad2sim/plugins/outputs/mcp_server.py:61` | 无参（不可指定策略/工况/引擎） | **P1** | P0-04, P0-09, P0-10, P1-20, P1-42, P2-27 | 缺 `baseline.json` 时静默丢弃基准工况；默认策略与 `run_simulation` 冲突；绕过 `evaluate_bundle` 与后置守恒审计；丢双线/出货指标。 |
| 48 | `simulate_exchange` | `cad2sim/runtime/workflows.py:190` | 一致（绑定 `exchange.schema.json`） | **P1** | P1-27, P1-30 | 队列非空时拒绝充电并打断充电致低电耗尽；`trigger_pct=0` 判死；与 `audit_exchange` 存在 10 倍容差漂移；游离于 `list_runs` 与确认门禁之外。 |

### 域 9：独立质量审查、事件追踪与根因分析（9 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 49 | `verify_project` | `cad2sim/runtime/tool_defs/quality.py:148` → `cad2sim/plugins/outputs/mcp_server.py:55` | 缺 `overrides` | **P1** | P1-11, P1-16, P1-26, P1-42, P2-13 | 单工程 MCP 返回裸 dict；`PhysicsValidator` 漏检钩子支持与完整单向连通；`VerificationGate` 死渲染且遇 `None` 崩溃；阻塞不返明细。 |
| 50 | `run_checks` | `cad2sim/runtime/tool_defs/quality.py:167` | `requirements` 错为 `object`、禁 `events`/`layout` | **P0** | P0-08, P0-17, P1-29, P1-32, P2-17, P3-04 | `requirements` 传数组拒收/传字典 `AttributeError` 崩溃；OF3D 输送段蒸发；`Q05`/`Q04-rework` 恒过；`Q07` 放行 OF3D 顶层篡改；`Q08` 丢 `target_boxes`；业务 fail 抛异常丢报告。 |
| 51 | `audit_run` | `cad2sim/runtime/workflows.py:61` | 一致 | **P0** | P0-11, P1-32, P3-02 | `dual_line` 单批运行 100% 误报 `Q06`/`Q08` 失败并阻断交付；非输送/非出货模式几乎无物理/并发核验；OF3D 报 `failed` 而非 `unsupported`。 |
| 52 | `audit_exchange` | `cad2sim/runtime/workflows.py:228` | 一致 | **P1** | P1-30, P3-02 | 与引擎 10 倍停机容差漂移误拒合法仿真；缺 `at_dock` 状态机核验致跳过对接可逃逸；漏校等待时长与单线阻塞指标。 |
| 53 | `diagnose_run` | `cad2sim/runtime/tool_defs/quality.py:310` | 一致 | **P1** | P1-29, P1-31, P2-17 | 未完工截断运行伪造清场时间并算出虚高 5~20 倍吞吐量；无卡车模式以 `full` 报 `trucks`；省略 `run_id` 看不到 OF3D；超 72h 切片截断。 |
| 54 | `get_events` | `cad2sim/runtime/tool_defs/quality.py:202` | 缺 `offset`/截断字段 | **P1** | P0-08, P1-29, P2-16 | 无分页静默截断 500 条后事件；原生丢 AGV/直发/真实工位且 `agv` 模式伪造拆码垛；OF3D 错映 track 且无 `order_id`；省略 `run_id` 看不到 OF3D。 |
| 55 | `trace_load` | `cad2sim/runtime/tool_defs/quality.py:232` | `object_id` 缺 `minLength:1` | **P1** | P0-08, P1-29, P2-16 | 继承全部事件提取缺陷（WIP 异位召回箱托父子断裂、无法查 AGV/直发托盘）；`parents` 忽略 `parent_id` 且未去重。 |
| 56 | `explain_wait` | `cad2sim/runtime/tool_defs/quality.py:257` | `window_s` 缺 `minimum:0`、`target_id` 缺 `minLength:1` | **P1** | P1-28, P1-29, P2-16 | 全部真实引擎从未输出 5 种等待 action，在一切真实运行上恒返 `evidence_backed: false`；截断取最早 20 条而非最近。 |
| 57 | `inspect_issue` | `cad2sim/runtime/tool_defs/quality.py:284` | `checks_report` 无子结构约束、`window_s` 允许负数 | **P0** | P0-18, P1-29, P2-16 | 传入 `run_checks`/`audit_run` 完整信封静默返 `has_issue: false`；漏识别 `order_id`/`actors`/`vehicle_id`；`unverified` 遮蔽 `fail`；有 `object_id` 时忽略时间窗口。 |

### 域 10：冻结实验管理与多方案自动寻优（17 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 58 | `list_strategies` | `cad2sim/runtime/tool_defs/optimization.py:405` | 一致 | **P1** | P1-33, P3-08 | `ContinuousStrategy` 未覆写 `supported_engines` 致非双线误列；CLI 无 `--dir` 传 `project_id` 静默忽略工程扩展；未知过滤返空。 |
| 59 | `validate_strategy` | `cad2sim/runtime/tool_defs/optimization.py:429` | 一致 | **P1** | P1-33 | 私有扩展跳过 Schema 校验与 `supported_engines`；`continuous` 非双线误过、`max_wait_s=0.0` 误过；显式 `engine_mode` 与工程 `process` 矛盾；私有扩展 `code_digest` 碰撞。 |
| 60 | `create_strategy_extension` | `cad2sim/runtime/tool_defs/optimization.py:620` | 暴露已禁用沙箱参数 | **P0** | P0-04, P1-34, P2-21 | 采纳后直接瘫痪正式 `run_simulation`；不随实验快照冻结，升级版本破坏旧实验运行与复现；`supported_engines` 未强制生效。 |
| 61 | `create_experiment` | `cad2sim/runtime/tool_defs/optimization.py:456` | 未检 `min<=max`、`constraints` 死字段 | **P1** | P1-34, P2-20 | 绕过 `open_questions`/未决需求门禁；未冻结私有策略；多工况仅合并首工况；中文 `active_profile` 触发正则失败；不支持 OF3D。 |
| 62 | `propose_candidates` | `cad2sim/runtime/tool_defs/optimization.py:490` | 一致 | **P1** | P1-33, P2-20 | `batch_policy`/`lane_release_policy` 误以 `"default"` 判默误拒合法提案；私有扩展跳过参数校验；放行 `spread_by_batch` 等致双线崩溃；允许向运行中实验提案。 |
| 63 | `run_experiment` | `cad2sim/runtime/tool_defs/optimization.py:517` | 漏 `expected_version`、吞 `refused` | **P0** | P0-06, P0-07, P1-34, P2-20 | `max_wall_seconds` 到期永久误杀健康候选为 `timeout/failed`；旧采纳 `design.rules` 毒化新候选；spawn worker 丢父 `registry`；`continuous` 预估偏低突破预算；部分重排吞 `refused`。 |
| 64 | `optimize_experiment` | `cad2sim/runtime/tool_defs/optimization.py:653` | `max_rounds` 1..10 仅 3 阶段 | **P1** | P0-06, P1-35 | 暂停恢复后永久遗弃本轮剩余 `pending_candidates`；`reserve_verification_solves` 扣留失灵；硬编码 `policy-composite` 无视白名单；`max_rounds=1/2` 伪造 `space_exhausted`；验证种子无超时保护。 |
| 65 | `compare_experiment` | `cad2sim/runtime/tool_defs/optimization.py:681` | 默认 `persist` 与底层相反 | **P1** | P1-36, P2-18, P2-19 | 忽略 `hard=False` 软约束且与 `audit.json` 在成本/AGV 约束上分裂；忽略 `scenario.weight`；减配省资源 Layer B 永输高资源基准；Pareto 支配表互相覆盖；成本模型漏计。 |
| 66 | `deliver_experiment` | `cad2sim/runtime/tool_defs/optimization.py:706` | 一致 | **P0** | P0-21, P0-23, P1-38, P1-40, P2-22 | 对比页诊断表字段错配两列恒空；产出 `compare_25d.html` 触发 `check_html_ui` 4 项违规；强制 `persist=True` 拒导出已归档实验；吞掉 `underlay` 异常；缺卡车动画/视觉/弹窗；缺 `verify_under_lock` 与首推荐保底。 |
| 67 | `deliver_candidate` | `cad2sim/runtime/tool_defs/optimization.py:733` | 一致 | **P1** | P0-23, P1-38, P1-40, P2-22 | `page_id` 缺 `scenario_id`/`seed` 致同候选多工况静默互覆盖；吞掉 `underlay` 异常；漏传 `delivery_checks`；缺 `verify_under_lock`。 |
| 68 | `propose_adoption` | `cad2sim/runtime/tool_defs/optimization.py:761` | 一致 | **P0** | P0-04, P0-05, P0-06, P1-37, P2-22 | 采纳私有扩展瘫痪 `run_simulation`；非双线 `conveyor` 采纳触发 `extra="forbid"` 失败或正式运行退化；双线采纳永久毒化后续实验；Layer B 扩容漏 `extra_starts`；与 `changes.py` 白名单及 `active_profile` 冲突。 |
| 69 | `reproduce_candidate` | `cad2sim/runtime/tool_defs/optimization.py:788` | 标 `simulate` 但只读也写盘 | **P1** | P1-39, P2-20 | 未校验 `scenario_id`（`execute=True` 抛 `StopIteration` 记空错误并白扣预算）；绕过 `paused`/`running` 与时间预算无超时保护；不校原始 trace 且多候选共写单文件互相覆盖。 |
| 70 | `experiment_status` | `cad2sim/runtime/tool_defs/optimization.py:546` | 一致 | **P2** | P1-34, P2-20 | 主体逻辑清晰；并行执行中途 `wall_seconds` 虚高后跳回；`stale` 未感知私有策略变更。 |
| 71 | `pause_experiment` | `cad2sim/runtime/tool_defs/optimization.py:569` | 一致 | **P2** | P2-20 | 允许暂停已 `completed`/`failed` 终态实验，破坏终态与原 `stop_reason`。 |
| 72 | `resume_experiment` | `cad2sim/runtime/tool_defs/optimization.py:595` | 一致 | **P1** | P1-39 | 损坏隔离漏更新 `candidates/<cid>.json` 致磁盘分裂；残留 `failed` 尝试致循环失败；无条件重置已完/已败实验为 `ready`；Windows `OpenProcess` `winerror=5` 阻断恢复。 |
| 73 | `archive_experiment` | `cad2sim/runtime/tool_defs/optimization.py:816` | 一致 | **P1** | P1-38, P3-08 | 归档后导致只读 `deliver_experiment` 报错不可用；写锁外读 `load_deliveries()` 有轻微竞态。 |
| 74 | `distill_strategy` | `cad2sim/runtime/tool_defs/optimization.py:842` | `provider` 错标 `cad2sim.recipes` | **P1** | P1-39, P2-21 | 硬编码伪造 `missing_evidence`/`recovery`/`dependencies` 全为 `True` 绕过晋级门禁；丢弃 `rule_overrides` 与扩展 `policies` 定义；泄露扫描可被大小写/去后缀绕过。 |

### 域 11：结果交付与可复用能力/配方（14 个工具）

| # | `tool_id` | 实际注册位置 | Schema / Handler 一致性 | 最高严重度 | 关联缺陷 | 核心审查结论 |
|---:|---|---|---|---|---|---|
| 75 | `deliver_run` | `cad2sim/runtime/tool_defs/delivery.py:232` | 一致 | **P0** | P0-11, P0-23, P1-22, P1-40, P2-23 | `html-bundle` 单页与多页门户均无法通过 `check_html_ui`（含 `0ac649d` `srcdoc` 误报）；单页修改后发布第二页静默丢原页；损坏多页文件抛未捕获 `IndexError`；OF3D 非默认 `seed` 拒发且缺 `verify_under_lock`；不同格式返回结构/`artifacts`/`run_id` 不统一；`web-25d` 忽略 `conflict_policy`（注：`report-html` 单独可过 `check_html_ui`）。 |
| 76 | `export_project` | `cad2sim/runtime/tool_defs/project.py:324` → `cad2sim/plugins/outputs/mcp_server.py:69` | 靠兜底桥接注册 | **P1** | P0-23, P1-19, P1-40, P1-42, P3-02 | 易导出被 `overrides` 污染的 `trace.json`；单页冲突丢原页；单工程 MCP 返回裸 dict 且冲突丢结构化数据；`artifacts=[]`、`run_id=None`。 |
| 77 | `export_exchange` | `cad2sim/runtime/workflows.py:210` | 一致（绑定 `exchange_map`） | **P0** | P0-23, P1-02, P1-40, P2-14, P3-11 | Python/JS 求解器跨语言高度一致；但产出 `exchange.html` 触发 `check_html_ui` 2 项失败；旧工程同 `run_id` 多布局文件会锁死合并；漏传 `backup_path` 与 `artifacts`；`exchange.html` 存在 SOC 起点裁切与最低电量错配色。 |
| 78 | `migrate_deliverables` | `cad2sim/runtime/tool_defs/delivery.py:325` | 互斥参数未入 Schema | **P1** | P1-40, P1-41, P3-12 | 拒绝合法新版 `ReportHtmlPlugin` v0.2.0 `kpi_report.html`，却放行 78B 伪造文件直接发布；`report-html`/`openflow3d-html`/`exchange` 迁移缺内容 provenance 校验；同 `run_id` 多换盘页永久卡死合并；摘要核对失败抛未捕获 `RuntimeError`。 |
| 79 | `list_capabilities` | `cad2sim/runtime/tool_defs/recipes.py:106` | `state`/`kind` 缺 enum | **P0** | P0-19, P3-12 | `cad2sim/recipes/catalog.json` 3 项能力参数名与真实配方/工具严重漂移（按其调用 `audit_order_handover` 必败）。 |
| 80 | `list_recipes` | `cad2sim/runtime/tool_defs/recipes.py:64` | 一致 | **P2** | P0-19, P1-42 | 仅列内置配方不含工程私有配方；未提示内置配方实际含 `simulate` 副作用。 |
| 81 | `run_recipe` | `cad2sim/runtime/tool_defs/recipes.py:80` | `side_effect` 误标 `read_only` | **P0** | P0-19, P1-42, P2-24 | 内置 `audit_order_handover` 四重失效；`compare_fleet_configs` 可正常跑通但实跑 2 次无守恒试算却标 `read_only`；可绕过已停用旧版配方；项目/内置配方错误码与 `project_id` 处理分裂；多步 `failed` 可被降级为 `unverified`。 |
| 82 | `extract_recipe` | `cad2sim/recipes/project.py:194` | 一致 | **P2** | P2-24 | 成功剥离字面参数值与跨工程校验；但 `READERS` 漏 `diagnose_run`/`audit_exchange`；不生成 `outputs` 也不自动串联步骤间 `${steps.*.data}` 引用。 |
| 83 | `project_recipes` | `cad2sim/recipes/project.py:201` | 一致 | **通过** | — | Schema、handler 与持久化存储完全一致，只读安全，未发现实质缺陷。 |
| 84 | `save_recipe` | `cad2sim/recipes/project.py:203` | 一致（绑定 `recipe.schema.json`） | **P2** | P2-24 | 乐观锁与版本不可覆盖保护有效；未校验引用参数类型与目标工具 Schema 兼容性，占位符空白处理与 `runner.py` 不一致。 |
| 85 | `review_recipe` | `cad2sim/recipes/project.py:212` | 一致 | **P1** | P0-19, P2-24 | 评审门禁设计规范；但受 `cad2sim/recipes/runner.py:205` 连带影响，任何包含 `not_applicable` 检查项的项目配方试用永远失败无法启用。 |
| 86 | `disable_recipe` | `cad2sim/recipes/project.py:164` | 一致 | **P1** | P1-42 | 未清除历史版本 `verified=True`，后续启用同 ID 新版后，已停用旧版可通过 `run_recipe(version=old)` 绕过限制继续执行。 |
| 87 | `compose_report_html` | `cad2sim/runtime/tool_defs/delivery.py:264` | `tabs`/`sections` 缺子项契约 | **P0** | P0-22, P0-23, P1-43 | 允许任意工程外绝对/穿越路径直接写文件并绕过 `publish_html` 破坏台账；复用官方单页/多页 `deliver_run` 仿真页签 100% 失败（缺页签或被 `cad2sim/gui/static/viewer_25d.html:12` 的 `#b45309` 自我拦截）；存在 4 类视觉校验绕过。 |
| 88 | `check_html_ui` | `cad2sim/runtime/tool_defs/delivery.py:301` | `kind` 错标 `standard` | **P0** | P0-22, P0-23, P1-43 | 允许任意工程外绝对路径读文件；官方 5 套交付模板中 4 套（`html-bundle`/`compare_25d`/`exchange`/`offline_pages`）均无法通过本门禁（含 `0ac649d` `srcdoc` 误报）；存在 4 类绕过向量；违规时返回 `status="failed"` 违背工具信封规范。 |

---

## 七、分阶段修复优先级路线图

### 复审校准与执行基线（0ac649d）

- 前六节保留原审查证据与当时行号，106 个编号为问题组，可能含多个子项。54 项复现为原报告统计，不能推断其余项全部成立或每个示例都适用于所有模型。本次核对 88 个工具名和 11 个分组，执行时以实际代码、契约及可重复案例为准。以下校准优先于原建议。
- 先独立复审 47c106a..0ac649d 的单文件发布、浅色组装、页签切换及图纸豁免。提前处理 P0-22、P0-23、P1-43 及相关 P1-40、P2-26、P3-10、P3-13。验收覆盖单页复用、多页递归检查、损坏和手工修改、同类页、重复标识、外部路径与原子回滚。只允许在绑定工程内发布唯一正式文件，页签来源须明确，保留未变页的字节及历史证据。图纸豁免仅限图形及图例，不能吞掉一般 UI。
- Phase 0 补 P2-01、02、05～07 的入口、24～26 的注册与配方，P3-02～05、12 的协议与发现。按实际信任来源加载插件，列表不执行工程代码。不靠广泛吞异常掩盖输入错误。独立工具按显式根目录授权，检查不通过仍保留完整报告。
- Phase 1 补 P1-25，P2-12、13、15，P3-01、07。基准和候选保持同口径。验证截断、并行、同刻事件、订单守恒、时间单调和跨语言换盘一致性。按 docs/AI.md 保留独立换盘研究和来单可中断约定，耗尽本身可以是有效测算结果，不擅自改变调度假设。无法保真编译的引擎组合须明确拒绝。
- Phase 2 按下列四组顺序推进。实验补 P2-18～22、P3-08，验证冻结、预算暂停恢复、采纳后正式复算与新实验隔离。建模补 P1-05、06，P2-04、05、07～11，验证多资料、单位、台账、过期稿、回退和恢复。模板不支持的执行语义须明示，禁止当作已执行。CAD 补 P2-03、06、10、P3-06，以物理同图等价、真差异、原始坐标不变为准。质量补 P2-16、17、P3-04，验证缺证据、篡改、分页和真实等待。项目 Git 只重建可再生数据，不提交运行缓存。
- Phase 3 补 P2-14、22、23、26、27，P3-09～13。验证旧格式来源与摘要、候选/换盘多页不互覆、离线定位与诊断显示、兼容 CLI 与标准入口一致。拒迁时原件及台账不变。
- 各阶段只在临时工程内做正反例，复查逻辑与兼容性，执行全量 unittest、合同检查、工具目录再生成与 CLI 清单核对，检查差异后仅提交相关文件。最后跨阶段复审，逐项记录修复、按契约保留或未验证范围，补回归后单独提交。

### Phase 0：安全止血与立即可用性修复（优先度最高）
1. **消除 RCE 与路径越界**：移除 `plugins.yml` 自签 `trusted_by_user` 逻辑，`list_projects` 禁止实例化 `Cad2SimHub` 并做单工程故障隔离（**P0-01、P1-10**）；`read_document`、`compose_report_html` 与 `check_html_ui` 强制工程目录沙箱边界，`compose_report_html` 改为经 `ProjectWorkspace.publish_html` 原子发布（**P0-22、P1-03**）。
2. **修复协议与入口崩溃**：修复 MCP `initialize` `params: null` 崩溃与单/多工程双轨分裂（**P0-20、P1-42**）；修复 `ToolCatalog.call_tool` 异常捕获边界（补齐 `AttributeError`/`TypeError`/`IndexError`/`RuntimeError`）与 CLI `--args` 校验及只读豁免（**P1-08、P1-42**）；修复 `check_environment` `parents[3]` 路径错误（**P1-04**）。
3. **修复直接崩溃或死锁的高频组合工具**：修正 `run_checks` 的 `requirements` Schema 为 `array`（**P0-17**）；让 `inspect_issue` 兼容解包标准信封 `data.checks`（**P0-18**）；修复 `audit_order_handover` 配方与 `cad2sim/recipes/runner.py:205` `not_applicable` 误判及 `catalog.json` 漂移（**P0-19**）；修复 `disable_recipe` 吊销 `verified`（**P1-42**）；消除全 5 套官方交付模板与 `check_html_ui`/`compose_report_html` 的自我拦截死锁（含 `srcdoc` 转义 SVG 处理），并堵住 4 类视觉门禁绕过（**P0-23、P1-43**）。

### Phase 1：仿真内核与多引擎数据保真修复
1. **修复原生引擎失真与崩溃**：
   - `conveyor`（`cad2sim/kernel/operations.py`）：取消全局标量 `last` 改为按独立入口调度，防止他线连带清零，透传 `service_noise`（**P0-09**）。
   - `palletizing`（`cad2sim/kernel/engine.py`）：重做 `Fleet.book` 事件时序，消除未来行程阻断早先补料的因果倒置（**P0-10**）。
   - `dual_line` / `shipping`（`cad2sim/kernel/dispatch.py`、`cad2sim/quality/audit.py`、`cad2sim/kernel/shipping.py`、`cad2sim/kernel/dual_line/fleet.py`）：修复 `rules.batch` 与 `audit_run` 口径一致、纯直发防除零与 `duration_s` 覆盖直发完工（**P0-11**）；取消或截断残留唤醒定时器修复 103 倍利用率崩塌（**P1-24**）；修复端口按到达时序预约（**P1-23**）；补 `ConservationGuard` `1e-6` 浮点容差（**P1-26**）。
   - `exchange`（`cad2sim/kernel/exchange.py`、`cad2sim/quality/exchange.py`）：统一 `EPS=1e-8`，验证低电边界与 `at_dock` 状态机核验（**P1-27、P1-30**）。
2. **修复 OpenFlow3D 适配器**：使用 `process_mode(process)` 拦截非输送模式、支持或报出 `release_minute` 损失、修正 `Track.enter -> enter_segment` / `Source.created -> enter_system` / `Sink.consumed -> handover` 事件映射，补齐完工早停、`seed` 导出与 `trace.schema.json` KPI 归一化（**P0-08、P1-21、P1-22**）。
3. **修复仿真运行隔离**：禁止带 `overrides` 的试算覆写默认 `ir/trace.json`，`trial=True` 统一经 `evaluate_bundle` 执行守恒审计，`compare_profiles` 保留 `baseline` 并开放策略/工况参数（**P1-19、P1-20**）。

### Phase 2：实验采纳、工艺模板、CAD 识图与独立诊断闭环修复
1. **打通实验采纳与寻优闭环**：为正式工程持久化 `strategy_params` 并统一经 `resolve_strategy_instance` 加载私有策略扩展（彻底根治 **P0-04、P0-05、P0-06**）；修复 `max_wall_seconds` 误杀健康候选（**P0-07**）；逐项修复策略校验与 `batch_policy` 默认值（**P1-33**）、实验冻结私有策略与门禁（**P1-34**）、寻优暂停恢复与预算保留（**P1-35**）、软约束/权重/省资源评选（**P1-36**）、Layer B 扩容 `extra_starts`（**P1-37**）、归档实验只读导出与 `deliver_candidate` 防覆盖（**P1-38**）、终态恢复与 `distill_strategy` 真实门禁（**P1-39**）。
2. **打通工艺模板与建模台账**：修复 `rework_loop` `"ratio"` 单位、`shift_cutoff` 语义反转、显式区分引擎已支持与仅文档记录的模板项、`blocking=False` 非阻断状态、`propose_design` 深度合并、草稿与正式 `cad.json` 隔离、`change_propose` 3D move/IR 旧值/策略校验、`restore_revision` 与 `project_restore` 重建闭环（**P0-02、P0-03、P1-01~02、P1-11~18**）。
3. **修复 CAD 几何与差异对比**：`diff_cad` 透传工程 `design`、`road_snap_mm` 与 `check_layout` 容差对齐、`dwg.mjs`/`underlay.mjs` 几何统一与按单位缩放扁平化、`diff_layouts` 先换算单位再比较并补 `zones`/路网、`measure_geometry(connections)` 物理单位容差对齐 `plan_routes`、`locate_labels` 扫描块属性与嵌套文字（**P0-12~16、P1-07~09**）。
4. **修复独立质量诊断真实性**：原生/OF3D 事件适配器补发真实等待/AGV/直发事件并区分 `agv` 模式，令 `explain_wait` 在真实运行上生效；修复 `diagnose_run` 未完工运行虚高吞吐与非卡车指标；补齐 `Q07` OpenFlow3D 顶层 diff 与 `audit_run` 非输送物理核验（**P1-28~32**）。

### Phase 3：离线交付、迁移一致性与前端渲染完整性修复
1. **保护离线多页交付与迁移**：修复 `migrate_deliverables` 拒收新版 `ReportHtmlPlugin` v0.2.0 并补齐全格式内容 provenance 校验（**P1-41**）；修复单页修改后发布第二页抹除原页、`offline.unpack` 损坏保护与同 `run_id` 多换盘页 `page_id` 冲突（**P1-40**）。
2. **修复离线 HTML 渲染与卫生**：对齐 `cad2sim/gui/static/compare_25d.html:793` 诊断表字段名并补齐装车卡车/视觉/弹窗（**P0-21、P1-40**）；修复 `generic_25d.js` 空 `geometry_check` 崩溃、移除双线 JS 设备名硬编码、`exchange.html` SOC 曲线上限与最低电量卡片配色（**P1-40、P2-14**）；清理 `docs/standards/ui-readability.md:3` 本地绝对路径并收口 `cad2sim/cli.py` 旧子命令边界（**P2-27、P3-13**）。

---

## 八、执行复核（2026-12-30）

前六节描述原始审计时的状态，第七节是修订后的计划基线。以下结果按问题组归档。同一编号可能包含多个独立缺陷，表中列出本次实际处理的行为和剩余边界。未通过的环境验收单独列明。

### 8.1 版本和验证记录

从 0ac649d 开始，按父子关系保留提交。原仓库的 Git 元数据在本次运行环境内只读。提交位于独立的本地 Git 对象库中，工作树保留全部改动。没有推送或部署。

| 阶段 | 提交 | 本地检查记录 |
|---|---|---|
| 计划基线 | 51ae005 | 校准 106 组审计项和 11 个功能域。原环境 191 项中 6 项失败、9 项错误，后续改用短路径的隔离临时工程。 |
| HTML 专审 | a31fa4c | 复查 12 月 29 日 bd93a1e、999bf59、c96354f、3d6724b、0ac649d。复跑 19 项组装、检查与迁移测试通过。 |
| Phase 0 | c47c9ef | 入口和权限。全量 197 项，5 个模块报错或失败，修正后 8 项针对性复测通过。 |
| Phase 1 | cbdf038、5a49272 | 调度、引擎和换盘。早期全量 200 项，针对性复测 21 项通过。补充提交的独立快照 215 项，3 项环境失败、1 项检查点写入错误。该错误原样重跑通过，随后在 Phase 2 增加写入修复及回归测试。 |
| Phase 2 | eeb7233、a5d413c、aec7bc3 | 先实验，再建模、CAD 与质量。早期全量分别为 201、207 项。后续 22 项专项通过，独立快照 223 项通过 220 项。 |
| Phase 3 | 0b09e3b、418db5c | 交付和迁移。先全量 210 项，再做 20 项专项检查，独立快照 224 项通过 221 项。 |
| 整体复审 | 本节所在提交 | 同一运行的审查结果可在配方中引用，补充旧版确认摘要兼容、中英文工具索引校验与引擎入口时刻说明。核对工具清单、合同、未暂存文件和提交范围。 |

全量数是各阶段当时的发现数。专项复测、不同快照及最终全量之间有重叠，不能相加。三次补充提交的阶段快照以暂存树单独导出，按测试模块并行运行。收尾另在工作树中串行运行仓库规定的 unittest 发现命令。所有业务样本均由测试构造，未读写客户工程或把真实业务资料用作夹具。

### 8.2 处理范围与保留边界

| 编号 | 已核对的行为和受限范围 |
|---|---|
| P0-01、P1-03、P1-04、P1-10、P2-01、P2-02、P2-05、P2-25、P3-03、P3-05 | 工程不能自授外部插件信任。扫描项目不导入工程代码，坏清单单独报告。资料读取限已登记文件，检查插件可用性、依赖与 API 版本，修正环境路径与历史截断提示。输出校验已接入，质量和交付工具检查关键字段，部分旧工具仍只有对象级输出约束。 |
| P0-17～20、P1-42、P2-07、P2-24、P3-02、P3-04、P3-12 | MCP、CLI 和配方走统一工具入口，校验空参数、类型和工程绑定。检查报告保留失败证据，补齐检查所属工具、整车审查、配方撤销和调用结果引用。提取配方只在同一运行的审查信封或 data 完整匹配时建立引用，其他数据需显式参数绑定。 |
| P0-22、P0-23、P1-43、P3-13 | HTML 组装走工程发布服务，拒绝越界、嵌套违规和伪装的图纸豁免。校验器检查静态结构、样式和部分动态赋值，不能证明任意脚本在真实浏览器中的所有状态都合规。 |
| P0-08、P1-21、P1-22、P2-15、P3-07 | 校验工艺模式、引擎映射、KPI 和事件，保留原生首箱在一个箱距节拍后入线的已有口径。OpenFlow3D 明示多订单、定时放行、箱长与间距、重叠工位等无法保真的条件。非默认种子的离线 3D 导出仍明确拒绝。 |
| P0-09～11、P1-19、P1-20、P1-23～26、P2-12、P2-13、P3-01 | 输送入口独立预约，补给与成托取货按事件推进，试算隔离，按批核账，纯直发计入完工。端口可利用空闲时段，不抢占已有重叠预约。检查单向回程、分支同刻到箱、首批决策、货架容量与实际工位映射。保留预检、求解和独立回放核验，消除重复的模拟前检查。 |
| P1-27、P1-30、P2-14 | 换盘仍为独立研究，按去程、任务和回充距离判定电量边界，核对停机容差、停靠状态、Python 与 JS 同口径。耗尽是允许报告的结果。 |
| P0-04～07、P1-33～39、P2-18～22、P3-08 | 持久化采纳参数、冻结声明式私有策略，复算使用冻结定义。处理时间片、暂停恢复、预算预留、软约束、资源排序、成本与能耗缺证、分层支配关系及归档。正式采纳仍需策略在工程内可用。未将任意外部 Python 代码封入快照。 |
| P0-02、P0-03、P1-11～15、P2-08、P2-09 | 统一返工字段和比率、班次截断语义、非阻断问题、模板审计绑定与门禁。返工可单独校验和演算。原生主链未实现返工、AMR 充电和尾托策略混入，编译时显式提示，换盘走独立工具。 |
| P1-01、P1-02、P1-05、P1-06、P1-16～18、P2-04、P2-11 | 草稿和确认态隔离，合并增量设计，检查工况、问题、来源和修订。补多表混合订单、备注及页序、原文与单位。修正恢复、重复请求和写失败回退。旧工程含对比底图时按对应版本核验清单，主资料变化仍须重新确认。Windows 的状态文件遇错误 5 或 32 时最多重试三次，持续失败保留旧文件并报错。Git LFS 历史恢复仍待环境通过。 |
| P0-12～16、P1-07～09、P2-03、P2-06、P2-10、P3-06 | 对齐图纸上下文、物理单位、吸附与连通容差、DWG 展开、块属性和嵌套标注，核对区域、路网、工序名与零长线段。核图预览超过 10,000 个图元或 50,000 个点时省略 SVG，返回标志和完整候选统计，不改变仿真几何。 |
| P1-28、P1-29、P1-31、P1-32、P2-16、P2-17 | 追踪半托换工位、箱托关联、直发与车辆等待，返回分页匹配总数，校验缺证与截断，检查事件顺序、工序和回放变化。无显式等待证据时只报线索。 |
| P0-21、P1-40、P1-41、P2-23、P2-26、P2-27、P3-09～11 | 旧页与可复现运行逐字核验，无法唯一匹配时保留原件。区分历史换盘布局、候选工况与种子。锁内再次核验用于对比的成功尝试，包括未嵌入回放的种子。修正诊断表、回放、负荷条、SOC、页面定位、CLI diff 与 bench。CLI 元数据查询默认不加载未授权工程插件。 |

### 8.3 最终验收证据

- 在两个脱敏工程分别生成主仿真和 KPI 报告。根目录各保留一份 cad2sim_offline.html，抽出的主仿真页与最初导出字节相同，重新打包与正式文件字节相同。两份整页和四份子页通过静态检查。7 个 JS / MJS 文件和两个样本的 10 段内嵌脚本通过 Node 语法检查。
- 两个脱敏工程只复制配置、资料、设计、工况和确认历史到新目录，不带 IR 和运行目录。重建后逐项比较完工时间、KPI、箱流、车辆、调度结果，均一致。两条样本的完工时间分别为 42.5 秒和 665.0112525745365 秒。此项验证不覆盖 Git LFS 传输与历史检出。
- 独立构造 0ac649d 及更早的两种清单摘要。旧版带对比底图的样本在修复前被判为失效，恢复返回 conflict。补齐兼容后可确认并回退，修改主资料后拒绝恢复。版本、回退、检查及实验相关的 30 项专项测试通过。
- 工具注册清单与中英文索引逐组核对，共 89 个工具、11 个功能域。新增加的 verify_adopted_run 用于核对正式复算与采纳依据。工具目录由 scripts/gen_tools_doc.py 生成。
- 串行执行 `python -B -X utf8 -m unittest discover -s tests -v`，末轮 227 项，224 项通过，3 项失败，0 项跳过，用时 364.136 秒。14 份契约检查无错误，重新生成工具目录前后的 Git 对象摘要一致。检查点、旧版确认回退、实验策略反向排序均通过。

### 8.4 尚未通过的验收

| 用例 | 实际失败位置 | 尚缺证据 |
|---|---|---|
| `test_project_git_tracks_root_html_with_lfs_and_restores_old_tag`、`test_local_versions` | Windows 的 Git 启动 LFS 过滤进程时，sh.exe 在 NtCreateDirectoryObject 返回 0xC0000022。分别使用 Git 2.53.0 / LFS 3.7.1 和 Git 2.56.0 / LFS 3.8.1 均复现。 | 真实 LFS 对象入库、从旧标签检出并恢复工程 |
| `test_p9_compare_html_chinese_space_path_tamper_refusal_and_offline_browser` | 比较页生成、主回放保留、容量限制和篡改拒绝通过，随后 Playwright 启动 Edge 时抛出 TargetClosedError。 | 实际浏览器中的候选切换、定位与回放一致性、网络请求和脚本错误计数 |

以上用例保持原有失败断言。静态检查、独立 JS 测试、脱敏工程的重建结果都不能替代仍未通过的端到端验收。

### 8.5 最终收尾验收（2026-12-30，本地工程）

本节是 8.3–8.4 之后的复验结果；上面的失败记录保留作为历史，不能与本轮结果相加。

- 本地版本恢复改为从临时 Git 包取回历史，复制 LFS 对象后核验，再发布到新的同级工程。验证旧标签、恢复提交、无远端、原工程不变以及损坏对象拒绝恢复。离线比较页改为校验批次表首列编号及顺序，不再把同一区域内其他表的行计入批次。
- 在仓库的隔离临时目录运行完整串行 unittest（使用项目虚拟环境，-B -X utf8 -m unittest discover -s tests -v）：227/227 通过、0 失败、0 错误、0 跳过，用时 477.448 秒。8.4 所列 3 项均包含在本轮，日志位于 build/f083/full.log，不入库。
- 14 份契约检查无错误；CLI 工具清单 89 项、11 个功能域，生成的 Markdown 与 docs/TOOLS.md 正文完全一致。Ruff 严重错误规则 E9、F63、F7、F82 在源码、脚本、测试中通过；并非宣称全库所有风格规则零告警。4 个收尾文件的完整规则诊断与 cd84829 相同。
- 在全新脱敏双线工程复跑用户交付链：主仿真、KPI、实验比较和候选回放共用 1 个 HTML；通过本地 Git LFS 旧标签恢复 CAD、订单及 HTML，恢复后重新执行的仿真返回数据逐项一致。比较页候选切换和定位通过，网络请求和 JS 错误均为 0；主回放 5 个视角的坐标核验通过。日志位于 build/e084/e2e.log，不入库。此为离线合成样本验证，不是现场运行或武汉配零效率结论。
- 原 main 已从 0ac649d 快进到独立审查历史 cd84829，保留 11 个阶段提交；本节与最后两项修复及回归用例一并本地提交。临时日志、工程实例及独立 Git 库不纳入提交，不向远端推送。
