# 模型和接口约定

- 项目目录包含 cad2sim.yml、sources 和可选 profiles。design.json 保存确认过的提案及来源摘要。草稿在 .cad2sim/ir/draft.json，布局、工艺、参数、图纸证据及运行轨迹均是可重建数据。正式离线 HTML 经统一原子发布入口写入工程根目录，`.cad2sim/out` 仅保留内部暂存与 JSON 产物。
- 数据来自登记顺序，字典递归合并，数组整体替换。普通来源只允许一个主布局。精细标注必须显式设为 annotation，并绑定 for_sha256。文本图纸计算摘要前统一行尾。确认的参数覆盖源参数，命名工况覆盖同名参数，单次重算最后生效。修改资料或重建会使旧结果失效。
- 图纸归一为毫米。约定 X 向右、Y 向上。unit_mm 表示每个图纸单位的毫米数。设备使用独立 id。分支可用 main 指定主线，主线用 from_station 指定拆垛机，分支用 to_station 指定码垛机。未显式给出时，按分支起点与主线重合、最近设备和接驳点生成候选。必须在草稿中确认。AGV 支持 dock_node、pick_nodes、rack_nodes。没有接驳标注时按最近节点计算，未计站点到该节点的短驳。
- 未知 DWG 块在底图显示外包框，部分曲线离散化。原图不是逐像素渲染。DXF 支持标准文件和旧样例的简化 ENTITIES 格式。只在端点与已有路段重合处拆分路网，单纯交叉不连通。由 AI Agent 通过 `inspect_drawing`、`propose_design` 按图元、块或图层映射并经用户核对。
- 连续输送默认使用一条有向链，process.rules 可指定多条 SKU 路径、工位节拍、并行数量和停机窗口。配零使用供料、拆垛、主线分支、码垛、回库工序。点到点 AGV 需要一个供料口和一个成品口及往返可达路网。规则见 [输送仿真说明](../AI.md#从图纸与中文说明建立输送仿真)。未知阶段、任意脚本条件和不适用的规则会阻止确认。
- 标准订单列为 order_id、sku、boxes，可用 flow、release_minute，flow 为 pick 的行参与配零。SKU 表字段为 sku、name、pallet_boxes、layer_boxes。整车车次表按原列序校验整板、零头、表尾和栈板车。只有目标量时按成品托容量生成计划批次，不能当成真实 SKU 订单。
- Trace 2.0 的 movements 每行依次为放行秒、取箱秒、码完秒、路径索引、订单行索引、取料位、成品位、交接秒。未交接为 null。双线调度另附第九列暂存段放行秒。搬运路径索引为 -1。vehicles 保存每车空驶和载货路线、装卸时间。duration_s、frames 和 kpis 按班次统计，replay_s 是回放时长。双线项目另有 dispatch 批次、设备、分支与缓存统计，完整回放包括班后清尾。播放器按时间索引计算位置。完成、在途和未放行三项相加等于目标箱数。在途包含已放行但尚未完成交接的箱子。
- 扩展新流程需同步 core/design.py、kernel/topology.py、kernel/engine.py 和时间轴测试。扩展新设备外观使用 gui/static/generic_25d.js。插件注册和加载位于 runtime。JSON Schema 随 Python 包分发于 cad2sim/spec。
