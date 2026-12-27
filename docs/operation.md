# 安装、文案与运行数据

## 安装

通过 AstrBot WebUI 上传安装包，或将完整插件目录放入 `data/plugins/`，在 WebUI 安装依赖后启用。手动安装时，`main.py`、`metadata.yaml`、`_conf_schema.json` 和 `requirements.txt` 应在同一层。保留 `core/`、`sources/`、`templates/`、`assets/`、`pages/` 和 `.astrbot-plugin/`，不要只复制入口脚本。

要求：

- AstrBot `>=4.26.8`
- Python 3.10 或更高版本
- 能访问配置的数据源和 T2I 渲染服务的网络

如需 B站视频动态附带发送视频文件，另安装并启用 [astrbot_plugin_parser](https://github.com/Zhalslar/astrbot_plugin_parser)，并在其 B站解析器中配置清晰度、编码、Cookie、时长限制和缓存。

插件调用 AstrBot 的 `html_render` 生成自定义 HTML 图片。在 AstrBot 4.30.5 中，这条路径通过网络渲染，使用默认配置的 `t2i_endpoint` 或宿主服务池；切换普通文转图的本地策略不会让自定义 HTML 离线渲染。远程排队、网络和长图尺寸都会影响首次渲染。可部署 [AstrBot T2I Service](https://github.com/AstrBotDevs/astrbot-t2i-service)。截图预算之外另留 10 秒给传输，超时后请求取消；普通日报可按规则回退同日图片，强制重新渲染不会用旧图冒充成功。

## 消息文案

默认风格为“罗德岛轻度猫娘”，还可选“极简正式”或“自定义消息模板”。状态查询、管理员告警和日志保持正式表述。

图片开始渲染提示也遵循这三套文案风格；在自定义消息模板中可编辑“图片开始渲染”，用于公招、帮助、未复刻排行、历史日程、订阅帮助和 B 站动态等图片指令。

自定义模板中，留空或填写 `@catgirl` 使用轻度猫娘文案，填写 `@plain` 使用极简正式文案，其他文本按原样使用。支持变量：

```text
{name} {birthday} {details} {candidates} {names}
{count} {max} {user} {time} {end_time} {error} {index} {sent} {failed} {tags}
```

## 运行数据

运行数据位于：

```text
data/plugin_data/astrbot_plugin_ark_calendar/
```

其中包括数据快照、网络图片资源、最终日报和帮助图缓存、告警状态、生日祝贺状态与订阅记录。运行数据与插件源码分开存放，但升级后可能自动迁移旧记录。不要把运行数据、账号偏好或插件配置打进安装包。

主要缓存文件：

| 文件 | 内容 |
|---|---|
| `cache/last_known_good_snapshot.json` | 最近一次完整快照，数据源刷新失败时用于回退。 |
| `cache/character_summary.json` | 角色摘要（名称、星级、职业、位置、词缀），卡池时间轴与公招计算共用，24 小时后或出现未收录干员时重新获取。 |
| `cache/bilibili_dynamic_state.json` | B站动态历史基线、各目标投递状态和待发动态的首次发现时间；重连或重载时据此去重并限制失败重试的有效期。 |
| `cache/bilibili_gacha_banners.json` | 启用卡池公告图补全后保存的公告来源、寻访类型、起止时间与裁剪参数。 |
| `cache/gacha_pools.json` | 最近一次成功获取的卡池数据。实时获取抛错时，只保留与本次时间窗相交或相接、可解析且缓存年龄不超过 24 小时的条目。 |
| `cache/calendar_changes.json`、`cache/report_delivery.json` | 卡池变更、活动商店截止时间、日报和周报投递记录及待处理任务。 |
| `cache/birthday_greeting_state.json`、`cache/notification_state.json` | 生日祝贺与告警状态。删除可能导致重复提醒。 |
| `render/` | 最终日报图、帮助图和字体子集缓存。 |
| `assets/` | 网络图片及其缩放结果。 |
| `bilibili_gacha_banners/` | 裁剪后的官方卡池公告图，最多保留 32 条记录；后续轮询会清理已结束卡池的记录和图片。 |
| `subscriptions/` | `subscriptions.json` 保存分阶段提醒，`operator_watches.json` 和 `shop_watches.json` 分别保存蹲池和进店记录。 |

从 v1.2.2 及更早版本升级后，`cache/snapshot.json` 与 `cache/snapshot-degraded.json` 不再写入。若尚无新版完整快照，启动时仍会尝试读取旧版 `cache/snapshot.json`。

数据源请求启用 gzip/deflate 压缩传输；单个响应上限 32 MB 按解压后的大小计算。

B站卡池公告图补全默认关闭，需要同时启用 B站定时推送并配置目标 SID。图片只用于补全已有卡池日程；正文缺少完整起止时间、包含多组时间或无法匹配对应卡池的公告会跳过。原数据源图片可用时优先使用原图，具体开关和裁剪规则见[配置与定时任务](configuration.md#b站动态推送)。

## 升级到 v2.1.0

要求 AstrBot ≥ 4.26.8。原有订阅可保留。调用方不再能用 `confirmed=true` 直接修改订阅；请引导用户在原会话中于 2 分钟内点击按钮或发送 `/方舟确认 <确认码>`。

从 v2.0.0 升级时沿用下方备份和恢复步骤。

## 升级到 v2.0.0

1. 确认 AstrBot ≥ 4.26.8。旧版若报配置不支持 `dict`，先升级 AstrBot。备份 `data/plugins/astrbot_plugin_ark_calendar/`、`data/config/astrbot_plugin_ark_calendar_config.json` 和整个 `data/plugin_data/astrbot_plugin_ark_calendar/`。备份放在插件扫描目录之外。
2. 从 1.x 升级时请使用完整版本并核对依赖（包括 `lxml>=4.9`）。保留原目录名，不要把新旧两份入口并列安装。重载可能同步配置、预热帮助图、建立 B 站动态基线并恢复定时任务。共享机器人上先确认允许恢复自动任务，再启用。
3. 使用完整 SID（平台、消息类型、会话三段）的订阅可沿用。管理页和 AI 订阅查询、变更预览只在内存中解析旧记录，不回写迁移。常规订阅操作和调度仍会补齐缺失的提醒时刻。裸会话号无法反推平台，原记录保留在订阅文件中，不参与投递；请核对备份并在原会话重新订阅。不要通过清空 `cache/` 或 `subscriptions/` 解决显示问题。
4. 订阅、蹲池、进店、生日祝贺和动态投递等状态写入前会保留上一份非空有效文件 `.bak`。读取失败时暂停相关操作，避免把原内容覆盖为空。先排查文件权限和磁盘空间，修复后自动任务可继续重试。如果文件损坏，停用插件并备份当前目录，确认同名 `.bak` 内容正确后复制回原文件，再启用插件。恢复较旧记录有可能再次投递部分消息。

## 日程与缓存排查

| 现象 | 先检查什么 |
|---|---|
| 找不到管理页，或直接打开 HTML 提示从面板进入 | 确认已加载目标插件，入口为 `pages/calendar/index.html`，同目录脚本和样式齐全。通过已登录的 AstrBot 管理面板打开，不能直接双击 HTML。 |
| 卡池在日报和管理页中显示不同 | 「行动日程」每屏 14 天，切换日期并选择「寻访」，点击条目核对北京时间。日报默认从昨天零点起展示 28 天，另受栏目及未公布卡池开关影响。页面翻页只改变可见范围，不会补抓其他日期。 |
| 时间轴有记录，但不能再订阅 | 时间轴保留部分已结束记录；新订阅只匹配尚未结束的项目。卡池到达截止时刻即停止提醒。归航寻访按账号触发，不列入全服时间轴。 |
| 快照可用，图片却显示「待刷新」 | 数据快照默认复用 120 分钟，日报图片默认最多 30 分钟，且不超过快照缓存时长。两者跨北京时间零点失效。模板、配置或内容变化也会使旧图不匹配。渲染失败时，普通预览可回退至当天的旧图（默认最多 12 小时），请核对图片时间。 |
| 订阅时间和最新卡池日期不同 | 「订阅」显示已保存的提醒，失败重试优先显示下次尝试时间。数据源改期不会自动改写原提醒；要跟随新日期，请重新订阅相应阶段。 |

**区分查看和刷新。**「读取状态」展示已有数据；「预览日历」「重新渲染」「导出 ICS」只用当前有效快照，或使用同日、同配置且未超过回退上限的完整快照并标明回退。没有可用快照时返回 503，不会暗中刷新。预览未命中或重新渲染可能调用 T2I 并写入字体和图片缓存；仅核对数据时选「读取状态」或「导出 ICS」。

**可能发消息的入口。**「刷新数据」及聊天中的 `/方舟日历状态` 可能获取新快照，继而检查蹲池、进店和卡池变更。「推送 → 重试」确认后会尝试真实投递。页面只读操作不会暂停原本就会运行的定时任务。

需要保证不改动运行数据、不触发推送时，使用[开发仓库离线验证](../README.md#本地验证与发布)。排障截图请遮挡用户 ID、完整 SID 和目标列表。若需回滚，先停用插件，恢复原代码和配套配置；运行数据只在核对迁移及投递差异后恢复，避免重复发送。

## 数据来源

- [PRTS Wiki](https://prts.wiki)：首页今日信息、活动详情、卡池表格、干员资料与图片。
- [anything-ics](https://github.com/SmallZombie/anything-ics)：活动时间与干员生日。
- [Torappu / Arknights Asset Storage](https://torappu.prts.wiki/gamedata/latest/excel/gacha_table.json)：最新卡池开关时间、规则类型、卡池 ID 和公开招募名单；角色表用于 UP 干员名称与公招词条。
- 卡池元数据回退源（可选）：在 `data_sources.gacha_data_url` 填写兼容 ArknightsGachaData `pool_info.json` 的镜像，可补充正式名称并作为时间轴回退源；留空不请求。原 `s-yh-china/ArknightsGachaData` 仓库已返回 404，已保存的旧默认地址会自动停用。未配置镜像时，PRTS 提供的常驻标准寻访和中坚轮换数字期号会结合 Torappu 类型还原为“常驻标准寻访-第196期”“中坚寻访-第76期”；Torappu 失败仍会正常告警并尝试现有缓存回退。
- [PRTS Gacha Server Data](https://weedy.prts.wiki/)：补全普通四至六星及特殊加权 UP 信息。
