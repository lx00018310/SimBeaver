# PLAN-6 · CAD 识图鲁棒性、内核拆解与工艺规则模板沉淀

> 交接给实施 AI 与项目维护者。编制基线为仓库提交 `bb32a0d`（编制时工作树存在 `PLAN-5` 在途改动，见第 1.3 节协同边界）。本文为待实施计划，所有未勾选项均未验收。实施前先读仓库 `AGENTS.md`、`docs/ARCHITECTURE.md` 与本文。

---

## 1. 背景、决策原因与非目标边界

### 1.1 为什么优先做这三项（而不是跨语言重构）

当前 `cad2sim` 仓库已沉淀约 1.6 万行 Python 代码、12 份 JSON Schema 契约与全量自动化测试，产品处于**高频迭代业务建模能力、多行业项目复用落地**的阶段。现阶段真正制约交付效率与质量的瓶颈不是执行语言性能，而是以下三个工程短板：

1. **冷启动识图损耗高**：真实工业院 DWG/DXF 图纸普遍存在微缝断头、圆弧凸度、旋转厂区、块基点偏移、块内嵌字与 `INSUNITS` 误标，当前解析与识别链条遇到“脏图纸”容易断路或错配，导致人工修图与反复对齐成本高。
2. **核心单文件过度膨胀**：`cad2sim/kernel/dual_line.py` 已增长至约 2,982 行（仅 `LineSimulation` 单类就占约 2,400 行、70+ 方法），`cad2sim/runtime/tools.py` 已增长至 2,412 行。业务逻辑、物理设备原语、车队调度与决策评分高度耦合，修改单条调度规则的回归风险大，也无法对纯决策逻辑做独立单元测试。
3. **跨项目工艺口径无法高效复用**：现有 `cad2sim/recipes/` 偏向“工具调用编排”，而 `cad2sim/core/process_compiler.py` 硬锁死 `conveyor` 单模式且依赖脆弱的固定中文句式正则。每接一个新厂区项目仍需反复核对大量行业常规口径（尾托规则、专车/混跑、充电阈值、班次截断等）。

### 1.2 非目标边界（明确当前不做）

以下架构演进方案已评估，在未触达量化红线前**严禁在本次计划中夹带实施**：

- **不整仓重写为 TypeScript / Rust**：现有 Python 编排层与 `ezdxf`/`openpyxl` 生态运行稳定，整仓重写无短期业务产出。
- **不将前端离线 HTML 改造为 Vite + TypeScript 构建链路**：当前 `viewer_25d.html` + `generic_25d.js` 总计约 1,560 行、零构建摩擦；仅当离线 JS 突破 2,500 行、或明确引入真 3D 交互面板时再评估迁移。
- **不将仿真内核抽离为 Rust (`PyO3` / WASM)**：仅当单次仿真超过 15~30 秒、或启动百次级自动寻优出现明显算力瓶颈且核心调度规则已长期定型后，再启动跨语言局部重构。
- **严禁违反仓库受保护边界**：不得硬编码任何客户名、工厂坐标、私有订单；所有测试夹具必须彻底脱敏，真实业务数据严格留在 `.gitignore` 隔离的 `workspaces/` 内。

### 1.3 与 PLAN-5 的协同与前置条件

编制本计划时，工作树中 `cad2sim/kernel/dual_line.py`、`cad2sim/runtime/tools.py` 等文件存在 `PLAN-5` 的在途改动：

- **专项 A（CAD 识图鲁棒性）**：主要修改 `plugins/inputs/` 与 `tests/fixtures/`，与 `PLAN-5` 改动面基本正交，**可立即优先开展**。
- **专项 B（拆解 `dual_line.py` 与 `tools.py`）**：**必须以 `PLAN-5` 相关改动提交收口后的稳定基线为起点**，严禁在 `PLAN-5` 未落盘时大拆文件导致合并冲突。
- **专项 C（工艺规则模板沉淀）**：新建模板目录与渐进升级 `process_compiler.py`，可结合接下来 1~2 个真实项目交付同步提炼落地。

