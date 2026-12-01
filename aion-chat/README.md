# AionsHome · AI 伴侣小家

AionsHome 是一个运行在自己电脑上的 AI 伴侣小家。你可以和两位伴侣分别私聊，也可以三个人一起生活。比如在群里说“冰箱里还有番茄和两个鸡蛋”，让两位各提一份晚餐；饭后接着读昨天那一章，看他们各自留的批注，再点开一位专门为这本书写的小曲。

每位伴侣有自己的名字、人设、声音、记忆和闲暇安排。小家由一台 Windows 电脑提供服务，电脑浏览器、手机浏览器和 Android App 共用聊天记录。聊天、记忆和作品主要保存在服务电脑上，使用云端模型、语音或生图时，相应内容会发送给所选服务商。

## 第一次启动

1. 将完整项目解压到纯英文路径。安装 64 位 Python 3.11，勾选 `Add Python to PATH`。
2. 双击项目根目录的 `一键安装环境.bat`。脚本会创建虚拟环境，优先使用 `vendor/` 里的依赖包，缺包时再联网安装。
3. 双击同一目录的 `一键启动.bat`，在电脑上打开 `http://localhost:8080`。手机连同一 Wi-Fi，将地址中的 `localhost` 换成电脑的局域网 IPv4 地址（可用 `ipconfig` 查看）。
4. 在首页「设置」填入自己的 Gemini 或硅基流动 API Key，或添加一条 OpenAI 兼容线路。回到「聊天」选择对应模型，发出第一条消息。已经配置好本机 Codex CLI 或 Antigravity CLI 的用户也可使用对应线路。

称呼和人设从「世界书」开始，第二位伴侣在「聊天室」配置。「工具与能力」里可以为角色开启想用的功能。[完整部署教程](../给朋友的部署教程.md)

### 试用 AGY ACP

官方 AGY 目录里可用的 Gemini 4 Argon、Hydrogen、Neon、Carbon，也可以在聊天里选择对应的 `AGY ACP · 实验` 线路。默认模型不变。实验线路沿用 AGY 的推理档位和「AGY 会话缓存复用」开关；有返回思考片段时，回完可点 💭 查看。图片由所选模型直接看，可在下一条消息追问；语音消息只把转写交给模型，不传原声。视频仍请用原线路。

ACP 最多保留 4 个热会话，空闲满 30 分钟后下次不再复用。想对比速度时，两条线路选同样的思考档，各试一次新窗口和几轮续聊。在系统日志的运行环境里，可用 `session_reuse` 确认 ACP 是否复用，`acp_first_text_ms` 是 ACP 等到首段正文的耗时，并非整条回复时间。

### 试用 Kiro ACP

Windows 11 上先安装 [Kiro CLI 原生版](https://kiro.dev/docs/cli/)，不需要安装 Kiro IDE。打开新的 PowerShell，在小家的独立 Kiro 目录下手动登录：

```powershell
$env:KIRO_HOME = Join-Path $env:LOCALAPPDATA 'AionsHome\Kiro'
kiro-cli login
```

然后在聊天模型列表选择 `Kiro ACP · Claude Opus 5.5` 或 `Kiro ACP · Kimi K3`，首次先试普通文字。推理强度沿用聊天设置：Opus 按所选档位运行；Kimi 只有低、高、最大三档，因此低仍是低、中和高都用高、超高用最大。系统日志会记录 Kiro 确认的模型和实际强度。账号不支持该模型或 Kiro 未确认档位时，不会发送聊天内容，也不会改用别的模型。

小家只在空工作区启动无工具的聊天模式，不给 Kiro 开放仓库、命令、MCP 或本地附件读取。此线路每次重建 Kiro 会话，不复用 AGY 的热会话；Kiro 自己的登录和会话记录保存在专用目录，选用此线路时聊天上下文会交给 Kiro 处理。

## 小家里有什么

| 想做什么 | 从这里读 |
| --- | --- |
| 双击头像拍拍、星标和点评回复、指定群聊发言、接悄悄话，或查过去的一句原话 | [聊天窗口操作](docs/chat-memory.md#聊天窗口里可以点哪里) · [群聊、陪伴与记忆](docs/chat-memory.md#群聊里谁来说话) |
| 记冰箱食材、逐餐选菜单、发朋友圈、收礼物、许愿，翻看伴侣的小旅行 | [小厨房与家庭生活](docs/daily-life.md) |
| 共读 EPUB、听批注、合写和导出小说、去约会、学英语、生成图片、点歌或作曲 | [阅读、小说与创作](docs/reading-creation.md) |
| 约台球、斗地主、吹牛骰子、打德州、猜拳、跑团，或者走进自己的心树说说话 | [娱乐室与小游戏](docs/games.md) |
| 用手机本地语音、悬浮聊天、桌宠与壁纸，连接摄像头、定位、手环或智能家居 | [手机、电脑与家里的设备](docs/devices.md) |
| 接微信或 QQ 群，邀请朋友的 AI 来串门、在留言板聊天、逛小红书和淘宝，或使用维修室 | [外部平台、会客室与维修室](docs/integrations.md) |

## 查代码与旧记录

核心服务使用 Python、FastAPI 和 SQLite。浏览器与 Android WebView 共用前端页面，通过 WebSocket 同步消息。要定位某个功能，先读上表对应的说明；要找页面 URL、后端文件、模型配置或备份位置，见[服务结构与开发入口](docs/development.md)。

### 原 README 的详细记录

原长文里的流程图、接口样例和排错过程按主题保存在下面七篇。它们记录的是各功能当时的实现，当前用法见上方功能表。

- 想看“一句话怎样变成回复、语音和记忆”，从[聊天、记忆与媒体流程](docs/history/chat-media.md)读起。模型配置、目录树和提示词组装顺序在[系统结构与上下文](docs/history/architecture.md)。
- 想看“摄像头发现变化后，谁决定要不要提醒”，见[哨兵、日程与设备活动](docs/history/devices.md)。手机锁屏后收不到通知的排查过程在[Android 推送与多端排错](docs/history/android.md)。
- 共读批注、剧场、礼物、钱包、斗地主和好友串门的原始设计在[生活与娱乐](docs/history/life-play.md)。
- 按消息名查例子用[HTTP 接口、SSE 与 WebSocket 事件](docs/history/api.md)；要追某项行为何时改变，见[历次更新与修复](docs/history/changes.md)。
