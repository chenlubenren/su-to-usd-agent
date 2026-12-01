# SU to USD Pipeline

将 SketchUp 场景转换为导航与物体交互用的 OpenUSD 资产，清理顶盖、共面冲突、非必要装饰和源模型文字，简化网格并生成标准交付包。由当前 **Codex 会话审阅场景并编写计划**，本地工具执行明确动作、验证并打包。

独立外部模型 Agent 已移除。工具不调用模型 API、不读取 `.env`，`run` 必须指定审阅计划。仓库与 Python 包沿用原名称 `su-to-usd-agent`，便于已有安装继续使用。

## 工作方式

1. 导入 SKP 或检查既有 USD，保存来源摘要、对象/材质清单和几何诊断。
2. Codex 查看模型、原分辨率贴图和局部视图，确定实体边界、房间、保护范围及修改依据。
3. 编写与当前源文件和场景指纹绑定的计划，再执行清理、减面与交付。
4. 复查最终几何、语义、资源及预览；未解决项保留待审，不宣称仿真通过。

保护通行结构、可操作小物件和支撑面。源文字与按任务新加的编号、门牌分别处理；不能先加号牌再按源文字规则删掉。默认输出新版本；用户明确要求同步简化 SKP 时先备份原件，再核对 SKP 与交付 USD 的对应关系。

## 安装

需要 Python 3.11+、Node.js 18+。SKP 输入另需本机 Windows SketchUp SDK；SDK 和真实模型不随仓库发布。

```powershell
python -m pip install -e ".[dev]"
npm ci
python -m su_usd doctor
python scripts/install_skill.py
```

SDK 路径通过 `import --sdk-path`、任务 `sdk_path` 或进程环境变量 `SKETCHUP_SDK_DIR` 指定。更新已安装 Skill 使用 `python scripts/install_skill.py --update`。

## 跑通示例

```powershell
python -m su_usd demo --directory data/demo
python -m su_usd run data/demo/job.json
python -m su_usd validate "data/demo/delivery/演示/项目1"
```

示例包含已知地板、支撑面、交互方块、文字贴图和独立字形，以及明确审阅计划。它删除源字形和含字纹理，保留方块、地板和支撑面。

## 使用自己的场景

```powershell
python -m su_usd import "data/input.skp" "data/imported.usdc" --sdk-path "C:/SketchUpSDK/binaries/sketchup/x64"
python -m su_usd inspect "data/imported.usdc" --scene-id scene001 --category 13停车场 --out data/manifest.json
python -m su_usd plan data/manifest.json --out data/plan.json
```

`plan` 只创建待审模板：不推断对象用途、不执行修改、不填写通过证据。Codex 按 [Skill](skills/su-usd-pipeline/SKILL.md) 查看并补齐计划，然后准备任务文件，执行 `run`。模板原样执行不能生成完整交付。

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

metadata 保留原 `products/materials` 2.3.0 字段；语义文件使用 `objects/rooms`。桥文件关联身份、房间与模型路径，最终 USDZ 和桥文件的 SHA256 写入语义输入。场景编号、照明、相机和新增物品依据评审规范另行审阅；不得把未实现或未实测能力写成已通过。

## 验证与边界

```powershell
python -m pytest -q
```

设置 `SKETCHUP_SDK_DIR` 后运行真实 SDK 测试，否则该专项跳过。合成 USD 测试覆盖文字清理、交互保护、共面修复、减面、交付字段、计划约束与篡改检查。

当前核心处理静态、米制、Z-up 的显式三角网格。多层顶盖、混合网格字形、地面归属不明、导入遗漏和视觉覆盖不足须继续审阅。目标仿真器中的导航、抓取和关节能力必须单独实测；文件验证不代替功能验收。

[操作说明](docs/usage.md) · [场景处理原则](docs/pipeline-plan.md) · [交付契约](schemas/delivery-contract.md) · [验证记录](docs/validation.md)
