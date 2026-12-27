# 罗德岛行动终端 `astrbot_plugin_ark_calendar`

[![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.26.8-00a8c6.svg)](https://github.com/AstrBotDevs/AstrBot)

[下载 v2.1.0 安装包](https://github.com/zhewang448/astrbot_plugin_ark_calendar/releases/download/v2.1.0/astrbot_plugin_ark_calendar-v2.1.0.zip) · [SHA-256 校验文件](https://github.com/zhewang448/astrbot_plugin_ark_calendar/releases/download/v2.1.0/astrbot_plugin_ark_calendar-v2.1.0.zip.sha256) · [版本说明](https://github.com/zhewang448/astrbot_plugin_ark_calendar/releases/tag/v2.1.0)

## 访问统计

<p align="center">
  <a href="https://count.getloli.com/"><img src="https://count.getloli.com/get/@:astrbot_plugin_ark_calendar?theme=rule34" alt="访问统计"></a>
</p>

明日方舟信息聚合与查询插件。插件聚合 PRTS、anything-ics 与 Torappu，生成罗德岛风格的活动、寻访和作战图片，并提供订阅、生日、B站动态和公开招募工具。

当前版本：`v2.1.0`。AI 调整订阅改为先预览、再由本人确认。管理页预览不再隐式刷新数据，批量重试复用同一轮准备的日报和周报。详见[更新日志](CHANGELOG.md)。

**升级前请确认 AstrBot ≥ 4.26.8。** 较早版本可能无法识别插件使用的字典配置。若安装或重载时出现 `dict` 类型错误，请先核对 AstrBot 版本，保留插件数据和配置。详见[升级与恢复](docs/operation.md#升级到-v210)。

## 文档导航

- [指令与交互](docs/commands.md)：普通指令、管理员指令、示例和 B站消息发送规则。
- [配置与定时任务](docs/configuration.md)：配置顺序、画质作用范围、自动任务、订阅和 B站推送。
- [AI 调用与结构化数据](docs/ai.md)：LLM Tool 配置、工具列表、运行数据裁剪和调用边界。
- [安装、文案与运行数据](docs/operation.md)：安装要求、消息风格、缓存目录和数据来源。
- [版本更新记录](CHANGELOG.md)

## 功能概览

- 今日作战信息、活动与寻访时间轴、卡池详情和干员生日；同步展示 PRTS 首页的凭证兑换、新增时装、新增模组、新增关卡和新增家具。
- 在 AstrBot 插件页打开「罗德岛行动终端」，查看时间轴、数据源、订阅、推送和缓存，编辑栏目、切换三套日历主题、预览图片或下载 ICS 导入个人日历。
- `/方舟临期` 列出未来 72 小时的截止时间，`/方舟周报` 汇总未来七天的日程。自动周报可独立启用，日报和周报按会话重试失败投递。
- 同一活动可设置多次提醒，例如 `/方舟订阅 活动名 开始时`、`/方舟订阅 活动名 结束前2小时`；只写时间保留原有前一天及配套商店提醒。
- 蹲池覆盖四至六星 UP 和特殊加权干员，另有自选范围、蹲进店、卡池变更与官方公告关联。关闭每日图片预缓存后仍会检查。
- 干员档案：汇总星级职业、生日、公招词条、复刻与黄票商店记录、当前与即将开放的 UP 卡池。
- 官方 B站动态查询与推送，支持文字、图片、视频动态和转发筛选；视频动态可选借助 [astrbot_plugin_parser](https://github.com/Zhalslar/astrbot_plugin_parser) 下载并发送视频文件。
- B站自动推送默认仅重试一小时内的动态，长时间断线重连后丢弃过期积压；可选缓存官方卡池公告图，裁掉顶部公告栏和底部版权条，在原数据源缺图时补入日报（默认关闭，需启用 B站推送）。
- 公开招募标签计算、别名识别和招募终端图片；按游戏内 9 小时规则计算保底；默认最多输入 5 个标签，可在配置中调整或不限制。
- 公招参数为 `all` 或 `*` 时触发阿米娅彩蛋，不渲染图片。
- 干员未复刻排行榜：按最近一次出率提升寻访结束时间统计，并展示商店兑换历史。
- 日报、历史日程、帮助图、公招图和 B站动态图均支持清晰度档位。
- 图片指令在渲染前发送进度文案，支持猫娘、极简和自定义三套消息风格。
- 数据快照、最终图片、帮助图和网络资源缓存，以及异常降级通知。
- 可配置的结构化 AI 工具：可查询今日信息、活动卡池、生日、公招、未复刻、订阅、数据源和 B 站动态，或发送公招结果图。开启订阅变更工具后，AI 只发起预览；本人须在原会话中于 2 分钟内点击按钮或发送 `/方舟确认 <确认码>`。重载会使待确认预览失效。

## 快速开始

1. 在 AstrBot WebUI 上传安装包，或手动放入插件目录。手动安装时确认入口是 `data/plugins/astrbot_plugin_ark_calendar/main.py`，不要多嵌套一层目录。
2. 在 WebUI 安装依赖并启用插件。
3. 发送 `/方舟日历帮助`（或 `/方舟终端帮助`、`/明日方舟终端帮助`）查看当前指令和配置说明。
4. 如需视频动态附带发送视频文件，另安装并启用 [astrbot_plugin_parser](https://github.com/Zhalslar/astrbot_plugin_parser)，再开启本插件“视频动态附带发送视频”。
5. 如需用 B站卡池公告图补全日报，在“B站动态推送”中启用定时推送、配置目标 SID，再打开“使用B站卡池公告图补全日报”；推送有效期默认 60 分钟，可在同一配置组调整。

详细安装要求、T2I 服务和运行目录见[安装、文案与运行数据](docs/operation.md)。

## 升级后核对日程与订阅

1. **升级前先备份**插件目录、配置和整个插件数据目录，尤其是 `subscriptions/` 和 `cache/`。首次读取可能迁移旧订阅；重载后预热和定时任务可能自动运行。需要完全隔离推送时，请先做[离线验证](#本地验证与发布)。
2. 在 WebUI 打开「罗德岛行动终端」，点「读取状态」查看已有快照。「行动日程 → 寻访」按北京时间显示，点卡池可查看起止时间、各星级 UP、特殊加权和自选范围。自选名单不等于 UP，不触发蹲池提醒。
3. 在「订阅」查看已有提醒和关注记录。聊天中，单独发送 `/方舟订阅` 查看可订阅日程，不会新建订阅；`/方舟订阅列表` 查看自己在该会话中的订阅。已有提醒按订阅时保存的时间执行，卡池改期后需要重新订阅才能调整。
4. 「读取状态」「预览日历」「重新渲染」「导出 ICS」均不主动刷新日历数据、不触发提醒检查。无可用快照时，页面会提示先刷新。预览未命中和重新渲染仍可调用网络 T2I 并写入图片缓存。**「刷新数据」可能触发蹲池、进店和卡池变更提醒**。详见[日程与缓存排查](docs/operation.md#日程与缓存排查)。

## 管理页面外观

在页面右上角点击外观图标，选择「自动」「浅色」或「深色」。自动模式优先跟随 AstrBot，无法取得面板配色时跟随设备设置。偏好按登录账号保存在插件数据目录。

罗德岛行动终端默认为深色，可切换到纸色浅色模式。页面外观与群聊日报主题分别设置。时间轴显示每项的已过时长、剩余时间和开启时间，支持筛选活动和寻访。

<details>
<summary>查看管理页截图（示例数据）</summary>

**罗德岛深色时间轴**

![罗德岛深色时间轴](https://raw.githubusercontent.com/zhewang448/astrbot_plugin_ark_calendar/v2.1.0/.github/screenshots/calendar-1440-home-dark.png)

**纸色时间轴**

![纸色时间轴](https://raw.githubusercontent.com/zhewang448/astrbot_plugin_ark_calendar/v2.1.0/.github/screenshots/calendar-1440-home-light.png)

</details>

## 效果预览

### 1. 日历总览

<details>
<summary>展开查看日历总览</summary>
<p align="center">
  <img src="assets/readme/daily-calendar.webp" alt="罗德岛行动终端日历总览" width="900">
</p>
</details>

### 2. 未复刻排行

<details>
<summary>展开查看未复刻排行</summary>
<p align="center">
  <img src="assets/readme/recurrence-report.webp" alt="六星干员未复刻排行报告" width="900">
</p>
</details>

### 3. B 站动态

<p align="center">
  <img src="assets/readme/bilibili-dynamic-image.webp" alt="B站动态预览" width="700">
</p>

### 4. 公招计算

<details>
<summary>展开查看公招计算结果</summary>
<p align="center">
  <img src="assets/readme/recruitment.webp" alt="公开招募计算结果" width="700">
</p>
</details>

### 5. 指令手册

<details>
<summary>展开查看指令手册</summary>
<p align="center">
  <img src="assets/readme/command-manual.webp" alt="罗德岛终端手册预览" width="900">
</p>
</details>

QQ 手机端可能会对较短的长图采用不同的预览缩放策略，导致文字看起来不清晰。实测表明，在宽度、字体和渲染设置不变时，增加图片总高度可能改善手机端显示效果。如需提高原始输出质量，请使用 PNG 并将渲染清晰度设为 `high` 或 `ultra`。

## 问题反馈

欢迎通过 [GitHub Issue](https://github.com/zhewang448/astrbot_plugin_ark_calendar/issues) 反馈问题、提出功能建议或分享使用体验。尽量附上相关日志。

## 🙏 致谢

感谢以下数据来源和项目：

- [PRTS Wiki](https://prts.wiki)：首页今日信息、活动详情、卡池表格、干员资料、未复刻历史与图片。
- [anything-ics](https://github.com/SmallZombie/anything-ics)：活动时间与干员生日。
- [Torappu / Arknights Asset Storage](https://torappu.prts.wiki/gamedata/latest/excel/gacha_table.json)：最新卡池开关时间、规则类型、卡池 ID 和公开招募名单；角色表用于 UP 干员名称与公招词条。
- [ArknightsGachaData](https://github.com/s-yh-china/ArknightsGachaData)（已失效）：曾用于补充正式名称、历史类型和 ID，并作为时间轴回退源。原仓库及数据地址已返回 404，默认停用；已保存的旧默认地址也会自动跳过。可配置兼容 `pool_info.json` 的镜像作为回退源。未配置镜像时，PRTS 提供的常驻标准寻访和中坚轮换期号会结合 Torappu 卡池类型显示为“常驻标准寻访-第196期”“中坚寻访-第76期”。
- [PRTS Gacha Server Data](https://weedy.prts.wiki/)：补全四至六星 UP 及特殊加权名单。
- [astrbot_plugin_parser](https://github.com/Zhalslar/astrbot_plugin_parser)：为 B站视频动态提供可选的视频解析与下载能力。

本插件使用的游戏图片版权属于上海鹰角网络科技有限公司及其关联公司；PRTS 页面内容遵循其站点声明。本项目仅用于非商业信息展示。

## 本地验证与发布

请在**含 `tests/` 的开发仓库**中使用独立 Python 环境，不要在运行中的插件目录执行。先安装 `requirements.txt` 及 `.github/workflows/verify.yml` 中的测试依赖。以下检查使用模拟数据和临时目录，不需要登录 AstrBot 或向会话发消息：

```sh
python -B -m pytest -q -p no:cacheprovider tests/test_gacha_source.py tests/test_calendar_page.py tests/test_calendar_v2.py tests/test_render_hotpaths.py tests/test_ai_confirmation.py tests/test_tool_ownership.py tests/test_audit_fixes.py::test_help_subscription_items_include_long_term_events
python -B -m pytest -q -p no:cacheprovider tests
ruff check --no-cache --target-version py310 --select E4,E7,E9,F . .github/package.py
```

第一条覆盖卡池边界、只读预览、AI 归属与确认、批量重试、并发取消和图片缓存，第二条运行全套。需要检查桌面和手机布局时，另装 Playwright 及 Chromium 后运行 `python tests/check_dashboard.py ./dist/screens`。该脚本模拟管理面板及投递接口，截图不代表真实机器人已加载或推送成功。

`python .github/package.py dist` 从当前 Git 提交构建插件安装包并生成 SHA-256 校验文件，未提交的修改不会打包。安装包不含测试和 GitHub 工作流。

推送到 `test` 或 `main` 时，GitHub Actions 会验证 Python 3.10 和 3.13。发布前保持两个分支除 `tests/` 外的文件一致，`main` 不保留测试目录。只有在 `main` 手动运行 **Verify plugin** 并勾选 **publish**，工作流才会在验证通过后创建新标签和 GitHub Release。已有标签不会被覆盖。