---

## 2. 总体推进路线与改动地图

推荐按 **专项 A → 专项 B（Step 0→1→2→3→4）→ 专项 C** 串行推进；每个子步骤保持独立可验收、独立可提交。

| 专项 | 目标模块（相对仓库根目录） | 核心收益 | 依赖前置 |
|---|---|---|---|
| **专项 A · CAD 识图鲁棒性** | `cad2sim/plugins/inputs/{dwg.mjs,cad_dxf.py,recognition.py}`<br>`tests/fixtures/cad_edge_cases/` | 打通 DWG/DXF 解析一致性，容忍真实工程烂图，自动输出拓扑诊断 | 无，可立即开工 |
| **专项 B · 超大单文件拆解** | `cad2sim/kernel/dual_line/`（由单文件演进为包）<br>`cad2sim/runtime/tool_defs/` + `cad2sim/runtime/tools.py` | 零破坏消除 3,000 行上帝类与 2,400 行工具单文件，让决策层可单测、可插拔 | 等待 `PLAN-5` 在途改动提交稳定 |
| **专项 C · 工艺规则模板沉淀** | `cad2sim/templates/process/`、`cad2sim/spec/process_template.schema.json`<br>`cad2sim/core/process_compiler.py` | 沉淀跨项目可复用工艺积木与必问口径清单，告别脆正则与重复对口径 | 无强依赖，建议结合真实新项目迭代沉淀 |

---

## 3. 专项 A · CAD 识图鲁棒性治理

### 3.1 现状问题清单（代码实锤）

| 编号 | 所在位置 | 真实缺陷 | 实际项目后果 |
|---|---|---|---|
| A-BUG1 | `cad2sim/plugins/inputs/dwg.mjs` | `LWPOLYLINE` 直接取顶点，丢弃 `bulge`（圆弧凸度）；`INSERT` 块未提取 `ATTRIB` 属性与块内嵌套文字；`blockBox()` 未处理非零 `basePoint` | DWG 弯道路径被拉直导致里程与碰撞失真；块内设备文字漏识别；偏心块位置漂移 |
| A-BUG2 | `cad2sim/plugins/inputs/cad_dxf.py` (`roads()`) | 节点合并依赖浮点严格相等 `tuple(p)`；T 型交点判定容差仅 `1e-6` | CAD 画图未开对象捕捉（差 `0.5~10 mm`）即导致 AGV 路网断路、寻路失败 |
| A-BUG3 | `cad2sim/plugins/inputs/recognition.py` (`recognize()` / `match_template()`) | 文字标注仅按“文字插入点到块中心距”匹配；模板尺寸用 `sizes[key] == template_sizes[key]` 严格相等 | 狭长设备（长输送线/货架）与引线标注易错配；图纸整体旋转或差 `1 mm` 时模板全部失效 |
| A-BUG4 | `cad2sim/plugins/inputs/cad_dxf.py` (`compile_cad()`) | `INSUNITS` 声明单位与指定单位不一致时直接抛错退出，缺少尺度合理性检查与受控覆盖开关 | 国内院常见 `INSUNITS=1`（标英寸实画毫米）图纸无法直接进入建模流程 |

### 3.2 分步实施计划（Step A0 → A5）

#### Step A0 · 建立脱敏“坏图纸回归夹具集”
- [x] 在 `tests/fixtures/cad_edge_cases/` 构建最小可复现脱敏夹具（覆盖 DXF，并尽量覆盖 DWG 样本或模拟 `read_cad` JSON 证据）：
  1. 带 `bulge` 圆弧弯道的 `LWPOLYLINE` 路网与输送线；
  2. 带非零 `basePoint`、旋转 37°、3 层嵌套与块内文字/`ATTRIB` 的设备 `INSERT`；
  3. 端点存在 `2 mm` 与 `8 mm` 微缝断头、以及 `30 mm` 悬空断头的路网；
  4. 狭长型输送线旁标注 + `LEADER`/`MLEADER` 引线标注；
  5. 整体旋转后的厂区图纸模板匹配样本；
  6. 声明 `INSUNITS=1`（英寸）但按毫米绘制的错误单位图纸；
  7. 含 AutoCAD 格式控制符（`\P`、`\fSimSun;...`、`%%C`、`\U+XXXX`）的 `MTEXT`/`TEXT`。
