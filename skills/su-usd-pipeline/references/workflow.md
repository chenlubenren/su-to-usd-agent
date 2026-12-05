# 审阅与执行契约

本节适用于当前 Codex 会话直接审阅并写计划，不调用独立模型服务的方式。执行命令都使用同一个已安装的 `su_usd` 核心。所有相对路径按命令当前目录或任务 JSON 所在目录解析；下面文件名为具体操作示例，替换为当前用户的实际输入和输出。

所有执行任务必须显式引用已审阅 `plan`。当前工具不读取模型服务凭据，也不存在无计划自动调用外部模型的分支。

## 1. 导入与清点

从 SKP 开始时先建立固定的导入产物：

```powershell
python -m su_usd import source.skp data/imported.usdc
python -m su_usd inspect data/imported.usdc --out data/manifest.json --scene-id scene001 --category 13停车场
```

若输入已有 USD，直接检查。外部审阅计划针对同一 USD 内容、依赖和对象分组；写计划后不要重新导入到另一临时位置，再期待原计划仍匹配。

`inspect` 的对象分组只是起点。若实例中混有字形、家具和结构，先建立新的 `scene-spec.json`，明确互不重叠的 `objects` 及 `rooms`，再用 `--scene-spec data/scene-spec.json` 重新检查；后续任务也引用同一份 spec。每个可见 render mesh 必须恰好归属一个对象，所有 `mesh_paths` 位于对应 `prim_path` 之下；不要把同材质的物件全场合并。

需要孤立几何证据时，可在当前任务运行一段 Python 调用公开模块：

```python
from pathlib import Path
from pxr import Usd
from su_usd.common import read_json
from su_usd.preview import object_preview

manifest = read_json("data/manifest.json")
stage = Usd.Stage.Open(manifest["source_usd"])
for obj in manifest["objects"]:
    object_preview(stage, obj, Path("data/views") / (obj["object_id"] + ".png"))
```

视图只用于几何证据，不带纹理。直接读取 `manifest.materials[].textures[].path` 指向的真实贴图，按内容去重后审阅；需要时查看完整 USD、多角度或局部视图。`diagnose_scene(source, manifest)` 可以列出共面和顶盖几何候选，不能自行决定地面优先权或删除上层楼板。

检查导入报告 `<stem>_source-info.json`。`needs_review` 表示未处理实体、UV 或精度问题；解决前不能把该转换称为完整保真。阶段报告中的限制必须传递到交付结论。

## 2. 写计划

计划 JSON 从本次 manifest 复制 `source_sha256` 和 `scene_fingerprint`，不要手填或复用旧值。顶层包含：

| 字段 | 用途 |
| --- | --- |
| `schema_version` | 当前为 `1` |
| `source_sha256`、`scene_fingerprint` | 绑定实际输入和对象分组 |
| `actions` | 精确动作；每项包含 `action`、`parameters` 和非空 `reason` |
| `semantic_objects` | 按已有 `object_id` 更新类别、角色与英文描述；不能重定向 `prim_path` 或 `mesh_paths` |
| `post_edit_semantic_objects` | 对材质替换、代理或其他改变外观/语义的保留对象，提供已复核的最终描述 |
| `rooms` | 真实房间清单；未知不编造，物体 `room_id` 可以为 `null` |
| `needs_review` | 尚未解决的具体问题字符串列表 |
| `diagnostic_decisions` | 对合法叠层或必须保留的顶盖候选，记录 `mesh_paths`、`decision: "keep"` 和非空 `reason`；路径使用实际诊断结果 |
| `text_policy` | `{ "enabled": true, "audit": { "textures": [...], "geometry": [...] } }` |

纹理 audit 每项使用真实 `material_path`、`sha256`、`status`（`text` / `clear` / `uncertain`）和证据说明。几何 audit 每项使用 `object_id`、`status`、`preview_complete` 和证据；只有已具备相应表面审阅覆盖时才能将 `preview_complete` 设为 true。生成器的已知合成几何可引用构造事实，真实资产必须有实际审阅依据。

对最终保留物体补充可靠英文 `description`，以及可获得的 `appearance`、`identity_attributes`、`spatial_description`。未知外观属性留空；`aliases`、`referring_expressions`、`relations` 可以为空。不要把几何投影里的灰色当作原始材质颜色，也不要保留已经去除的招牌文字或旧外观描述。

支持的动作与关键参数：

