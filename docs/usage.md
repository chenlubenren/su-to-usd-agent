# 配置与操作

## 任务文件

路径相对于任务 JSON 所在目录。下面是格式示例，实际运行需替换成自己的文件。

```json
{
  "source": "imported.usdc",
  "scene_id": "parking001",
  "category": "13停车场",
  "project": "项目1",
  "output_root": "../交付模型",
  "scene_spec": "scene-spec.json",
  "plan": "plan.json",
  "allow_incomplete": false
}
```

`plan` 必填，缺少计划会在导入和创建输出之前拒绝执行。`source` 可为 SKP，并设置 `sdk_path` 或进程环境变量 `SKETCHUP_SDK_DIR`。分步审阅推荐先单独导入 USD。

所有命令默认离线执行，不读取 `.env`、不调用模型 API。`--no-env` 作为旧命令兼容参数保留；`--env`、`doctor --online` 和任务 `env_file` 已移除。旧任务中的 `strip_text`、`simplify`、`roof_mode`、`max_model_calls`、`max_preview_faces` 也不再接受：文字、减面和顶盖决策明确写入审阅计划。

`scene_spec` 可省略；自动识别的扁平/混合对象可能需要补分组。只有明确不承担上层行走功能的顶盖才能列入移除动作。`allow_incomplete=true` 允许带错误清单的草稿，不会把状态改成 complete。

`run` 不逐个请求批准。不确定项集中记录，默认阻止完整交付。未知字段、错误ID、过期指纹和保护对象误删均拒绝执行。返回码：完整资产/命令完成为 `0`，失败为 `1`，未完成交付为 `2`。

## 对象边界与保护

`scene-spec.json` 包含 `objects`、`rooms`。对象至少含 `object_id/name/category/prim_path/mesh_paths/room_id/role/protected`；其根必须包含且只包含自己的全部可见网格后代，全场覆盖恰好一次。

`structure/interaction/support/landmark/obstacle` 为硬保护角色。杯子、书本、键盘、门把手不能仅因体积小而删除。混合父组中有墙体或交互物体时，先按来源拆分分组再审阅，不直接删除父节点。未知房间使用 `rooms:[]`、`room_id:null`，不虚构空间或物理事实。

## 计划契约

最外层复制当前 manifest 的 `source_sha256`、`scene_fingerprint`，并提供 `actions`。外部贴图/图层也会校验，资源或分组变化后旧计划失效。每动作有 `reason`，参数放入 `parameters`。

可用 `python -m su_usd plan manifest.json --out plan.json` 创建模板。模板的对象和贴图审计均为 `uncertain`，`needs_review` 明确待审；当前 Codex 会话完成实际审阅后再填写证据与动作。命令不会从名称或清单自动声称视觉检查通过。

| action | 定位及参数 | 约束 |
| --- | --- | --- |
| `keep` | `object_id` | 保留 |
| `remove_object` | `object_id`；未知角色需 `confirmed:true` | 不能删除硬保护对象 |
| `remove_roof_part` | `object_id`、`confirmed:true`，可选精确 `mesh_paths` | 不以高度判断混合结构 |
| `remove_text_geometry` | `object_id`、`confirmed:true` | 独立完整文字对象 |
| `strip_text_material` | `material_path`、`confirmed:true`、`color:[r,g,b]` | 删除含字纹理连接并换素色，保留必要物体 |
| `repair_coplanar_region` | `object_id`、`occluder_object_ids`，可选 `plane_tolerance_m` | 局部共面差集，保留属性；不能压平坡道 |
| `replace_proxy` | `object_id`、`confirmed:true`、`shape:"box"` | 非保护对象，支持的单材质；纹理代理需先去纹理 |
| `simplify_mesh` | `object_id`、`ratio`、`max_error_m`，可选 `side_pairs` | 合法双面同步，边界/UV/法线约束 |
| `request_review` | `object_id`、理由 | 保留并阻止完整交付 |

`ratio` 是目标保留比例，不是承诺；误差参数也不是严格全表面误差上界。工具执行独立抽样和关键边界检查，超差恢复原组。

`semantic_objects` 可补角色、类别和英文语义，不能改ID/几何路径或解除原保护。`post_edit_semantic_objects` 记录改材质/代理/地面修复后重新确认的描述、外观和关系。缺少所需更新时进入待审，执行器不调用外部模型补写。

明确合法的叠层或高位水平面可用 `diagnostic_decisions` 记录保留证据：每项包含 `mesh_paths`（重叠面两路径或顶盖候选单路径）、`decision:"keep"`、`reason`。路径必须来自当前诊断，不能照搬其他场景编号。未解决的实际重叠或超出诊断预算不会被标为无问题。

## 文字审计

覆盖源模型各语言文字、数字、文字商标、水印、车牌、标签和细小印刷；普通条纹或无字图标不等同文字。清单追踪材质连接，包括共享外部着色节点。大纹理按原分辨率重叠分块，透明图在明暗背景检查，按内容哈希去重。可用 `su_usd.review.texture_tiles` 生成本地审阅切片。

必要物体上印字时移除含字纹理并换干净材质；独立字形删除；混在结构中的文字需先分离。当前不做图像局部修补。八方向几何预览主要覆盖外表面；抽样、遮挡内部及无法辨认的部位必须标明待审。

Skill 离线计划同样提供 `text_policy.enabled=true` 与实际审阅记录：

- `audit.textures[]`：`material_path`、该图 `sha256`、`status`（`text/clear/uncertain`）、`evidence`。
- `audit.geometry[]`：`object_id`、`status`、`preview_complete`、`evidence`。只有实际检查完整时才填 true。

缺失或不确定的审计不能完成交付。材质网络之外的资源会列为待定位，空数组不能绕过该检查。禁止为通过校验伪造“已审阅”。

按新任务专门增加的物体编号和门牌不属于要删除的源广告文字。应在源文字清理后增加，并保留标识与对象/房间的唯一绑定、安装依据和可读性检查；未检查可读或可达时，不写成合格任务目标。

## 运行与交付记录

结果在 `output_root/分类/项目N/`，过程在 `output_root/.runs/运行编号/`，包含 manifest、前后诊断、计划、视图、中间USD与错误状态。失败保留过程供排查；当前不自动断点续跑，修正后可复用导入USD和新计划重跑。

最终目录在所有文件验证与报告写入后才发布，已有目录不覆盖。通过字段与资源校验不意味着仿真成功；`qa_report.json` 明确记录 `simulation.status=not_run`，物理信息只读取已有USD事实。

## 支持边界

静态、米制、Z-up、显式三角网格。SKP importer输出该格式；外部 USD 动画、原生实例化、复杂变换或不支持属性需先处理。SketchUp image entities、UV异常及精度问题明确报告。

诊断和预览均有预算，超限显示覆盖不足。大型校园、多层建筑和内部字形遮挡尚需审阅。目标仿真器接口、图像局部去字和批次断点恢复仍需专项验证；照明、相机、新增物品、同步 SKP 等扩展按各自报告确认，不能从本段推定已完成，参见场景处理原则。