- [x] 编写先失败的回归测试 `tests/test_cad_robustness.py`，将上述 7 类边界逐一钉死。

#### Step A1 · 对齐 DWG 与 DXF 几何及文字提取语义
- [x] 修改 `cad2sim/plugins/inputs/dwg.mjs`：
  - 为 `LWPOLYLINE` / `POLYLINE` 实现 `bulge` 弧段插值离散化（弧弦误差控制在合理精度，与 DXF `flattening(0.1)` 口径对齐）；
  - 修正 `blockBox()`，扣除块定义 `basePoint` 偏移后再应用缩放、旋转与插入点平移；
  - 提取 `INSERT` 关联的 `ATTRIB` 文本列表，并递归采集块内嵌套 `TEXT`/`MTEXT`（保留转换后的世界坐标）输出为统一 `attributes` / 子文本证据；
  - 补齐 `LEADER` / `MLEADER` 箭头端点与文本锚点提取（DXF 侧在 `cad_dxf.py` 同步补齐）。
- [x] 在 `cad2sim/plugins/inputs/cad_dxf.py` 统一文字归一化函数：清洗 `MTEXT` 格式代码、`%%C`/`%%D`/`%%P` 及 `\U+XXXX` Unicode 转义，确保 DWG 与 DXF 进入 `recognition.py` 前字段结构完全一致。

#### Step A2 · 路网端点吸附容差与拓扑诊断报告
- [x] 重构 `cad2sim/plugins/inputs/cad_dxf.py` 中的 `roads(segments, snap_mm=5.0)`：
  - 引入可配置容差 `snap_mm`（默认值需兼顾精度与兼容性，确保既有测试夹具零偏移；同时支持在 `design.json` 显式配置）；
  - 先做基于空间网格的端点聚类吸附，再用容差距离判定 T 型端点落线段打断；
  - 显式记录每次自动吸附日志（原坐标、吸附后坐标、吸附距离），保证 1:1 原尺寸规范可追溯、不静默大幅改动几何。
- [x] 输出 `topology_diagnostics` 写入 CAD 证据：
  - 标出距离在 `(snap_mm, 50 mm]` 之间的疑似微缝悬空端点；
  - 标出孤立连通分量（非主路网的断联小段）及未打断的平面交叉点，供外部 Agent 与人工快速定位修图。

#### Step A3 · 升级标注归属与旋转不变模板匹配
- [x] 修改 `cad2sim/plugins/inputs/recognition.py` 的 `recognize()`：
  - 标注归属距离从“点到中心距”改为**点到设备包围盒/多段线边界的最短距离**（点落在包围盒内部时距离为 `0`）；
  - 若存在 `LEADER`/`MLEADER`，优先沿引线箭头末端命中目标图元，而非仅靠文字位置猜测；
  - 保留歧义拦截机制（双候选距离接近时仍标为 `ambiguous`，禁止强行盲猜角色）。
- [x] 修改 `match_template()` 与 `block_sizes()`：
  - 使用块局部坐标系（未旋转状态）长宽或旋转不变最小外接框（OBB）两轴尺寸记录模板特征；
  - 将严格相等 `==` 升级为带容差比对（如长宽相对误差 `<= 3%` 且绝对误差 `<= 30 mm`），并在匹配证据中记录偏差值。

