# SU to USD Pipeline

将 SketchUp 场景转换为导航与物体交互用的 OpenUSD 资产，清理顶盖、地面共面冲突、非必要装饰和文字内容，简化网格并输出标准交付包。提供 **Agent 版** 和 **Codex Skill 版**，共用导入、处理与校验代码。

## 两种入口

| 版本 | 入口 | 决策方式 |
| --- | --- | --- |
| Agent | `su-usd run job.json` | 调用 `gpt-6-astra`，分析对象/视图并生成执行计划 |
| Skill | `skills/su-usd-pipeline/` | 当前 Codex 会话检查资产、编写计划、调用相同工具；无需额外模型 API |

保护通行结构、可操作小物件及支撑面。独立文字模型可以删除；必要物体上的含字贴图替换为无字材质，保留物体几何。原 SKP、USD 与贴图不覆盖。

## 已实现与范围

- SKP SDK 导入：米制、Z-up、完整实例层级、源面记录、逐角法线/UV、正反面材质与透明贴图。
- 对象/材质清单、局部平面重叠诊断、顶盖候选、源文件和依赖指纹。
- 模型规划、原分辨率文字纹理分块审计、八方向几何预览、角色保护及调用预算。
- 精确对象/顶盖/文字删除、含字材质清理、共面差集、箱体代理、属性约束减面及正反面同步。
- USD、贴图、metadata、语义JSON、USDZ与映射文件的标准打包和独立校验。
- 过期计划拒绝、失败不发布、源文件不变、阶段记录和待审状态。

这是可运行的第一版。多层删顶、混合网格文字拆分、地面归属不明及无法覆盖的复杂资产进入待审。文字判断依赖审阅证据，多视角不能证明遮挡内部绝无文字。尚未接入具体仿真器，文件校验不代表导航与物理交互成功。

## 安装

需要 Python 3.11+、Node.js 18+。SKP 输入另需 Windows 本机 SketchUp SDK；已有 USD 可直接使用。SDK、密钥和真实模型不随仓库发布。

```powershell
python -m pip install -e ".[dev]"
npm ci
Copy-Item .env.example .env
# 编辑 .env 填写 API key 与本机 SKETCHUP_SDK_DIR。
python -m su_usd doctor
```

已有 `.env` 时直接编辑，不复制覆盖。实际模型 ID 是 `gpt-6-astra`；`doctor --online` 验证文本/JSON连接，图片审计在运行时单独检查。

## 跑通示例

示例由代码生成地板、支撑面、交互方块、文字贴图和独立字形，无需外部资产。

```powershell
python -m su_usd demo --directory data/demo
python -m su_usd run data/demo/job.json
python -m su_usd validate "data/demo/delivery/演示/项目1"
```

`job.json` 使用已审核计划，不调用模型。它删除独立字形和方块文字贴图，保留方块、地板及支撑面，再生成完整交付包。真实 Agent 示例：

```powershell
python -m su_usd run data/demo/model-job.json
```

模型示例允许草稿。存在疑点时返回码 `2`、语义状态 `incomplete`；完整资产返回 `0`，失败返回 `1`。已有目标目录不覆盖，修改项目名称可输出新版本。

## 使用自己的场景

```powershell
python -m su_usd import "data/input.skp" "data/imported.usdc"
python -m su_usd inspect "data/imported.usdc" --scene-id scene001 --category 13停车场 --out data/manifest.json
python -m su_usd plan data/manifest.json --out data/plan.json --max-calls 128
```

`plan` 仅写计划和视图。Skill 可以检查 manifest、几何诊断和图片，直接编写计划。随后准备任务文件，将 `source` 指向已检查的 USD、`plan` 指向审核后的计划，再执行 `run`。任务格式、动作参数与文字审计见[操作说明](docs/usage.md)。

## 安装 Skill

```powershell
python scripts/install_skill.py
```

默认安装到当前用户 Codex skills 目录；已有技能须显式 `--update`。重新加载技能后使用：`使用 $su-usd-pipeline 将这个 SKP 清理为无文字的导航与交互场景，并生成标准交付文件。`

Skill 调用已安装的 `su_usd`，在其他机器上需先安装本仓库的 Python 与 Node 依赖。

## 标准交付

```text
交付模型/13停车场/项目1/
  scene001.usd
  scene001.usdz
  textures/
  scene001_metadata.json
  scene_metainfo.json
  scene_understanding.json
  package-report.json
  qa_report.json
  change_log.json
  text_audit.json
```

metadata 使用原 `products/materials` 2.3.0 字段；语义使用 `objects/rooms`。桥文件关联对象ID、房间与模型路径，定稿后计算桥和 USDZ 的 SHA256。桥的完整下游物理接口尚未联调，见[交付契约](schemas/delivery-contract.md)。

## 检查

```powershell
python -m pytest -q
```

设置 `SKETCHUP_SDK_DIR` 后运行真实 SDK 最小 SKP 测试，否则这部分跳过。其余合成 USD 测试覆盖文字清理、交互保护、共面修复、减面、交付字段与篡改检查。

[操作说明](docs/usage.md) · [规划与历史案例](docs/pipeline-plan.md) · [交付契约](schemas/delivery-contract.md) · [首版验证记录](docs/validation.md)
