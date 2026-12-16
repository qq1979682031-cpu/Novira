# 星芽 · Novira

始于人设，生于相处。

让每一次相处，都成为她成长的一部分。

星芽是一套以「理解」为核心的 AI 陪伴与成长系统。让角色在拥有独立人格的基础上，理解对话背后的情绪、意图与情境，记住相处中的点滴，在一次次交流中逐渐了解你，形成属于你们的相处方式。

她拥有自己的情绪、精力、作息与生活节奏，会主动联系、表达想法、记录日记、学习新事物，也会记得你们之间的愿望与约定。支持长期记忆、语义回忆、相处学习、跨场景理解、语音、绘画、表情互动及可视化管理。

从初次相识，到逐渐熟悉，让陪伴拥有时间的痕迹。

支持 AstrBot 4.29.x / 4.30.x，通过 aiocqhttp（QQ）接入。

## 功能

- **记忆**：从对话中筛选、保存、检索记忆；可查看来源、证据和遗忘进度。新角色刚开始没有历史，部分项目要聊过之后才会出现。
- **情绪与精力**：根据事件更新情绪；结合作息与体力决定回复长度、主动联系和睡眠。
- **相处**：称呼、底线、愿望、约定、关系状态和用户画像都可以在面板里查看和调整。
- **回复**：结合人设卡、当前对话、记忆、情绪和场景规则组织回复；不写死名字与称呼，名字从人设卡读取。
- **群聊**：支持只响应被提及、被问、智能判断、理解后决定四种模式；理解后决定会读取本群近期完整对话（包括她自己的发言），可回应、主动加入或旁听，不同群聊的记录分开保存。
- **日记**：插件内部后台任务每天到点自动写，也可在面板里手动写一篇；两者独立，不互相覆盖。
- **画室**：可选功能，需要自行准备兼容绘图服务的接口与 Key；不配也不影响其他功能。
- **语音**：可选功能，需要自行准备兼容的语音服务；失败时会如实说明，不假装已发送。
- **QQ 互动（能力层）**：空间、签名、戳一戳等，按账号与平台支持情况启用，单个能力失败不影响聊天。
- **面板**：内嵌在 AstrBot 后台，也可单独访问；支持记忆星图、情绪、精力、日记、画室、表情库、自检、注入追踪、备份等页面。

## 安装与初次使用

1. 准备 AstrBot 4.29.x 或 4.30.x，配置聊天模型和 QQ 连接（aiocqhttp）。
2. 把本插件目录放到 AstrBot 的 `data/plugins/` 下（目录名例如 `novira`）。确认 `data/plugins/<目录名>/metadata.yaml` 直接存在，避免多套一层目录。
3. 在 AstrBot 中加载并启用「星芽 · Novira」。在插件配置里分别填写本人 QQ 和机器人 QQ，保存后确认账号无误。
4. 打开星芽面板，在「设置 → 人格」选择或完成人设。进入「设置 → 自检」检查运行状态。
5. 按需配置主动联系、语音、绘图、语义检索等可选功能；涉及外部服务、模型、账号和密钥时需要另行准备。已有同类插件时，在功能设置中确认各项功能由谁负责。

## 文档

- [插件市场简介](https://github.com/qq1979682031-cpu/Novira/blob/main/docs/market-description.md)
- [使用界面](https://github.com/qq1979682031-cpu/Novira/blob/main/docs/zh/ui.md)（[English](https://github.com/qq1979682031-cpu/Novira/blob/main/docs/en/ui.md)）
- [更新日志](https://github.com/qq1979682031-cpu/Novira/blob/main/CHANGELOG.md)
- [模块说明](https://github.com/qq1979682031-cpu/Novira/blob/main/DESIGN.md)
- [主动联系](https://github.com/qq1979682031-cpu/Novira/blob/main/proactive/README.md)
- [QQ 互动](https://github.com/qq1979682031-cpu/Novira/blob/main/abilities/README.md)
- [组件来源与许可](https://github.com/qq1979682031-cpu/Novira/blob/main/THIRD_PARTY_NOTICES.md)

![星芽面板概览](https://raw.githubusercontent.com/qq1979682031-cpu/Novira/main/docs/assets/ui-overview-layout.png)

## 数据与升级

全新安装默认使用 `data/plugin_data/<插件目录名>/` 保存数据。已有安装可在自检中核对实际数据库位置。专用数据目录、路径覆盖和已有部署可能改变位置。

升级前备份实际数据目录、插件目录以及 AstrBot 中的插件配置。停用插件后按原目录覆盖程序文件，保留已有本机配置和状态文件，再加载并自检。不要把运行过的目录发给他人，里面可能有账号、消息记录和服务凭据。

## 从源码安装

```bash
git clone https://github.com/qq1979682031-cpu/Novira.git AstrBot/data/plugins/novira
```

或下载仓库压缩包，解压后把插件目录放到 AstrBot 的 `data/plugins/` 下，之后按上面的「安装与初次使用」加载即可。

## 遇到问题

遇到兼容错误、依赖报错，或使用中有疑问，可以加 QQ：**1979682031**（备注来意；最好附上 AstrBot 版本、报错日志和复现步骤），也可以加群：**1087886032**（AstrBot [星芽·Novira]）。

## 许可

本项目以 MIT 许可发布，全文见 [`LICENSE`](https://github.com/qq1979682031-cpu/Novira/blob/main/LICENSE)。

第三方来源：

- 部分代码思路与交互设计灵感来源于 **从绫 · astrbot_plugin_congling**（作者：望山、洛水，[项目地址](https://github.com/LUOSHUI319/astrbot_plugin_congling)）。
- 记忆星图的视觉与交互基于 **拾光 · 记忆星图**（[Ningning600/shiguang](https://github.com/Ningning600/shiguang)）改编，MIT 许可，Copyright (c) 2026 拾光。许可全文见 `LICENSES/shiguang-MIT.txt`。
- 界面中使用了 **Three.js**，MIT 许可，版权见 `LICENSES/three-MIT.txt`。

作者：李予一
