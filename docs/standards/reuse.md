# SimBeaver 能力沉淀与复用规范（Reuse Standard）

权威 Schema：`cad2sim/spec/recipe.schema.json`、`cad2sim/spec/tool.schema.json`、`cad2sim/spec/check.schema.json`。

## 1. 存放边界与脱敏原则

1. **项目私有区**：存放客户原图、订单、具体块名、绝对坐标、项目决策与私有映射。
2. **团队候选区**：仅存放去标识后的能力卡、声明式组合草案与复验记录。
3. **随工具分发区**（`cad2sim/recipes/`、`skills/cad2sim/`、`tests/fixtures/`）：仅收录经审查、脱敏、跨样本复测通过的通用能力。
4. 用户在某工程中的临时操作不得自动写入全局默认配置。

## 2. 能力卡必填字段

每项共享能力必须具备结构化能力卡，包含：
- `id`、`version`、`name`、`kind`（`standard` / `plugin` / `composite` / `check` / `skill`）、`state`、`owner`、`requires`
- `origin`（触发问题、替代的人工步骤、脱敏回归编号）
- `scope`（前置条件、适用与不适用范围、最低证据要求、需人工确认的边界）
- `parameters`（输入输出 Schema 引用、单位、必须按当前图纸重新绑定的对象）
- `behavior`（注册入口、副作用、失败与恢复方式）
- `verification`（最小正例、反例、跨布局复测记录）
- `distribution`（`project_local` / `shared`、脱敏检查结果、替换旧版说明）

## 3. 生命周期与晋级条件

| 状态 | 准入条件 | 退出/回退条件 |
|---|---|---|
| `project_local` | 在原项目有效且来源明确 | 无法去工厂化则永久保留私有，不推广 |
| `candidate` | 去除工厂坐标与客户数据后可独立定义输入与断言 | 正例/反例/缺证/恢复未通过则退回 |
| `verified` | 改变对象命名、位置、比例或拓扑后独立复测通过，错误应用可被拒绝 | 发现误用或泄漏即退回 |
| `published` | 通过兼容与脱敏检查，随发行包注册可搜可用 | 发现严重缺陷立即标 `deprecated` 并保留上一版恢复路径 |
| `deprecated` | 旧工程仍可查询历史依赖与结果，新工程禁止选用 | 修复并全量回归后方以新版本号重新发布 |

## 工程私有配方

`extract_recipe` 从调用记录提取只读步骤与参数类型，移除实参。`save_recipe` 的版本不可覆盖，`catalog_revision` 用于并发控制。试用时绑定本工程的真实参数。`review_recipe` 通过后可附评审记录显式启用，评审仅保存试用参数的摘要。重新验证旧版本可回退。停用后不能通过指定版本绕开停用。步骤只允许白名单工具、前序数据引用和失败即停，最多 30 步。私有配方保存在工程历史中，禁止自动导入共享库。

## 4. 项目结项反哺工艺模板检查表

每完成一个真实项目正式交付，须按以下检查表将可复用口径脱敏沉淀回 `cad2sim/templates/process/`（严格遵循 `cad2sim/spec/process_template.schema.json`）：

1. **新增口径复盘**：梳理该项目在建模或验收阶段暴露的新业务口径（如特殊尾托规则、充电窗口、班次截断或返工上限），确认属于跨项目通用规律而非单厂特例。
2. **组合优先**：优先以“横切规则积木（`kind="mixin"`）”形式沉淀，避免复制整份基础场景模板导致维护膨胀。
3. **四件套完备**：确保模板包含 `defaults`（标注 `source="template_default"`）、`required_questions`（标明 `blocking` 与影响路径）、`layout_requirements`（必备角色与拓扑检查）与 `audit_bindings`。
4. **严格脱敏门禁**：剔除客户名称、具体厂区/产线编号、真实坐标与私有订单数据；运行 `scripts/check_contracts.py` 确认零敏感词且通过 Schema 校验。
5. **回归用例补齐**：在 `tests/test_process_templates.py` 追加至少 1 条脱敏正反例单元测试（覆盖积木叠加、冲突拦截或台账生成）后再合并至主干。
