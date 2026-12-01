<p align="center"><img src="logo.png" width="96" alt="AGY Pulse logo"></p>

<h1 align="center">AGY Pulse · Antigravity 重置脉搏</h1>

<p align="center">用仿 agyresets.com 暖黄粗描边卡片，在群聊第一时间追踪 Google Antigravity 公共额度重置、预定承诺与规则预警。</p>

<p align="center">AstrBot 插件 · v1.0.1 · MIT</p>

![三类通知卡片示例](assets/preview.png)

## 特性一览

- **三类事件独立追踪、独立去重**：已确认额度重置（`latest_reset`）、官方预定承诺（`scheduled_reset`）与规则观察预警（`active_watch`）各自维护独立开关与群游标，互不干扰。
- **仿原站波普卡片，纯文字兜底**：还原 [agyresets.com](https://agyresets.com/) 暖黄底纸、粗描边硬投影与三色 Hero 视觉风格；零外部字体/图床依赖，渲染超时或失败时自动回退完整文字并熔断冷却 60 秒。
- **防骚扰与容错机制**：新群首次订阅静默建立历史重置基线，不补发旧重置；分类开关关闭期间同步推进基线，重开不刷屏；仅在发送成功后落盘游标，失败下轮自动重试。
- **可选英文推文翻译**：默认零延迟/零开销展示中文结构化标签 + 英文原帖；可选开启 `astrbot_llm`（复用 AstrBot 当前模型）或自定义 `openai_compatible` 接口翻译为简体中文，内置 24 小时缓存与超时静默回退。
- **管理员一键验卡**：`/agy 测试` 直接在目标群依次发送重置、预定、强预警三张示例通知卡，不请求上游、不动游标，方便核验实际收图效果。

## 安装

在 AstrBot 插件管理中选择 **从链接安装**，填写：

```text
https://github.com/Aperfish/astrbot_plugin_agy_pulse
```

也可以从本仓库 [Releases](https://github.com/Aperfish/astrbot_plugin_agy_pulse/releases) 下载 ZIP，通过 AstrBot 的 **从文件安装** 上传；或将本仓库放入 AstrBot 的 `data/plugins/astrbot_plugin_agy_pulse` 目录，安装 `requirements.txt` 依赖后启用 **AGY Pulse｜Antigravity 重置脉搏**。

图片输出直接使用 AstrBot 已配置的 **HTML 文转图服务**，无需额外图片插件。渲染环境需具备中文字体（推荐思源黑体 / Noto Sans CJK / 微软雅黑）；若渲染不可用，插件会自动降级为完整纯文字。

## 快速上手

1. 在插件配置中保留默认的白名单模式，填写目标群号（或由 AstrBot 管理员在目标群发送 `/agy 订阅`）。
2. 普通成员发送 `/agy` 查看当前最新重置、预定/预警信号与历史统计，或 `/agy 历史` 查看最近 5 条公告。
3. AstrBot 管理员在目标群发送 `/agy 测试`，检查三类示例通知卡片的实际出图与排版效果。
4. 按需调整三类通知开关、观察预警级别（`strong` / `elevated`）或开启可选翻译。

> 管理员指 **AstrBot 配置的管理员账号**，QQ 群管理员本身不自动获得管理权限。测试指令仅回复当前群，不会广播到其他群。

## 指令

| 指令 | 英文兼容 | 功能 | 权限 |
| --- | --- | --- | --- |
| `/agy` 或 `/agy 状态` | `/agy status` | 最新重置、预定/观察信号、历史节奏统计与本群通知状态 | 所有人 |
| `/agy 上次` | `/agy last` | 最近一次已确认重置的完整详情 | 所有人 |
| `/agy 历史` | `/agy history` | 拉取并展示最近 5 条公共重置记录 | 所有人 |
| `/agy 预警` 或 `/agy 预告` | `/agy watch` | 查看当前团队承诺、观察规则、历史记录与间隔统计 | 所有人 |
| `/agy 订阅` / `/agy 取消` | `/agy subscribe` / `unsubscribe` | 在当前名单模式下开启或关闭本群主动通知 | AstrBot 管理员，群聊 |
| `/agy 测试` / `/agy 测试 全部` | `/agy test [all]` | 依次发送重置、预定、强预警三张示例通知卡 | AstrBot 管理员，群聊 |
| `/agy 测试 重置\|预定\|预告` | `/agy test reset\|scheduled\|watch` | 单独测试指定类型的示例通知卡 | AstrBot 管理员，群聊 |
| `/agy 帮助` | `/agy help` | 查看指令说明 | 所有人 |

主命令别名：`agy重置`、`antigravity`。支持带唤醒词前缀的群聊触发方式。

## 配置说明

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 主动轮询与群通知总开关；关闭不影响查询和管理员测试 |
| `notify_reset` | `true` | 通知：已确认的公共额度重置 |
| `notify_scheduled` | `true` | 通知：官方已宣布、待执行的预定重置承诺 |
| `notify_watch` | `true` | 通知：规则观察预警信号 |
| `watch_min_level` | `strong` | 最低触发观察级别：`strong`（强预警）或 `elevated`（升温观察） |
| `send_source_links` | `true` | 附带 X 原帖及相关转述链接（数据站署名与链接始终保留） |
| `query_output` | `image` | 查询输出格式：`image` / `text` |
| `notification_output` | `image` | 主动通知输出格式：`image` / `text` |
| `translation_mode` | `off` | 推文与说明翻译：`off` / `astrbot_llm` / `openai_compatible` |
| `translate_api_base` | 空 | `openai_compatible` 模式的接口基址（含 `/v1`）或完整 `/chat/completions` URL |
| `translate_api_key` | 空 | 兼容接口 API Key（无鉴权接口可留空） |
| `translate_model` | 空 | 兼容接口模型名 |
| `translate_timeout` | `8` | 翻译超时秒数；超时或异常时静默回退原文，不阻塞通知 |
| `show_original_with_translation` | `true` | 翻译成功时在译文下方同时附带英文原文对照 |
| `group_mode` | `whitelist` | 群名单模式：`whitelist`（白名单）或 `blacklist`（黑名单） |
| `group_ids` | `[]` | 纯群号（如 `123456789`）或完整群会话（`platform_id:GroupMessage:123456789`） |
| `poll_interval` | `120` | 轮询间隔（秒），最低 60 秒；无有效通知目标时不请求上游 |
| `utc_offset` | `8` | 显示时区 UTC 偏移小时数，支持小数，范围 `-12` 到 `+14` |
| `proxy` | 空 | 显式 HTTP 代理；留空时遵循系统代理环境变量 |

## 如何理解通知与缓存

| 通知类型 | 卡片主色调 | 含义说明 |
| --- | --- | --- |
| **已确认重置** | 暖白 / 亮黄 | 上游已收录团队宣布的公共额度重置；个人到账仍以 Antigravity 客户端为准 |
| **预定重置承诺** | 天蓝 | 团队已宣布将进行重置但尚未最终执行确认 |
| **强预警 / 升温观察** | 粉红 / 暖黄 | 上游基于规则生成的启发式观察信号，**不是概率预测**（上游概率字段恒为空） |

- **数据新鲜度保护**：上游快照超过 30 分钟或时间戳超前超过 5 分钟时，仅用于手动查询并醒目标注，**绝不触发主动群推送**。
- **查询旧缓存降级**：上游临时网络波动或限流时，查询指令可回退展示内存中的旧缓存并附带告警条；主动推送始终严格要求新鲜数据。
- **群发现与适配器**：OneBot（`aiocqhttp`）自动调用 `get_group_list` 发现群列表，其他平台收到群消息后自动登记完整会话。主动群推需要适配器支持 AstrBot 主动发送接口（QQ 官方 API 机器人不支持主动群推）。

## 开发与测试

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python scripts/render_preview.py
```

测试套件包含 130 项单元测试，覆盖 API 契约校验与前向兼容、三类事件游标状态机、群黑白名单与 OneBot 发现、HTML 转义与渲染熔断降级、三种翻译模式以及全部指令分支。

## 来源与许可

交互设计与分类通知思路受 [Eason4869/astrbot_plugin_codex_pulse](https://github.com/Eason4869/astrbot_plugin_codex_pulse)（及其上游 [Koishi0425/astrbot_plugin_codex_reset](https://github.com/Koishi0425/astrbot_plugin_codex_reset)）启发；本项目全部代码、卡片模板与图标均为从零独立编写，未复用上述项目的源码或资源，采用 [MIT License](LICENSE) 开源。由 [Aperfish](https://github.com/Aperfish) 维护，与 Google 及 agyresets.com 无隶属关系。

数据来自免费公开 API [agyresets.com](https://agyresets.com/)，卡片视觉风格参考原站设计语言；无需账号或 API Key，无法读取个人额度。项目的脉搏 Logo（[assets/pulse.svg](assets/pulse.svg)）及卡片内嵌图标均为原创 SVG，不依赖外部图标包或字体。
