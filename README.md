# SU to USD Agent

面向 SketchUp（`.skp`）到 OpenUSD（`.usd` / `.usda` / `.usdc`）转换与场景简化的 pipeline agent。

## 项目目标

- 将 SketchUp 模型转换为 USD 场景。
- 支持可配置的场景简化，降低几何复杂度并整理场景结构。
- 自动编排转换、简化与结果检查，记录处理结果。

## 计划流程

读取模型 → 转换为 USD → 场景简化 → 验证与输出

具体转换工具、简化策略和执行顺序将在后续实现阶段确定。

## 当前状态

项目初始化，尚未实现转换或场景简化功能。

## 模型配置

计划使用兼容 OpenAI API 的模型服务：

| 配置项 | 值 |
| --- | --- |
| `OPENAI_BASE_URL` | `https://node-hk.sssaiapi.com/api/v1` |
| `OPENAI_MODEL` | `gpt-6-astra` |
| `OPENAI_API_KEY` | 在本地 `.env` 中填写 |

`gpt-6-astra` 是服务模型列表返回的准确标识，对应本项目所选模型。

首次配置时，复制 `.env.example` 为 `.env`，将 `OPENAI_API_KEY` 替换为自己的密钥。已有 `.env` 时直接编辑，避免覆盖本地配置。`.env` 已被 Git 忽略；不要将真实密钥写入模板或提交到公开仓库。

目前仅提供配置约定，尚未实现自动读取 `.env` 的 agent 程序。

## 本地数据

建议将输入模型存放在 `data/`，生成结果存放在 `outputs/`。这两个目录以及常见模型文件、缓存和本地凭据均默认忽略，不提交到仓库。
