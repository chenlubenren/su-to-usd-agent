# 标准交付契约

基础制作标准是 **模型文件＋材质文件夹＋metadata＋一个场景级语义 JSON**。本资产库已选择精简交付：按 `交付模型/<分类>/项目NN_场景名称/` 命名，每项目只含 `<scene_id>.usdz`、`<scene_id>_metadata.json`、`scene_metainfo.json`、`scene_understanding.json` 四个文件，材质内嵌 USDZ。下列可编辑 USD、SKP、预览与审阅报告留在制作目录；其他任务依当次选择。语义 JSON 包含多个物体与房间记录，不是每个物件一个文件。

同一项目包括：

- `<scene_id>.usd`：可编辑 USD，纹理使用相对路径。
- `textures/`：保留内容所需的贴图，内容哈希去重；已去除文字的图片不能残留为依赖。
- `<scene_id>_metadata.json`：遵循已提供样例 `isaac_standardized_scene_metadata`，版本 `2.3.0`，保留 `products / materials` 字段结构。
- `scene_understanding.json`：整个场景的语义文件，`schema_version` 为 `1`。
- `<scene_id>.usdz`：包含同一最终几何和资源的自包含包。
- `scene_metainfo.json`：连接场景、对象 ID、房间和 prim 路径的适配文件。
- `scene_additions.json`（有增强时）：编号/门牌绑定、支撑与质量设定、灯光/相机清单及各验证级别，不擅自改变既有 metadata 或语义 JSON 顶层字段。
- `预览.png`：最终版本重新生成的预览，检查文件内保存的照明和初始相机；旧几何预览不能冒充新版。
- `package-report.json`、质量/变更/文字审阅报告：记录范围、验证与待解决项。

metadata 的对象 ID 位于 `products[].id`。语义文件使用 `objects[].object_id`，两者值相同。`scene_metainfo.json` 用 `scene.scene_id / objects / rooms` 桥接语义规范；它目前是已知 ID/房间/路径字段的适配，不冒充未提供的完整下游物理/任务接口。

## 字段与一致性

metadata 的顶层包含 `schema`、`schema_version`、`generated_at`、`scene_id`、`units`、`coordinate_system`、`usd`、`products`、`materials`、`build_stats`。几何、世界变换、包围盒、材质槽及已有物理字段来自最终 USD；不能根据模型名称编造质量、碰撞或关节已配置。

语义文件顶层包含 `schema_version`、`scene_id`、`objects`、`rooms`、`relations`、`inputs`、`build_status`、`understanding_errors`。物体必须精确覆盖最终对象 ID，房间必须精确覆盖最终房间 ID；无重复、无悬空引用。`room_id` 未知使用 null。物体的最低字段是 `object_id / room_id / description / aliases / referring_expressions / relations`。

物体和房间描述使用真实英文。稳定属性只放颜色、材质、形状和图案；初始位置与支撑关系单独描述。`unique: true` 必须确实唯一，不能用内部 ID、坐标或编号伪造自然语言的唯一性。

`inputs` **仅包含** `scene_metainfo_sha256` 和 `scene_usdz_sha256`，均为最终文件字节的小写 SHA256。不能把 USDC 或 metadata 的哈希填入 USDZ/metainfo 字段。

按顺序生成：最终清理几何/无字材质 → 已审阅的门打开初态与场景增强 → USD 与纹理 → USDZ → metadata 与 metainfo → 两个文件哈希 → 最终语义 JSON → 跨文件验证与新版预览。发生对象删除、代理替换、材质去字或位置变动时，更新最终描述和所有依赖；不得沿用旧哈希或旧文字地标描述。用户要求的简化 SKP 也绑定这一最终版本，并保存重读核验与原件回退路径。

`complete` 只用于当前契约检查通过且没有未解决必需项的语义文件。缺失语义或文字审阅不完整时输出 `incomplete`，同时写入原因。文件验证通过不等于目标仿真器的导航、抓取或开合任务已经实测通过。

## SKP 回读中的数值问题

遇到三角形无法一一配对的错误时，先保存失败网格路径、预期与实际三角数组，以及可重读的临时 SKP，区分位置、绕序、材质与 UV 的差异。极细但非零面积的三角面可能只产生约机器精度的位置舍入，却因世界平移后的减法消去放大法线误差；不能因此删除原面或放宽阈值。核心导出器在构造仿射三角时直接计算源边，回读时将 SDK 实际局部边乘真实线性变换，再计算绕序法线，避免先加世界平移再相减。仍按原位置、法线、材质和 UV 阈值逐面验证；修复须用真实失败网格回归，并确认反绕序、错误材质、超限位移仍被拒绝。

汇总时同时检查模型与依赖贴图、JSON、SKP、预览的完整文件集合和哈希。USD 文件哈希不变不能证明外部贴图不变，也不能单凭它复用旧预览。保留旧项目的原批次记录，并独立更新本批项目数、面数和文件字节统计，避免继承旧汇总中的新增数量。

## 经验边界

已有停车场问题是绿色地面与外围灰地坪约 5,613 m² 的覆盖，采用区域边界裁切并保留真实坡道；不能将“单面地板”作为错误条件。已有办公室原本隐藏天花、停车场源本已去顶，这些历史案例不证明通用自动删顶完成。

旧办公室曾删除书刊，但当前用途包含交互任务，因此这种旧动作不能直接套用。停车场的格栅代理替换保留设施外框，不能推导出所有细小设施都可删。文字清理对必要物件优先去掉文字表现，对纯文字几何才整对象删除。

这些经验用于选择判断与验收，不是固定对象编号或统一减面比例。原始资产和历史私有路径不需要复制到公开 Skill 包中。
