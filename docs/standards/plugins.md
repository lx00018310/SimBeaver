# SimBeaver 插件规范（Plugin Standard）

权威 Schema：`cad2sim/spec/plugin.schema.json`。

## 1. 清单字段与兼容要求

每个插件必须在 `PluginManifest` 中声明：
- 基础身份：`id`（全局唯一）、`name`、`kind`（`input` / `middleware` / `strategy` / `output` / `engine` / `check` / `composite`）、`version`（SemVer）、`entrypoint`（`module:Class`）。
- 扩展声明：`api_range`（如 `>=0.1.0,<2.0.0`）、`provides`（提供的能力标签）、`requires`（依赖的能力或外部运行时如 `node`、`openflow3d`）、`tools`（暴露的 `tool_id` 列表）。

## 2. 生命周期与安全边界

1. **注册校验**：注册前必须通过 `plugin.schema.json` 校验，拒绝重名静默替换、循环依赖、不兼容 `api_range`。
2. **可信来源**：内建插件随应用启用；外部插件必须由用户显式安装并标记启用，工程内的 `plugins.yml` 不能自行授权。CLI 和 MCP 默认关闭外部导入，可信宿主可在核实来源后显式传入 `Cad2SimHub(..., allow_external=True)`。
3. **状态机**：插件状态区分为 `not_installed`、`disabled`、`ready`、`missing_dependency`、`failed`。禁用插件不执行初始化。
4. **故障隔离**：单个插件缺失依赖或运行失败仅影响依赖该能力的工具，其他无关工具保持 `ready`；必要审计插件不可用时，正式交付入口必须阻止放行。
5. **外部进程**：需要 Node.js（如 DWG 解码、OpenFlow3D）的插件必须通过受控子进程调用，并限制输入输出目录与超时时间。