#### Step A4 · 单位尺度合理性预检与显式覆盖通道
- [x] 在 `cad2sim/plugins/inputs/cad_dxf.py` 的 `compile_cad()` 增加尺度合理性预检：
  - 当图纸有效跨度换算后 `< 2 m` 或 `> 2,000 m` 时，发出明确 `unit_sanity_warning` 并提示可能的真实单位；
  - 允许 `design.json` 提供受控覆盖字段（例如 `unit_override_reason`），在用户或 Agent 显式说明原因后允许覆盖原图错误声明的 `INSUNITS`，同时将覆盖记录写入证据与审计台账，避免静默篡改。

#### Step A5 · 专项 A 验收与退出条件
- [x] `tests/test_cad_robustness.py` 全部通过，且既有全部测试、几何核验与合同检查零回归。
- [ ] 任选一份真实工程 DWG（在隔离副本中验证，不入库）核对：弯道轨迹贴合原图线稿、无微缝断路、旋转块模板命中率提升。（留待外部私有项目工作区按需人工抽验）

---

## 4. 专项 B · 超大单文件拆解（Step 0 → 1 → 2 → 3 → 4）

### 4.1 现状问题与拆解目标

- **`cad2sim/kernel/dual_line.py`**（约 2,982 行）：包含路径几何、数据原语、离散时钟、车队调度、以及约 2,400 行的 `LineSimulation` 上帝类（70+ 方法混杂接单评分、拆垛供料、输送合流、WIP 寄存召回、成品交接与逐车装车）。
- **`cad2sim/runtime/tools.py`**（2,412 行）：将 64+ 工具的参数 Schema、中文描述与执行分发全部堆在单文件内，维护成本高。

**核心约束（不可突破）**：
1. **对外导入路径 100% 向后兼容**：保留 `from cad2sim.kernel.dual_line import ...` 与 `from cad2sim.runtime.tools import ...` 原有所有公开符号，外部调用方零破坏。
2. **数值与事件序列零漂移**：本次拆解是**纯结构重构**，禁止夹带算法逻辑改动或“顺手优化口径”。拆解前后所有 52 项指标、逐车装车记录及关键事件时间轴必须 100% 一致。

### 4.2 目标包结构蓝图

```text
cad2sim/kernel/dual_line/
├── __init__.py          # 统一重导出原有全部公开符号，保证 100% 向后兼容
├── topology.py          # 路径几何、分支长度、输送段容量等纯无状态函数
├── models.py            # Clock、Order、Conveyor、Pallet、Carton、Station、Lane、CartonBuffer、Robot 等数据原语
├── fleet.py             # AGVUnit、AGVFleet 车队调度、行程计时与统计
├── admission.py         # 接单准入、SKU 评分、配单与连续/码垛入场策略（纯决策层）
├── supply_feed.py       # 供料缓冲、拆垛放箱、空托回收与余料回库（上游物理流）
├── transport.py         # 输送合流、接收节拍预测与输送段派发（中游物理流）
├── wip_handover.py      # 码垛、WIP 半托寄存召回、成品交接与逐车装车（下游物理流）
└── simulation.py        # SimContext 共享状态容器 + LineSimulation 组装编排外壳
```

```text
cad2sim/runtime/
├── tools.py             # 保留 ToolCatalog、TOOL_CATEGORIES 与聚合入口（瘦身为 ~300 行）
└── tool_defs/           # 按现有 10 大功能域拆分的工具定义与路由注册模块
    ├── __init__.py
    ├── project.py
    ├── cad.py
    ├── modeling.py
    ├── simulation.py
    ├── optimization.py  # 兼容 PLAN-5 新增寻优工具
    ├── quality.py
    ├── delivery.py
    ├── recipes.py
    ├── exchange.py
    └── git_ops.py
```

### 4.3 五步零风险施工清单（Step 0 → 1 → 2 → 3 → 4）

