# 安装、文案与运行数据

## 安装

将插件目录放入 AstrBot 的 `data/plugins/`，在 WebUI 安装依赖后启用。

要求：

- AstrBot `>=4.26.8`
- Python 3.10 或更高版本
- 能访问配置的数据源和 T2I 渲染服务的网络

如需 B站视频动态附带发送视频文件，另安装并启用 [astrbot_plugin_parser](https://github.com/Zhalslar/astrbot_plugin_parser)，并在其 B站解析器中配置清晰度、编码、Cookie、时长限制和缓存。

插件使用 AstrBot 系统配置中的 `t2i_strategy` 和 `t2i_endpoint` 生成 HTML 图片。远程 T2I 的网络延迟、排队和长图尺寸都会影响首次渲染耗时。需要减少远程延迟时，可部署 [AstrBot T2I Service](https://github.com/AstrBotDevs/astrbot-t2i-service)。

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

其中包括数据快照、网络图片资源、最终日报和帮助图缓存、告警状态、生日祝贺状态与订阅记录。AI 工具只读取并裁剪其中的结构化 JSON，不会把图片或内部会话字段传入模型。插件升级不会覆盖这些数据。

主要缓存文件：

| 文件 | 内容 |
|---|---|
| `cache/last_known_good_snapshot.json` | 最近一次完整快照，数据源刷新失败时用于回退。 |
| `cache/character_summary.json` | 角色摘要（名称、星级、职业、位置、词缀），卡池时间轴与公招计算共用，24 小时后或出现未收录干员时重新获取。 |
| `cache/bilibili_dynamic_state.json` | B站动态历史基线、各目标投递状态和待发动态的首次发现时间；重连或重载时据此去重并限制失败重试的有效期。 |
| `cache/bilibili_gacha_banners.json` | 启用卡池公告图补全后保存的公告来源、寻访类型、起止时间与裁剪参数。 |
| `cache/*.json` 其余文件 | 各数据源的原始数据缓存，实时请求失败时兜底。 |
| `render/` | 最终日报图、帮助图和字体子集缓存。 |
| `assets/` | 网络图片及其缩放结果。 |
| `bilibili_gacha_banners/` | 裁剪后的官方卡池公告图，最多保留 32 条记录；后续轮询会清理已结束卡池的记录和图片。 |
| `subscriptions/` | 活动订阅与干员蹲池记录。 |

从 v1.2.2 及更早版本升级后，`cache/snapshot.json` 与 `cache/snapshot-degraded.json` 不再写入，可手动删除。

数据源请求启用 gzip/deflate 压缩传输；单个响应上限 32 MB 按解压后的大小计算。

B站卡池公告图补全默认关闭，需要同时启用 B站定时推送并配置目标 SID。图片只用于补全已有卡池日程；正文缺少完整起止时间、包含多组时间或无法匹配对应卡池的公告会跳过。原数据源图片可用时优先使用原图，具体开关和裁剪规则见[配置与定时任务](configuration.md#b站动态推送)。

## 升级到 v2.0.0

1. 确认 AstrBot ≥ 4.26.8。旧版若报配置不支持 `dict`，先升级 AstrBot，再重新加载插件。升级前备份插件配置和整个插件数据目录。
2. 保留原目录。旧版已使用完整 SID 的订阅无需重建，新版可读取原有提醒时刻；旧版缓存快照会在下次成功刷新后重建。首次重载后可执行 `/方舟日历刷新`，再查看 `/方舟日历状态` 与 `/方舟订阅列表`。周报默认关闭，主题默认为罗德岛。
3. `subscriptions/shop_watches.json` 存放进店提醒，`cache/calendar_changes.json` 保存变更、活动商店截止时间和待重试变更，`cache/report_delivery.json` 保存最近 200 条日报与周报投递尝试及待重试会话，`cache/official_posts.json` 保存近期公告匹配所需的正文和链接。请勿把整个 `cache` 目录当作可随意清除的临时文件。
4. 订阅、蹲池、进店、生日祝贺和动态投递等状态写入前会保留上一份非空有效文件 `.bak`。读取失败时暂停相关操作，避免把原内容覆盖为空。先排查文件权限和磁盘空间，修复后自动任务可继续重试。如果文件损坏，停用插件并备份当前目录，确认同名 `.bak` 内容正确后复制回原文件，再启用插件。恢复较旧记录有可能再次投递部分消息。

## 数据来源

- [PRTS Wiki](https://prts.wiki)：首页今日信息、活动详情、卡池表格、干员资料与图片。
- [anything-ics](https://github.com/SmallZombie/anything-ics)：活动时间与干员生日。
- [Torappu / Arknights Asset Storage](https://torappu.prts.wiki/gamedata/latest/excel/gacha_table.json)：最新卡池开关时间、规则类型、卡池 ID 和公开招募名单；角色表用于 UP 干员名称与公招词条。
- 卡池元数据回退源（可选）：在 `data_sources.gacha_data_url` 填写兼容 ArknightsGachaData `pool_info.json` 的镜像，可补充正式名称并作为时间轴回退源；留空不请求。原 `s-yh-china/ArknightsGachaData` 仓库已返回 404，已保存的旧默认地址会自动停用。未配置镜像时，PRTS 提供的常驻标准寻访和中坚轮换数字期号会结合 Torappu 类型还原为“常驻标准寻访-第196期”“中坚寻访-第76期”；Torappu 失败仍会正常告警并尝试现有缓存回退。
- [PRTS Gacha Server Data](https://weedy.prts.wiki/)：补全普通四至六星及特殊加权 UP 信息。
