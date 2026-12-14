# 星芽 · Novira

星芽为 AstrBot 里的角色保存记忆，结合对话、情绪和作息回应你。你可以查看一段记忆的来源、调整相处方式，也可以只启用需要的功能。

## 安装与初次使用

1. 准备 AstrBot 4.29.x 或 4.30.x，配置聊天模型和 QQ 连接（aiocqhttp）。本包仅含星芽插件。
2. 将压缩包中的 `novira` 放到 AstrBot 的 `data/plugins/` 下。确认 `data/plugins/novira/metadata.yaml` 直接存在，避免多套一层目录。
3. 在 AstrBot 中加载并启用「星芽 · Novira」。在插件配置里分别填写本人 QQ 和机器人 QQ，保存后确认账号无误。
4. 打开星芽面板，在「设置 → 人格」选择或完成人设。进入「设置 → 自检」检查运行状态。新角色刚开始没有聊天记录，部分项目需要交流后才能检测。
5. 需要时再配置主动联系、语音、绘图或语义检索。外部服务、模型、账号和密钥需另行准备。已有同类插件时，在功能设置中确认各项功能由谁负责。

## 数据与升级

全新安装默认使用 `data/plugin_data/novira/` 保存数据。已有安装可在自检中核对实际数据库位置。专用数据目录、路径覆盖和已有部署可能改变位置。

升级前备份实际数据目录、插件目录以及 AstrBot 中的插件配置。停用插件后按原目录覆盖程序文件，保留已有本机配置和状态文件，再加载并自检。不要把运行过的目录发给他人，里面可能有账号、消息记录和服务凭据。



---

## 许可

本项目以 MIT 许可发布，全文见 [`LICENSE`](LICENSE)。

第三方来源：

- 记忆星图的视觉与交互基于 **拾光 · 记忆星图**（[Ningning600/shiguang](https://github.com/Ningning600/shiguang)）改编，MIT 许可，Copyright (c) 2026 拾光。许可全文见 `LICENSES/shiguang-MIT.txt`。
- 界面中使用了 **Three.js**，MIT 许可，版权见 `LICENSES/three-MIT.txt`。

## 从源码安装

```bash
git clone https://github.com/qq1979682031-cpu/Novira.git AstrBot/data/plugins/novira
```

或下载仓库压缩包，解压后把 `novira` 目录放到 AstrBot 的 `data/plugins/` 下。
之后按上面的「安装与初次使用」加载即可。

作者：李予一