#### Step 0 · 冻结确定性回归基线快照（动代码前必做）
- [x] 确认 `PLAN-5` 在途改动已稳定并提交，记录干净的起始 commit hash（`a4ed6b7`）。
- [x] 编写临时或固化测试 `tests/test_dual_line_refactor_parity.py`：
  - 对脱敏双线夹具（覆盖单线、双线配零、三组专职 AGV、逐车装车、半托 WIP 寄存召回、固定随机种子）运行仿真；
  - 冻结并校验：全部汇总指标、订单完工时间、逐车装车明细、AGV 行程列表、以及事件流哈希；
  - 验证该测试在未改代码前 100% 通过且多次运行结果完全一致。

#### Step 1 · 建包并抽离零耦合外围模块（`topology.py`、`models.py`、`fleet.py`）
- [x] 创建 `cad2sim/kernel/dual_line/` 目录，将原 `dual_line.py` 移为 `simulation.py`，在 `__init__.py` 完整重导出原模块全部公开类与函数（先验证全量测试绿灯）。
- [x] 依次抽离三个彼此独立、几乎不回指 `LineSimulation` 的外围模块：
  1. `topology.py`：`staging_path`、`main_path`、`branch_length_m`、`conveyor_capacities`、`path_length`；
  2. `models.py`：`Order`、`Clock`、`DispatchEntry`、`WipEntry`、`Conveyor`、`BeltLeg`、`Assignment`、`Pallet`、`Carton`、`Station`、`Lane`、`BufferedCarton`、`CartonBuffer`、`Robot`（顺手补齐缺失的类型注解，不改字段行为）；
  3. `fleet.py`：`AGVUnit`、`AGVFleet`。
- [x] 每抽离一个文件即运行 `tests/test_dual_line_refactor_parity.py` 与全量单元测试，确保零偏差后提交独立 commit。

#### Step 2 · 抽取纯决策层 `admission.py` 并补齐独立单元测试
- [x] 从 `LineSimulation` 中抽离只读状态、返回调度决策的评分与准入逻辑至 `admission.py`：
  - 包括 `choose_admission`、`choose_continuous_admission`、`initial_continuous_plan`、`spread_initial_assignments`、`sku_sharing`、`palletizing_order_score`、`choose_palletizing_admission`、`initial_palletizing_plan`、`forecast_after_reserved`、`prefetch_continuous`、`sku_pair_score`、`sku_sets_score`、`choose_sku` 等方法；
  - 通过清晰的输入参数对象（而非隐式读写 `self` 上几十个私有字段）表达决策输入与输出，使决策逻辑天然对接 `PLAN-5` 的策略扩展口。
- [x] 新增 `tests/test_dual_line_admission_unit.py`，对核心评分、入场决策与 SKU 组合选择补齐毫秒级独立单元测试（正例 + 边界反例）。
- [x] 运行确定性快照测试与全量测试，确认指标与事件流 100% 一致后提交独立 commit。

#### Step 3 · 引入显式 `SimContext` 并按上下游物理流拆出 3 个协作模块
- [x] 在 `simulation.py` 中整理 `LineSimulation` 内部隐式共享状态为显式的 `SimContext`（集中持有 `clock`、`fleet`、`lanes`、`robots`、`config`、`demand`、`metrics`、`event_log` 等），消除跨子域的隐蔽属性耦合。
- [x] 依次将剩余物理流方法拆入三个职责单一的协作器（原目标每个子文件 350~600 行，实际交接模块超过目标）：
  1. `transport.py`：输送路径选择、接收节拍预测（`project_robot_pickups`、`receiver_spacing_at`、`robot_delivery_at`、`delivery_choice`、`pump_transport` 等）；
  2. `supply_feed.py`：供料计划、供料缓冲、拆垛出箱、空托回收与余料返库（`plan_sku`、`fill_source_buffer`、`pump_lane`、`start_layer`、`emit_box`、`collect_empty`、`release_source` 等）；
  3. `wip_handover.py`：码垛执行、WIP 寄存卸载与召回、成品交接、空托补位与逐车装车（`try_prefetch_dispatch_buffer`、`check_wip_offload`、`try_recall_wip_order`、`pump_robot`、`handover_finished_pallet`、`_begin_empty_pallet_replenish` 等）。