| 动作 | 目标与参数 |
| --- | --- |
| `keep` / `request_review` | `object_id`；保留或待审 |
| `remove_object` | `object_id`；完整非保护对象，未知角色删除必须有明确证据和 `confirmed: true` |
| `remove_text_geometry` | `object_id`、`confirmed: true`；只用于完整、孤立的文字对象 |
| `remove_roof_part` | `object_id`、`confirmed: true`；可用 `mesh_paths` 精确指定所属子网格；必须已确认楼层关系 |
| `strip_text_material` | `material_path`、`confirmed: true`、可选 `color: [r,g,b]`；无字材质替换，不删除物体 |
| `repair_coplanar_region` | `object_id`、`occluder_object_ids`；先确定区域归属，`plane_tolerance_m` 默认 0.0001 |
| `replace_proxy` | `object_id`、`confirmed: true`、`shape: "box"`；仅非保护、有厚度、单一无贴图材质对象，保留局部坐标外框 |
| `simplify_mesh` | `object_id`、`ratio`、`max_error_m`；第一版禁止保护对象减面 |

参数位于每项 `parameters` 对象中。不要执行模型生成的任意代码来代替受控动作。具体参数受到执行器校验；拒绝的动作应修正规划或对象划分，不能绕过保护。

`action`、`object_id`（或 `material_path`）和 `reason` 位于动作顶层；只有 `confirmed/color/mesh_paths/occluder_object_ids/ratio/max_error_m` 等操作参数放在 `parameters`。`scene_id`、`object_id` 使用 ASCII 字母或下划线开头，随后可有字母、数字、下划线；分类与项目文件夹可以使用中文。调用 USD Python 的导出函数时使用解析后的绝对路径，避免 Windows 中文工作目录下的相对路径问题。

对共面候选，执行明确裁切/移除，或在 `diagnostic_decisions` 中为该路径对写下有依据的保留理由。只有名称暗示标线、没有实际审阅时不能填写保留结论。顶盖决策同样记录单个候选 mesh 的路径；未解决候选会阻止完整交付。

## 3. 运行和复核

任务文件以已检查的 USD 为 `source`，显式引用计划，因此不会发起独立模型调用。例如将下列文件保存为 `data/job.json`，与 manifest、导入文件和审阅计划放在同一目录：

```json
{
  "source": "imported.usdc",
  "scene_id": "scene001",
  "category": "13停车场",
  "project": "项目1",
  "output_root": "../outputs/交付模型",
  "plan": "reviewed-plan.json",
  "allow_incomplete": false
}
```

使用过 `scene-spec.json` 时，在任务中增加相同文件的 `scene_spec` 路径。然后运行：

```powershell
python -m su_usd run data/job.json
python -m su_usd validate outputs/交付模型/13停车场/项目1
```

`run` 不覆盖已有项目，修订输出使用新项目/版本目录。只有需要交付待审草稿时才将 `allow_incomplete` 设为 true，并明确其状态；它不能绕过无效几何或不一致引用。检查标准输出、`.runs/.../run.json`、变更清单和最终报告，区分失败、待审和通过。

顶盖候选须由当前会话根据层高、楼板、坡道与可行走表面审阅，不把任意高处平面都当作可删除的顶盖。

最小可复跑演示：

```powershell
python -m su_usd demo --directory data/skill-demo
python -m su_usd run data/skill-demo/job.json
python -m su_usd validate data/skill-demo/delivery/演示/项目1
```

演示含生成的文字贴图、孤立字形和受保护交互物体，不依赖外部模型或 API key。它验证工具链，不代表真实大型场景已经通过视觉或物理验收。

## 内部视图发现新问题时

总览不能证明小字或家具背面已经干净。先用可见内景定位具体表面，并回查完整模型和原始导入，区分真实缺面、分别减面后的正反面错位、合法开孔与渲染假象。恢复严格证明的原始成对表面时，仅替换所需几何属性；整 prim 覆盖会丢失后加的物理属性、绑定或身份，不可借恢复几何一并回退。

合法正反面已正确配对仍有黑片时，还应检查同方向的跨网格精确重复。先将问题像素对应到具体表面，在明确空间范围内比较完整有序坐标、绕序、法线、UV、材质关系、世界变换和可见性；同一实体内完全一致且无门或编号支撑引用的重复叶网格可精确去除。保留一份原面并用同相机、同材质、同灯光对比验证，记录清理边界；这不等于全场跨网格共面或破面检查已完成。

浮雕文字换成底色后仍然是文字。删除前核对字脚下是否有完整底面；没有底面时，只按真实字脚边界补齐确认的孔域，保留中心孔、握持孔及其它真实开口，不在已有底面上重复铺面。无法确定边界时保留为待审项。

