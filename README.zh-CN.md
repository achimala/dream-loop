[English](README.md) | 简体中文

# dream-loop

作者 [@anshuc](https://x.com/anshuc)。

这是一个 agent 技能（skill），它通过构建闭环来打造出视觉效果惊艳的游戏、应用或场景：

1. AI 使用图像生成“梦想”出一张高质量的目标截图
2. AI 以这个目标为参照进行构建
3. 另一个独立的 AI 评审将实时截图与目标进行对比并给出反馈
4. AI 循环回到第 2 步，直到评审满意为止
5. 可选：AI 循环回到第 1 步，根据当前状态梦想出更好的目标。

## 安装

`npx skills add achimala/dream-loop`，或者克隆到你的 agent 技能目录，或者把链接粘贴给 agent，让它自己想办法。

## 前置条件

你需要一个具备以下能力的 AI agent：

- 可以访问图像生成，无论是内置的（例如 Codex、Grok）还是通过 API（例如给它一个 Gemini API key）
- 视觉输入
- 子 agent（可选，但强烈推荐）

如果你想自定义 3D 建模，请安装 Blender。首选 Blender MCP 或脚本接口，而不是计算机操作（computer use）；前者效果更好。

目前只在 Codex 中使用 GPT-6 Astra 测试过。其他强大的模型（例如 Claude Fable 5.1）应该也能用。

## 示例

提示词：
> 给我做一个图形 demo：等距视角相机，带点体素感的艺术风格，配上逼真的阴影和反光的湿润地面，场景中有一个角色。奇幻设定（想想 Elden Ring、Diablo）。浏览器里用 Three.js，>60fps。不要下载素材。时间限制 1 小时。操作：点击移动角色，相机缓慢跟随；拖动旋转相机；滚轮缩放。暂时不需要玩法。世界要有生机：运动、动画、细微的环境行为。玩家周围的区域看起来要开阔，但只允许在有限空间内移动。不用跟我确认美术，也不用提问，直接开干！

Codex 中高强度模式下的 GPT-6 Astra：

![Vesper demo：一个等距视角的奇幻场景](assets/vesper-preview.gif)

[试试在线演示](https://dream-loop-demo.anshu.dev)

## 贡献

我很乐意听到反馈、看到成果，也接受对该技能的修改。

如果你要开 PR，请提供由该技能生成的示例成果，以确保改动不会造成性能回退。