- [x] `simulation.py` 仅保留 `LineSimulation` 组装、配置加载、启动入口（`start()` / `run()`）与结果打包，体量收敛至 400 行以内。
- [x] 运行快照比对与全量回归测试，确认 100% 等价后提交独立 commit。

#### Step 4 · 同类治理拆解 `cad2sim/runtime/tools.py`
- [x] 核对 `cad2sim/runtime/tools.py` 当前的全部工具注册清单与 `TOOL_CATEGORIES` 分域结构。
- [x] 按功能域建立 `cad2sim/runtime/tool_defs/<domain>.py`，每个子文件只负责该域的工具定义与 handler 注册函数 `register(catalog)`。
- [x] `cad2sim/runtime/tools.py` 保留 `ToolCatalog` 核心引擎与汇总调用，确保：
  - 工具总数、名称、参数 Schema、分类索引、排序与 CLI/MCP 行为完全一致；
  - 运行 `scripts/gen_tools_doc.py` 生成的 `docs/TOOLS.md` 与拆解前 `git diff` 为空（零内容变化）；
  - 运行 `scripts/check_contracts.py` 与 `unittest` 全部通过后提交独立 commit。

---

## 5. 专项 C · 工艺规则模板沉淀与编译器演进

### 5.1 现状断层与设计原则

- **现状断层**：`cad2sim/recipes/` 只覆盖工具执行编排，缺少“工艺场景模板库”；`cad2sim/core/process_compiler.py` 仅支持 `conveyor` 模式且硬编码 11 条中文正则，无法覆盖拆码垛、双线配零、单车换盘、充电续航等高频项目模式。
- **核心设计原则**：
  - **模板管口径，Agent 管理解，代码管确定性校验**：不再往 `parse_clause()` 里堆砌无止境的中文正则；让外部 AI Agent 把非结构化文档解析为带原文引用的结构化 Patch，由编译器做确定性合并、冲突拦截、单位换算与必问清单生成。
  - **组合优于巨型模板**：采用“1 个基础场景模板 + N 个横切策略积木”的组合模式，避免为每个客户定制复制出一堆难以维护的巨型模板。

### 5.2 分步实施计划（Step C0 → C4）

#### Step C0 · 定义工艺模板 Schema 与目录边界
- [x] 新增契约 `cad2sim/spec/process_template.schema.json`，并纳入 `scripts/check_contracts.py` 自动校验。
- [x] 每个模板文件强制包含“四件套”：
  1. `defaults`：行业参考基准值（显式标注来源为 `template_default`，优先级低于确认设计）；
  2. `required_questions`：该工艺必须向甲方确认的核心业务口径问题列表（带问题 ID、影响参数路径、默认兜底与阻断级别）；
  3. `layout_requirements`：必备 CAD 角色清单与拓扑连通要求（挂模板即自动预检图纸缺项）；
  4. `audit_bindings`：默认绑定的独立审查项（Q01~Q09 及扩展审计器）。
- [x] 创建模板目录 `cad2sim/templates/process/`（与偏流程编排的 `cad2sim/recipes/` 职责清晰分离）。

#### Step C1 · 沉淀首批“基础场景模板 + 横切规则积木”
- [x] 沉淀 4 个基础场景模板（脱敏通用，不含任何客户信息）：
  1. `continuous_conveyor.json`（连续输送 + 按 SKU 分流 + 串联工序/停机）；
  2. `palletizing_agv.json`（常规拆/码垛 + AGV 供料/空托/成品搬运）；
  3. `dual_line_zero_pick.json`（双线配零 + 逐车装车 + 半托 WIP 寄存召回）；
  4. `multi_line_exchange.json`（单车/多车多线换盘 + 双工位互锁）。