同视点修复前后图用于说明变化。主体几何变动后，复查新增编号的支撑、相交和局部字形可见性；原编号字符串、身份、世界变换与材质若保留，可逐项比较建立传递证据。历史编号/视觉报告保留其真实旧源哈希，新修订另建记录，不能仅改写旧哈希冒充重跑。

最终 USD、USDZ、JSON、简化 SKP、分类源和新预览同步后，再汇总当前几何报告、清单、减量图与压缩包。总结中的媒体逐一绑定当前交付或经证明不变的打包源；沿用旧预览且没有独立渲染源记录时，明确该限制。漫游镜头和展示补光不证明导航可达、动态门或物理接触已经通过仿真。

## 材质与支撑返修

以当前正式交付 USD 建立可恢复副本，保留已修复表面、去文字结果、编号和门姿态。先检查实际材质绑定、贴图是否可解析、逐角 UV、透明连接和源材质角色，再区分资源丢失、无贴图材质和渲染映射错误。木、织物、金属、涂层、石材等按真实物件和已有面域分别编辑，保留有用贴图；不能把所有浅色表面统一染灰，或把医疗白色塑料直接判为丢材质。

室内家具整体发白也可能来自过强的新增灯光。实际 USD 仍有深色材质时，先在保留当前材质、相机和灯具尺寸的局部副本中比较灯强，核对 normalize、曝光及导入器单位映射；确定后只修改对应已保存灯光并重出最终图，不用改色掩盖过曝。

`UsdPreviewSurface.opacity` 是表面透明度。某些 Blender 版本把数值 opacity 导入为 `Transmission Weight = 1 - opacity` 而保留 `Alpha = 1`，随后只清零 transmission 会变成不透明表面。共享 `scripts/render_materials.py` 从源 USD 提取数值或直接 UVTexture alpha，并在渲染副本中忠实恢复 Alpha；此适配不能替代实际 USD 材质修订。玻璃／水的颜色、粗糙度和透明度应写回 USD，不能删玻璃网格伪装透明。保留有意义的水面、池底与高度差，并区分表面透明与体积折射／流体模拟。

带纹理的水幕、植被等需保留真实 alpha 轮廓及 `scale/bias`。调总体透明度时修改已连接纹理的 alpha 比例，不能断开连接后设常数，否则透明背景会变成矩形灰板。检查源 RGBA，而不是只看 RGB 缩略图；预览需要确认轮廓、背景和叠层透明度，正反成对玻璃仍按严格配对规则处理。

浮空判断逐一检查实际支脚、脚轮或底座的接触点，并对外部真实支撑三角面求接触位置的高度，排除被检查物件自身几何。支撑可能是倾斜面或由倾斜三角组成的弯曲轨顶，不能只筛水平面；整个组件 AABB 最低点也不能证明各轮／脚落地。先隔离真实支撑子件，核实局部地板、台面或轨顶及是否有支座，再按同一实体修改，保留编号和依赖关系；不全场统一下压。保存各接触点、命中的支撑网格及其高度、间隙和移动量，并重新检查穿插。静态接触检查不等于重力仿真通过。

车辆按实际轮数逐胎检查。在各轮胎面底部取多个点求有符号间隙，区分离地与穿入，并核实命中的是车轮所在的路面、坡道或装卸平台。各胎间隙一致时可沿竖直方向平移整车。前后或左右间隙有系统性差异时，可根据各轮的支撑高度对整车做小角度刚体调平，再从最终 USDZ 重测每一胎。保存修前修后的同机位侧视图、整车变换、逐胎残差及支撑面来源。坡道上的车应保留路面坡度。

旧多边形 USD 同步 SKP 前可能需显式三角化。凹多边形不能用任意扇形拆分；用可靠的原多边形 tessellator 获取原 corner／face 映射，再保留精确顶点、变换、逐角 UV／法线和材质子集。三角化后的严格零面积面交给共享 `clean_exact_faces`，不放宽 SKP 验证容差。记录拓扑变化、去除数和文件体积变化，不能声称所有几何属性逐字不变。

先以低清确认真实视点没有落在墙板或水幕内，并核对文件自带照明；再冻结最终 USD、生成 USDZ／JSON、从交付 USD 同步 SKP、重新渲染。任何后续材质连接、位置、拓扑或灯光修改都需更新相应包、哈希和媒体。旧报告留原哈希归档，新报告分别列出本次检查范围与未运行项目。
