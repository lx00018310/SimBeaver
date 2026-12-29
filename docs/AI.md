# 使用 AI 构建与审查仿真

## 本地工程版本

需要 Git 与 Git LFS。工具仓忽略 `workspaces/*` 中的业务目录。每个启用版本管理的工程拥有独立 `.git`，不写入主仓库的子模块清单。默认没有远端，删除整个工程目录也会失去本地历史。异机备份时须包含隐藏的 `.git` 和 LFS 对象，或使用有访问控制且支持 LFS 的私有远端。

1. 新建并启用版本管理时，在工作区调用 `project_init`，传 `name` 和可选 `project_id`。已有工程只传 `project_id`。`create_project` 保留原有无 Git 用法。
2. 先调 `project_status`，核对改动和敏感资料。`project_commit` 提交全部非忽略变更，使用刚读到的 `head` 作为 `base_head`，首次传空字符串。已有暂存内容或提交号过期时先处理冲突。不要把明文凭据写入配置。
3. 提交后可用 `project_tag` 标记基线。`project_history` 显示最近 50 次提交。`project_diff` 比较两个提交或标签，返回变更文件清单及设计、工程清单、工况和版本锁差异，配置文本最多 32,000 字符。数值仿真结果需另行比较。
4. 工作区模式下用 `project_restore` 指定原工程、`ref` 和未使用的 `new_project_id`。从本地历史复制出独立工程，保留原工程与原有改动。单工程模式禁止跨目录恢复。恢复后重新解析并运行。

纳入原始资料、配置、脚本、确认历史、工程根目录唯一正式离线 HTML `cad2sim_offline.html` 与页面台账；兼容历史 `.cad2sim/out/*.html` 仅用于读取和显式迁移，跳过缓存、IR、临时运行目录、实验中间记录和常见密钥文件。关键运行证据需另存到工程的 `evidence/`。CAD、表格、PDF、HTML、PNG 和 ZIP 使用 Git LFS。可在生成的忽略规则末尾补充排除项。

每次通过工具提交时更新 `cad2sim.lock.json`，记录当时的工具版本、Git 提交号、源码摘要、工作树修改标志、Python 和主要依赖版本。`dirty=true` 时，仅凭提交号不能还原工具的未提交修改。锁文件不证明旧报告是由当前版本生成的。直接使用 Git 提交不会自动刷新该文件。

[参数与工具索引](TOOLS.md)

把本页、`skills/cad2sim/SKILL.md` 和工程目录交给能执行 CLI 或 MCP 的 AI。AI 通过统一工具目录（见自动生成的 `docs/TOOLS.md`）操作工程，无需改内核或直接编辑缓存。

**有 CAD 的仿真默认执行[原尺寸、原位置 2.5D 规范](standards/cad-25d.md)。** 先按原图毫米坐标还原设备、工位和车路，再叠加有依据的高度与动态回放。禁止手绘重排、等距代替真实间距或仅在核图页展示原图。缺少依据时标明待核，交付前核对俯视叠图与立体效果。