- [x] 沉淀 4 个可叠加横切积木：
  1. `amr_charging.json`（电量阈值、低电召回与机会充电口径）；
  2. `tail_pallet_policy.json`（不足整板尾托是否封托交接或滞留）；
  3. `shift_cutoff.json`（按班次截断统计 vs 全量订单清尾统计口径）；
  4. `rework_loop.json`（异常件视觉复核、剔除出口与返修回流闭环）。

#### Step C2 · 升级 `cad2sim/core/process_compiler.py`
- [x] 解除 `if design["mode"] not in ("", "conveyor")` 单模式限制，支持按选定的基础模板 + 积木列表编译工艺草案。
- [x] 保留既有 `parse_clause()` 中文短句解析作为向后兼容入口，同时新增主通道：接收结构化 `clauses_patch`（每条含 `target_path`、`value`、`unit`、`source_quote`、`confidence`）。
- [x] 编译器执行确定性闭环：
  - 加载模板 `defaults` 与 `required_questions`；
  - 将 `clauses_patch` 覆盖/消解对应问题项并校验冲突（同参数矛盾立即拦截）；
  - 未被回答的 `required_questions` 自动写入项目需求台账（`.cad2sim/history/requirements.json`），明确标出哪些是“阻断确认项”、哪些可用行业默认值试算；
  - 对照 `layout_requirements` 输出图纸角色缺失诊断。

#### Step C3 · 接入统一工具目录与文档同步
- [x] 在 `cad2sim/runtime/` 中提供只读模板查询与项目挂载接口（`list_process_templates` / `describe_process_template` / `apply_process_template`，归入 `process_and_design` 建模工具组）。
- [x] 同步更新 `scripts/gen_tools_doc.py` 生成的 `docs/TOOLS.md` 与 `docs/AI.md`，说明新项目冷启动时“先挂模板 → 生成必问清单 → 收集证据消解问题 → 确认建模”的标准工作流。

#### Step C4 · 建立“结项反哺模板”的固化机制
- [x] 在 `docs/standards/reuse.md` 补充项目结项反哺检查表：每完成一个真实项目交付，检查该项目新增的通用口径问题与边界约束，脱敏沉淀回 `cad2sim/templates/process/` 并追加 1 条脱敏单元测试。
- [x] 编写正反例测试 `tests/test_process_templates.py`：验证模板 Schema 校验、多积木叠加冲突拦截、缺项自动生成台账、旧中文短句向后兼容以及严禁包含敏感词/客户硬编码的门禁测试。

---

## 6. 全量验证命令与提交纪律

每个独立步骤（如 A1~A5、Step 0~4、C0~C4）完成后，均需在仓库根目录执行以下全量校验（Windows PowerShell）：

```powershell
# 1. 合同与 JSON Schema 一致性检查
.\.venv\Scripts\python.exe -B -X utf8 scripts/check_contracts.py

# 2. 重新生成工具文档并核对工具列表
.\.venv\Scripts\python.exe -B -X utf8 scripts/gen_tools_doc.py
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool list

# 3. 运行全量脱敏单元测试（含新增鲁棒性、等价快照与模板测试）
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v

# 4. 核对工作树，确保仅暂存本次相关文件，严禁混入 workspaces/ 客户资料
git status -s
```

### 风险控制与回滚规则
- **小步提交**：严禁把专项 A/B/C 混在一个大 commit 中；尤其专项 B 的 Step 0、1、2、3、4 必须拆成独立可回滚的本地提交。
- **隔离运行**：所有测试涉及工程写入时一律使用 `tempfile.TemporaryDirectory` 或设置 `CAD2SIM_WORKSPACE_DIR`，禁止污染 `workspaces/` 或改写 `tests/fixtures/` 既有公共夹具。
- **冲突处理**：若实施过程中 `PLAN-5` 再次改动 `dual_line.py` 或 `tools.py`，优先同步最新基线、重跑 Step 0 基线快照，再继续后续拆解步骤。
