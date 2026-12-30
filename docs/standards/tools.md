# SimBeaver 工具规范（Tool Standard）

权威 Schema：`cad2sim/spec/tool.schema.json`、`cad2sim/spec/change.schema.json`、`cad2sim/spec/recipe.schema.json`。

## 1. 工具分类

| 类型 (`kind`) | 职责 | 维护位置 |
|---|---|---|
| `standard` | 通用查询、工程管理、对象变更、确认撤回、事件追踪 | `cad2sim/runtime/` 与 `cad2sim/core/` |
| `plugin` | 格式解码、设备识别、调度策略、外部引擎适配、导出器 | `cad2sim/plugins/` 或显式安装的外部插件 |
| `composite` | 基于已注册工具的声明式有界组合流程（`recipe`） | `cad2sim/recipes/` |
| `check` | 独立质量审查规则，只读判别，绝不暗改模型 | `cad2sim/quality/` |

## 2. 命名、作用域与副作用

- `tool_id` 使用小写 `snake_case`（如 `find_tools`、`change_propose`、`run_checks`）。
- `scope` 必须声明为 `workspace`、`project`、`revision` 或 `run`。
- `side_effect` 必须明确标记为 `read_only`、`write_draft`、`confirm_revision`、`simulate`、`export` 或 `cleanup`。

## 3. 统一响应信封与状态码

所有工具返回均遵循 `tool.schema.json#/$defs/ToolResponse`：
- `status`：`ok` | `needs_input` | `unsupported` | `conflict` | `failed`。
- 业务审查发现违规时，工具调用本身 `status` 为 `ok`，在 `data.checks` 中报告 `status: "fail"`，不得混记为运行异常。
- 大图、轨迹和订单必须分页或返回引用摘要，禁止一次性向 Agent 倾倒数千图元或数万条轨迹。

## 4. 受约束写操作规则

- 变更提案依照 change.schema.json 验证。操作按对象实现，当前工序可增删改，映射可设置或删除。契约预留的 connect 和 disconnect 尚未开放通用执行。
- 所有物理数值必须显式携带 `unit`（如 `s`、`m`、`mm`、`m/s`、`bpm`、`boxes`）；缺单位直接拒绝。
- 局部变更要求工程、确认版本和请求号。Agent 提交时应附旧值和变更白名单，工具对已提供的限制进行校验。
  - 同一 `request_id` 携带相同内容：幂等返回，不产生二次修改。
  - 同一 `request_id` 携带不同内容：返回 `conflict`。
  - 变更字段超出 `allowed_changes`：返回 `conflict` 并列出越界字段。
  - 过期 `base_revision`：返回 `conflict`，禁止静默覆盖。

## 续改与编译

`parent_draft_id` 必须属于同一工程、确认版本、资料与工况。指定父稿时逐项对照父稿旧值，累计差异包含全部被继承的操作。确认后其余分支失效。`compile_process` 仅写设计草稿，逐条保存业务原文和转换依据。修改已解析的草稿时传入其 `base_revision`。`ready` 为假时须先澄清。`plan_routes` 仅生成候选与绑定建议，不自动确认。
