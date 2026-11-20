# 标准交付契约

每个项目目录交付 `<scene_id>.usd`、`textures/`、`<scene_id>_metadata.json`、`scene_understanding.json`，另附自包含 `<scene_id>.usdz`、`scene_metainfo.json` 和 `package-report.json`。上层目录按“交付模型/分类/项目N”组织。`scene_id` 使用以字母开头的 ASCII 标识。

`metadata` 严格采用参考文件的 `isaac_standardized_scene_metadata`、字符串版本 `2.3.0`。顶层字段为 `schema / schema_version / generated_at / scene_id / units / coordinate_system / usd / products / materials / build_stats`。对象记录使用 `id`，保留真实 USD 路径、变换、包围盒、网格统计、材质和已作者化的物理配置；不根据外观虚构质量、碰撞或关节。

`scene_metainfo.json` 是最小映射桥，字段为 `scene.scene_id`、`objects[]` 的 `object_id / room_id / prim_path` 及 `rooms[].room_id`。它并不声称实现未提供的下游完整几何/物理 schema。目标任务程序的实际导入和仿真仍需联调。

`scene_understanding.json` 使用整数版本 `1`，顶层字段为 `schema_version / scene_id / objects / rooms / relations / inputs / build_status / understanding_errors`。每个对象/房间恰好出现一次，ID 与映射桥一致。物体必含 `object_id / room_id / description / aliases / referring_expressions / relations`，可选 `appearance / identity_attributes / spatial_description`。描述使用英文；无可靠指代表达时使用空数组，不能用内部 ID 伪造唯一性。

`inputs` 只含 `scene_metainfo_sha256` 和 `scene_usdz_sha256`，计算最终文件字节的 SHA256，不能用编辑版 USD 的哈希替代 USDZ 哈希。未知房间使用 `null`；关系必须引用现存 ID，`inside` 必须与房间归属一致。

默认拒绝语义信息不完整的交付。显式允许草稿时，缺失的描述标为待审，`build_status=incomplete`，附未完成原因；几何、资源、ID 或哈希错误不能通过草稿模式绕过。`complete` 表示结构化交付契约通过，不表示机器人任务或物理仿真已验收。

交付构建采用临时目录，检查成功后才落入最终目录；已存在的项目不会被覆盖。所有贴图使用相对路径并按内容哈希去重；USDZ 使用 OpenUSD 的对齐归档写入器保留相同相对路径。校验器验证外部贴图与包内资源字节相同、USD 与 USDZ 的组合数据相同，并从包内场景重新计算 metadata。

执行契约的实现见 `src/su_usd/validation.py`。本规范与验证器来自用户提供的 metadata 示例及语义交付说明，而非推测的下游接口。