逐次查看 `geometry_check`，报告绑定数量、推算段和解码诊断。`model_only` 不得标为按图验收。旧运行缺少几何证据时重新解析并运行。按[离线核验命令](standards/cad-25d.md#离线核验命令)检查实际页面，第三方回放配原生叠图核对。

## 1. 对话与证据约定

- **先查资料与尺度**：通过 `check_environment`、`list_plugins`、`get_context`、`read_document` 核对当前工具能力、资料来源、单位、页码与待确认问题。
- **不以矩形猜设备**：通过 `measure_geometry`、`query_region` 获取几何与反证，不凭块数量或外观臆断设备角色。
- **局部变更必经审核**：修改模型参数必须走 `change_propose`（带 `base_revision`、`changes`、`allowed_changes`）→ 展示差异 → 用户确认后 `confirm_change`；撤回走 `restore_revision`。
- **独立质量审查**：仿真完成后必须调用 `run_checks`（Q01–Q09）；出现 `fail` 或 `unverified` 时列出缺证或反例，禁止宣布正式结论。
- **交付绑定 `run_id` 与根目录原子发布**：调用 `deliver_run` 指定已有 `run_id` 导出，正式 HTML 只发布到工程根目录 `cad2sim_offline.html`，按页面身份更新主仿真、KPI、3D、换盘、对比、候选、核验等内容，保留其他已登记页面；无有效轨迹时拒绝隐式重算。同名陌生文件或已手改文件返回 `conflict`。旧工程可通过 `migrate_deliverables(consolidate_root=true)` 核对已登记页面字节及摘要后合并；仅清除验证一致的旧交付，不处理未登记或历史证据。
- **冻结实验与分层寻优权限分离**：执行瓶颈诊断与多方案寻优时，严格按 `diagnose_run`（只读）→ `create_experiment`（冻结快照）→ `propose_candidates` / `optimize_experiment`（先 Layer A 固定资源策略，获准后再 Layer B 资源边界）→ `compare_experiment` → `deliver_experiment`（更新 `cad2sim_offline.html` 的方案对比页，保持主仿真页面内容不变）→ 人工决策后 `propose_adoption`（生成标准 `changes.py` 草稿，不改确认设计）→ `confirm_change` → `run_simulation` 正式复算 → `verify_adopted_run` 核对首工况首种子的指标 → `deliver_run` 推进；历史复核走 `reproduce_candidate`，撤回走 `restore_revision`。缺失成本/能耗数据时一律标为未知，严禁填零或虚构达标。

## 2. 五类标准任务范例

### 任务五：冻结诊断、多方案自动寻优与受控采纳
1. `diagnose_run` 只读重算现有 `run_id` 的装车线占线与实际作业、并行等待并集、产能下限与可证伪发现。
2. `list_strategies` / `validate_strategy` 核对当前拓扑支持的决策钩子，调用 `create_experiment` 冻结当前确认版本与工况（`allowed_changes.layer_b_resources` 默认关闭）。
3. `optimize_experiment` 先在 Layer A 固定资源对比单因素与组合策略；确需探索获准资源范围时，再在 Layer B 执行整数步长探测与临界边界回测；调用 `compare_experiment` 获取 A/B 分层报告、Pareto 集与显式权衡依据。 `compare_experiment` 默认只返回结果，显式指定 `persist=true` 才写入报告。策略扩展仅接受声明式规则。旧实验若缺少完整输入或证据摘要，请保留旧页面，按原设计重新冻结实验并复算后再采纳或交付。
4. `deliver_experiment` 更新唯一 HTML 的方案对比页（必要时调用 `deliver_candidate` 增加候选回放页，不另建文件）；用户选定方案后，调用 `propose_adoption` → `confirm_change` → 正式 `run_simulation` + `audit_run` 核对一致后再 `deliver_run`；如需复核或归档调用 `reproduce_candidate` / `archive_experiment`。

### 任务一：从零新建工程（模板冷启动标准流）
1. `create_project` 创建空白工程（零预置业务）。
2. `list_process_templates` / `describe_process_template` 选定 1 个基础场景模板（如 `continuous_conveyor`、`palletizing_agv`、`dual_line_zero_pick`、`multi_line_exchange`）并按需叠加横切规则积木（如 `amr_charging`、`tail_pallet_policy`、`shift_cutoff`、`rework_loop`）。
3. `read_document` 提取 PPTX/XLSX/MD/TXT 业务参数，将原文参数整理为带 `source_quote` 的结构化 `clauses_patch`，调用 `apply_process_template` 生成草案：未答必问自动写入需求台账（`.cad2sim/history/requirements.json`，区分阻断项与行业默认试算项），并输出 `layout_diagnostics` 缺失角色诊断。
4. `query_region` / `measure_geometry` 核对设备候选、尺寸与连通性，收集甲方确认答复消解全部阻断项后，执行 `confirm_design`、`run_simulation` 与 `run_checks`。

### 任务二：局部改参数并撤回
1. `get_context` 读取当前 `confirmed_revision`。
2. `change_propose` 仅修改目标字段并声明 `allowed_changes`（例如只改 `operation:扫码.seconds` 从 `2s` 到 `4s`）。
3. `confirm_change` 落盘新版本，执行 `run_simulation` 与 `run_checks`；如需回退原版，调用 `restore_revision` 生成可追溯新版本。

### 任务三：调查既有运行的异常
1. `list_runs` 选择目标 `run_id`（无需重跑）。
2. `run_checks` 定位违规规则与首个异常对象。
3. `trace_load`、`explain_wait`、`inspect_issue` 给出带时间戳的事件实证，严格区分事件原因与推测线索。

### 任务四：换图比对与绑定复核
1. 调用 `diff_layouts` 对比旧图与新图布局。
2. 重点核查 `conveyors_reversed`（等长反向）、端点偏移、端口变更与 `invalidated_bindings`。
3. 对失效绑定发起确认，确认后再重新编译与运行。

## 3. CLI 与 stdio MCP 接续

CLI 与 stdio MCP 共用同一 `ToolCatalog` 与持久化工程状态（默认工作区为仓内 `workspaces/`，包含 `.cad2sim/history/revisions/`、`.cad2sim/runs/`、`.cad2sim/history/requirements.json`、`.cad2sim/history/questions.json`）：

```powershell
# CLI 方式（默认指向仓内 workspaces/）
python -m cad2sim.cli tool list
python -m cad2sim.cli tool call check_environment --args '{}'
python -m cad2sim.cli mcp
```

```json
{
  "mcpServers": {
    "cad2sim": {
      "command": "python",
      "args": ["-m", "cad2sim.cli", "mcp"]
    }
  }
}
```

任何在客户端 A（如 CLI）确认的版本、答复的问题或保存的 `run_id`，均可在客户端 B（如独立 stdio MCP 子进程）直接通过 `get_context`、`list_runs`、`run_checks` 无缝接续，不丢失历史也不重跑无关步骤。

## 从图纸与中文说明建立输送仿真

在工作区模式给每次调用带上 `project_id`。可以直接把下面这段话交给能执行工具的 Agent。

> 新建一个工程，导入我指定的输送布局 DXF，先标明中心线和方向。连续输送10箱，运行60分钟，线速60米/分钟，箱距500毫米，第1段后扫码2秒，2个工位并行，扫码在第5秒到第9秒停机，第2段后称重3000毫秒。把不确定的连接、分流和工序单独列出来，等我确认后运行。逐箱检查交接和停机，导出能离线查看的仿真。

1. `create_project`、`import_source`、`parse_sources` 取得初稿。图层不清时用 `inspect_drawing` 和 `propose_design` 核实单位、映射与方向。图纸必须提供可用的输送中心线。
2. `plan_routes` 只读返回交点、原始段、切分段和候选路径。T 形或交叉需逐项给出 `decisions`，相接用 `join`，立交用 `separate`。断开的线只有确认独立时才设 `independent_lines=true`。环路、重叠和超过 256 条路径的图需先整理。它不会自动补线或猜测走向。
3. `compile_process` 接收业务条款。单路径可用示例中的第几段，多路径用段 ID。分流示例为「按SKU分流，运行3600秒，订单O1 SKU A 6箱，订单O2 SKU B 4箱，输送速度1米/秒，箱距50厘米」。用上一步的路径 ID 提交 `bindings`，每项包含 `route_id` 和 `skus`。也可用 `via` 数组替代路径 ID 指定经过段。空 `skus` 代表一条默认路径。工序按实际到达段执行，每箱都会加工。
4. 阅读 `intent` 各项及 `questions`。复杂描述由 Agent 分解并核对等价性。原文「出口人工复核」可在用户确认每箱用时和位置后补充 `resolutions={"出口人工复核":{"operation":{"name":"人工复核","after":2,"seconds":1}}}`。有冲突时给出 `equivalent` 等价条款。仅在用户明确排除该条件后记录 `exclude_reason`。随机抽检、闭环返工、动态改道无法直接用普通工位表示。
5. `ready=true` 仅代表可以审阅。先回显排除项、班次、路径、节拍和订单，获得确认后用 `confirm_design(revision=...)`。再 `run_simulation`，用 `audit_run` 审查该 `run_id`，单独用 `run_checks` 核对需求断言。无阻断时 `deliver_run(output_format="html-bundle",run_id=...)`。换图后重新核对连接和路径。

## 多线共用一台车的换盘研究

- 用 `import_source` 登记图纸。参考工时表需显式使用 `role="reference"`，再以 `read_document` 读取工作表缓存值。最多读取前 10 个工作表，每表前 200 行、40 列。检查截断提示和缓存值，核算公式后再录入。默认订单表仍按原规则校验。
- `parse_sources` 后用 `locate_labels(terms=["取空","放满"])` 查询文字锚点。核对工位归属、路段距离和取放时间。文字位置不等于车辆停靠位置。
- 将核对后的场景交给 `simulate_exchange`。参数见 `cad2sim/spec/exchange.schema.json`。每条生产线两个交替工位，首托时刻为相位延迟加生产周期。每线五段从等待点出发，依次取满、放满、取空、补空、回等待点。前四段各计一次移载。行驶、转弯和移载乘以 `1+margin`。桩切换按单程时间计算，来单可中断充电，进桩中来单需先完成对接。生产线同时满盘按线名排序。未建模提前叫车或多车路权。
- 每分钟充放电按电量百分点填写。充电切换点以上使用尾段速率。进出桩按作业耗电，在桩充满后不再充放电。0% 截止只用于测算。电量平衡按电池侧核对，独立报告生产、送达、补空、完成及停线时间。
- 工程的 `get_context.exchange_runs` 列出托级记录。`audit_exchange(run_id=...,details=true)` 复查并返回参数、任务、能耗、事件与停线区间。此工具按显式场景做离线测算，不修改已确认设计。与箱级回放隔离，不能用旧的 `deliver_run` 直接导出此类运行。

### 将换盘运行叠加到 CAD

1. 用当前工程的 `locate_labels` 返回值 `drawing` 绑定原图指纹。结合设备轮廓、引线、尺寸与通道核对坐标。路网按 CAD 模型空间的毫米坐标录入，Y 轴向上。样式、填充和尺寸文字不作为导航数据。
2. 按 [路网契约](../cad2sim/spec/exchange_map.schema.json) 组装 `layout`。把四个功能点和工位、路口都写入 `nodes_mm`。`slots` 的键为产线名，每个值依次给出一、二号工位节点名。用 `links` 声明双向可走段，推算段标为 `estimated=true`。交叉口需显式共用节点。不支持单行约束、车辆碰撞或自动避障。仅沿提供的边按长度取最短路线，不可通行的边不要加入。
3. 给 `export_exchange` 传入已审查且资料仍有效的 `run_id` 和 `layout`。未确认单位、资料过期、指纹不符、路线断开或裁剪范围漏掉节点时先修正。工具更新工程根目录 `cad2sim_offline.html` 的换盘页。检查返回的图纸解析诊断 `diagnostic` 和 DWG 展开时略过的图元统计 `skipped`，在交付时注明影响。底图按平面线稿绘制，复杂三维投影、文字、标注、填充与实体样式需对原图复核。
4. 回放默认沿图上路线移动，计时按工况输入。选“按图量距填入”再“重新仿真”才按各工位绘制里程计时，桩切换仍按单程秒数。五段中每段的 `distance_m` 为共用里程，可用 `distance_2_m` 单独指定第二工位。分线 `cycle_s` 是交替两趟理论时长的算术平均值。转弯时间并入移动段，移载在终点停留。
5. 网页仅保留本次试算，下载已算参数后可交给 `simulate_exchange` 和 `audit_exchange` 建立可追溯的工程记录。切换预设会丢弃未计算的输入，刷新会清除本地试算。

## 双线调度与逐车装车

1. 导入带整板、零头与车次的排车明细，复核纳入的整车总量与排除量。标记为栈板车的行整行排除。同一车号分次发运按独立车次处理。只有配零汇总时不能推算每辆车的整板清单。
2. 在精细标注中核对装车区、装车线与路网节点 `loading:0` 起的逐线坐标。原图外的装车设施和补充路段标为推算。校准设备时可单独提交 `patch.layout.station_bindings`，按设备 ID 指定原图 INSERT 图元 ID 数组，首项为设备，其余按托位顺序填写。设备中心取图块包围盒中心，作业点独立保留。先核对图块与实际物理含义。
3. 用 `propose_design` 设置 `patch.params.agv.count` 为总车数，启用 `enable_finished_pickup`。在 `patch.rules` 中设置 `agv_mode=layout` 和 `finished_to_wip_then_loading=true`，同时指定 `loading_fleet`（成品中转至装车）与 `direct_fleet`（立库整板直发）。剩余车专供配零区，三组互不借车。起点不足时在 `extra_starts` 中指定不重复的已有路网节点。两组数量均省略时不会启用整车锁线。
4. `return_to_dispatch_if_needed=true` 按所选批次内全部后续未覆盖需求保留余料。无空位时回库，查看 `dispatch_overflow`。仅运行单批无法验证跨批复用。
5. 确认变更后执行 `verify_project`、`run_simulation`、`audit_run` 再导出。逐车核对入线至最后一托交接的占线时间。交接箱数含尚未装齐的车辆，整车完成数只计两类货物全部交接的车次。测算未另加换车、车内装载时间。按目标时窗计算的托/小时是必要平均能力，不能据此断言满足交期或道路无冲突。
