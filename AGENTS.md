# AGENTS.md — SimBeaver（`cad2sim`）仓库开发约定与完成标准

**有 CAD 的仿真默认执行[原尺寸、原位置 2.5D 规范](docs/standards/cad-25d.md)。** 先按原图毫米坐标还原设备、工位和车路，再叠加有依据的高度与动态回放。禁止手绘重排、等距代替真实间距或仅在核图页展示原图。缺少依据时标明待核，交付前核对俯视叠图与立体效果。

## 1. 目标与边界

- **产品定位**：面向 AI Agent 的本地物流仿真工具包（CLI / stdio MCP），所有仿真工程统一置于仓内 `workspaces/<project_id>/`（Git 忽略），最终交付为工程根目录唯一的自包含全结果离线文件 `cad2sim_offline.html`（无常驻 Web 后台）。主仿真、KPI、方案对比、候选回放、布局核验及后续图形化分析作为同一文件内的页面/模块，不能另建正式 HTML。新增交付更新对应页面，其他已验证页面须保留；旧文件经逐页摘要核对后显式合并，用户手工文件和历史证据不自动清理。
- **受保护边界**：
  - 通用工具层（`cad2sim/runtime/`、`cad2sim/core/`、`cad2sim/quality/`）不得硬编码具体工厂名、客户坐标、订单或特定产线调用顺序。
  - 所有持久化状态修改必须经由工程服务统一入口（`core/workspace.py`、`core/project_manager.py`、`core/changes.py`、`pipeline.py`），CLI、MCP、插件不得绕过版本校验直接改写。
  - 原始资料只读导入；确认历史、运行记录与可重建缓存分离；清缓存不得删除确认历史。
  - 实际业务工程（存放于 `workspaces/<project_id>/`）受 `.gitignore` 严格隔离，严禁混入公共测试夹具、通用源码或 Git 提交。

## 2. 权威定义与目录约定

- 交换与接口契约统一定义于 `cad2sim/spec/*.schema.json`：
  - IR 契约：`layout`、`process`、`params`、`trace`、`plugin`
  - 工具与运行契约：`tool`、`change`、`check`、`run`、`recipe`、`exchange`、`exchange_map`
- 架构与规范文档：`docs/ARCHITECTURE.md`、`docs/PROGRESS.md`、`docs/standards/{cad-25d,ui-readability,tools,plugins,quality,reuse}.md`、`docs/AI.md`。
- 离线 HTML 视觉呈现受程序化工具 `compose_report_html` / `check_html_ui` 与 `cad2sim/gui/light_ui.py` 强约束（锁死黑字浅底、仅绿/红双强调色、全页滚动、圆角矩形板块框与标题语义层级；业务内容完全开放；CAD 图纸与建模图形 `<svg>`/`<canvas>`/`.cad-figure`/`data-cad-visual="true"` 自动豁免配色限制，以图纸最佳清晰度为准）。
- 工具目录文档 `docs/TOOLS.md` 由 `cad2sim/runtime/tools.py` 与 `scripts/gen_tools_doc.py` 自动生成，禁止手抄第二套参数定义。
- 脱敏测试夹具放于 `tests/fixtures/`；实际业务工程统一放于仓内 `workspaces/`（不入库）。

## 3. 构建与测试命令（Windows）

```powershell
# 运行合同与规范一致性检查
.\.venv\Scripts\python.exe -B -X utf8 scripts/check_contracts.py

# 重新生成 docs/TOOLS.md 并核对全部统一工具索引
.\.venv\Scripts\python.exe -B -X utf8 scripts/gen_tools_doc.py
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli tool list

# 运行全部脱敏自动化测试
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v

# CLI 与 stdio MCP 主入口
.\.venv\Scripts\python.exe -B -X utf8 -m cad2sim.cli --help
```

## 4. 变更完成条件

每个变更完成后必须依次完成：
1. 最小完整实现 + 配套正例与反例测试（先复制到临时目录或设置 `CAD2SIM_WORKSPACE_DIR`，禁止污染 `workspaces/` 或改写公共夹具）。
2. 自查兼容边界、越界修改、数据隔离、失败恢复与规范一致性。
3. 运行全量自动化测试、合同检查与 `scripts/gen_tools_doc.py` 同步校验。
4. 核对 `git status` 与 `git diff`，仅暂存本次相关文件并做本地提交（严禁混入 `workspaces/` 客户资料或临时产物）。
