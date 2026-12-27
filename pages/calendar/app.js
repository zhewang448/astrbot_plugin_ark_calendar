const bridge = window.AstrBotPluginView ?? window.AstrBotPluginPage,
  $ = (s) => document.querySelector(s);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const date = (v) => (v ? String(v).replace("T", " ").slice(0, 19) : "暂无记录");
const size = (b) =>
  b >= 1048576
    ? (b / 1048576).toFixed(1) + " MB"
    : b >= 1024
      ? (b / 1024).toFixed(1) + " KB"
      : (b || 0) + " B";
const empty = (t) => '<div class="empty">' + esc(t) + "</div>";
let view = "home",
  data,
  busy = false;
const post = (action, params = {}) =>
  bridge.apiPost("page/action", { action, ...params });
function notify(t = "", fail = false) {
  const n = $("#notice");
  n.textContent = t;
  n.classList.toggle("bad", fail);
  if (t && n.getBoundingClientRect().bottom < 0)
    n.scrollIntoView({ block: "nearest" });
}
function modal(title, body, button = "") {
  const d = $("#dialog");
  $("#dialog h2").textContent = title;
  $("#details").replaceChildren();
  if (typeof body === "string") {
    const pre = document.createElement("pre");
    pre.textContent = body;
    $("#details").append(pre);
  } else $("#details").append(body);
  $("#confirm").textContent = button;
  $("#confirm").hidden = !button;
  $("#cancel").textContent = button ? "取消" : "关闭";
  d.returnValue = "";
  d.showModal();
  return new Promise((resolve) =>
    d.addEventListener("close", () => resolve(d.returnValue === "ok"), {
      once: true,
    }),
  );
}
async function run(fn, status = "正在读取…") {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  $("#content").setAttribute("aria-busy", "true");
  notify(status);
  try {
    await fn();
    if ($("#notice").textContent === status) notify();
  } catch (err) {
    notify(err?.message || String(err), true);
  } finally {
    busy = false;
    document.body.classList.remove("busy");
    $("#content").removeAttribute("aria-busy");
  }
}
function reveal() {
  document
    .querySelectorAll("nav button")
    .forEach((b) =>
      b.setAttribute("aria-current", String(b.dataset.view === view)),
    );
  if (
    !document.body.classList.contains("quiet") &&
    !matchMedia("(prefers-reduced-motion: reduce)").matches
  )
    $("#content").animate(
      [
        { opacity: 0.3, transform: "translateY(7px)", filter: "blur(2px)" },
        { opacity: 1, transform: "translateY(0)", filter: "blur(0px)" },
      ],
      { duration: 300, easing: "cubic-bezier(.18,.76,.18,1)" },
    );
}
async function reload() {
  if (!bridge) throw new Error("请从 AstrBot 管理面板打开插件页面。");
  await bridge.ready();
  data = await bridge.apiGet("page/overview");
  render();
}

const labels = {
  today_ops: "今日作战信息",
  birthday: "今日生日干员",
  recent_operators: "近期新增干员",
  voucher_exchange: "凭证兑换",
  new_skins: "新增时装",
  new_modules: "新增模组",
  new_stages: "新增关卡",
  new_furniture: "新增家具",
  events: "活动日程",
  long_term: "长期活动",
  pools: "寻访日程",
  pool_details: "寻访卡池详情",
};
const quality = {
  fresh: "数据正常",
  fallback: "使用历史数据",
  partial: "部分降级",
  degraded: "部分降级",
  failed: "刷新失败",
  cached: "本地快照",
  stale: "快照已失效",
  empty: "尚无快照",
};
const themes = { rhodes: "罗德岛", night: "深海夜航", paper: "旧日档案" };
const DAY = 86400000,
  cn = 8 * 3600000;
function tick() {
  const t = new Date(Date.now() + cn);
  $("#clock").textContent = t.toISOString().slice(11, 19);
  const timeline = $(".timeline");
  if (
    timeline &&
    view === "home" &&
    data &&
    !busy &&
    (renderedDay !== now() || t.getUTCSeconds() === 0)
  ) {
    const focus = document.activeElement;
    if (!$("#dialog").open) {
      const restore = $("#content").contains(focus) && focus.dataset.act;
      document.body.classList.add("quiet");
      render();
      if (restore) {
        const replacement = [
          ...document.querySelectorAll("#content [data-act]"),
        ].find(
          (button) =>
            button.dataset.act === restore &&
            button.dataset.id === focus.dataset.id &&
            button.className === focus.className,
        );
        replacement?.focus({ preventScroll: true });
      }
      requestAnimationFrame(() =>
        requestAnimationFrame(() => document.body.classList.remove("quiet")),
      );
    }
  }
  if (timeline)
    timeline.style.setProperty(
      "--cursor",
      ((Date.now() - now() - offset * DAY) * 100) / (14 * DAY) + "%",
    );
}
setInterval(tick, 1000);
const day = (ms) =>
  new Date(ms + cn).toISOString().slice(5, 10).replace("-", "/");
const now = () => Math.floor((Date.now() + cn) / DAY) * DAY - cn;
const time = (t) =>
  t && Number.isFinite(Date.parse(t))
    ? new Date(Date.parse(t) + cn).toISOString().slice(0, 16).replace("T", " ")
    : "—";
const action = (act, text, id = "", cls = "") =>
  '<button class="' +
  cls +
  '" aria-label="' +
  esc({ prev: "前两周", next: "后两周" }[act] || text) +
  '" data-act="' +
  act +
  '" data-id="' +
  esc(id) +
  '">' +
  icon(act) +
  (act === "prev" || act === "next" ? "" : esc(text)) +
  "</button>";
const section = (title, tools, rows, placeholder) =>
  '<section class="sheet"><div class="bar"><h2>' +
  esc(title) +
  '</h2><div class="actions">' +
  tools +
  "</div></div>" +
  (rows || empty(placeholder)) +
  "</section>";
const paths = {
  home: "M3 4h18v16H3zM3 9h18M8 2v4m8-4v4M7 13h5m-2 3h7",
  sources:
    "M3 6a9 3.5 0 1 0 18 0a9 3.5 0 1 0-18 0v12a9 3.5 0 0 0 18 0V6M3 12a9 3.5 0 0 0 18 0",
  subscriptions: "M5 15V9a7 7 0 0 1 14 0v6l2 3H3zM10 21h4",
  push: "M3 10L21 3l-6 18-4-8zM11 13l10-10",
  settings: "M3 4h18v16H3zM3 10h18M10 10v10",
  cache: "M3 13l3-9h12l3 9v7H3zM3 13h18m-5 3.5h1",
  reload: "M3 10h5v5H3zM3 3h18v18H3zM12 8h5m-5 4h5m-5 4h3",
  refresh: "M21 4v6h-6M3 20v-6h6M4 9A9 9 0 0 1 21 10M3 14a9 9 0 0 0 17 1",
  ics: "M12 3v12M7 10l5 5 5-5M4 15v5h16v-5",
  preview: "M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0",
  prev: "M15 5l-7 7 7 7",
  next: "M9 5l7 7-7 7",
  pools:
    "M12 2l3.5 6.5L22 12l-6.5 3.5L12 22l-3.5-6.5L2 12l6.5-3.5zM12 9v6M9 12h6",
  events: "M4 21V4l8-1 8 3v11l-8-3-8 1M12 3v11",
};
const icon = (id) =>
  paths[id]
    ? `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[id]}"/></svg>`
    : "";
document
  .querySelectorAll("nav button,header [data-act]")
  .forEach((b) =>
    b.insertAdjacentHTML("afterbegin", icon(b.dataset.view || b.dataset.act)),
  );
let offset = -3,
  draft = null,
  category = "all",
  renderedDay;
tick();
function schedule() {
  const current = Date.now(),
    start = now() + offset * DAY,
    end = start + 14 * DAY;
  renderedDay = now();
  const items = data.timeline
    .map((item, i) => ({
      ...item,
      i,
      s: Date.parse(item.start),
      e: Date.parse(item.end),
      group: item.kind === "gacha" ? "pools" : "events",
    }))
    .filter((x) => x.s < end && x.e > start && x.s < x.e)
    .sort(
      (a, b) => Number(a.e <= current) - Number(b.e <= current) || a.e - b.e,
    );
  const axis = Array.from({ length: 14 }, (_, i) => {
    const ms = start + i * DAY,
      stamp = new Date(ms + cn),
      weekday = stamp.getUTCDay();
    const label =
      stamp.getUTCDate() === 1
        ? stamp.getUTCMonth() + 1 + "月"
        : "日一二三四五六"[weekday];
    return `<time class="${i + offset === 0 ? "now" : weekday === 6 || weekday === 0 ? "weekend" : ""}" title="${day(ms)} 周${"日一二三四五六"[weekday]}"><small>${i + offset === 0 ? "今" : label}</small><b>${day(ms).slice(-2)}</b></time>`;
  }).join("");
  const rows = items
    .filter((x) => category === "all" || x.group === category)
    .map((x, j) => {
      const left = Math.max(0, ((x.s - start) * 100) / (14 * DAY)),
        right = Math.min(100, ((x.e - start) * 100) / (14 * DAY));
      const upcoming = x.s > current,
        done = x.e <= current;
      const remain = (upcoming ? x.s : x.e) - current;
      const pct = Math.floor(
        100 * Math.min(1, Math.max(0, (current - x.s) / (x.e - x.s))),
      );
      const hours = Math.ceil(remain / 3600000);
      const countdown =
        hours >= 24
          ? Math.floor(hours / 24) +
            "天" +
            (hours % 24 ? " " + (hours % 24) + "时" : "")
          : hours > 1
            ? hours + "小时"
            : Math.ceil(remain / 60000) + "分钟";
      const status = done ? "已结束" : upcoming ? "距开启" : "距结束";
      const label =
        (x.group === "pools" ? "寻访" : "活动") +
        " · " +
        time(x.start).slice(5) +
        " — " +
        time(x.end).slice(5);
      return `<button class="trow ${x.group} ${done ? "done" : upcoming ? "future" : "active"}" data-act="item" data-id="${x.i}" title="${esc(x.name)} · ${label} · ${status}${done ? "" : (upcoming ? "" : "剩 ") + countdown}" style="--delay:${Math.min(j * 24, 190)}ms">
<span class="name"><b>${icon(x.group)}${esc(x.name)}</b><small>${label}</small></span>
<span class="plot"><span class="range ${x.s < start ? "from" : ""} ${x.e > end ? "to" : ""}" style="--start:${left}%;--duration:${right - left}%;--elapsed:${Math.max(0, Math.min(100, ((current - Math.max(x.s, start)) * 100) / (Math.min(x.e, end) - Math.max(x.s, start))))}%"><i></i></span></span>
<span class="remaining ${!upcoming && !done && remain < DAY ? "bad" : ""}"><small>${!upcoming && !done ? "已过 " + pct + "%" : status}</small><strong>${done ? "" : (upcoming ? "" : "剩 ") + countdown}</strong></span></button>`;
    })
    .join("");
  const filters = [
    ["all", "全部"],
    ["events", "活动"],
    ["pools", "寻访"],
  ]
    .map(
      ([key, name]) =>
        `<button class="${key}" data-act="filter" data-id="${key}" aria-pressed="${key === category}">${name} <small>${items.filter((x) => key === "all" || x.group === key).length}</small></button>`,
    )
    .join("");
  return (
    `<section class="sheet schedule">
<div class="bar"><div class="navtime">${action("prev", "‹", "", "light")}<strong>${day(start)} <span>—</span> ${day(end - 1)}</strong>${action("next", "›", "", "light")}${action("today", "今天")}</div>
<div class="filters">${filters}</div><div class="actions">${action("ics", "导出 ICS")}${action("preview", "预览日历", "", "primary")}</div></div>
<div class="timeline" style="--cursor:${((current - start) * 100) / (14 * DAY)}%;--today:${(-offset * 100) / 14}%">
<div class="axis"><span>行动 / 起止时间</span><div class="days">${axis}</div><span>进度与倒计时</span></div>
${rows || empty(data.generated ? "当前范围没有匹配的日程。" : "还没有快照，点击刷新数据获取日程。")}</div>
<footer><span>北京时间 · UTC+8</span><span class="key"><i></i>已过时段<i></i>未到时段</span><span>选择日程查看详情与 UP 名单</span></footer></section>` +
    section(
      "卡池核对",
      "",
      data.timeline
        .map((x, i) =>
          x.kind === "gacha"
            ? '<div class="line"><div class="grow"><b>' +
              esc(x.name) +
              "</b><p>" +
              esc(x.type) +
              " · " +
              (x.image ? "有宣传图" : "缺少宣传图") +
              " · " +
              (x.six.length + x.five.length + x.four.length + x.weighted.length
                ? "已获取名单"
                : x.choices.length
                  ? "自选名单"
                  : "暂无 UP 名单") +
              "</p></div>" +
              action("item", "名单与时间", i, "light") +
              "</div>"
            : "",
        )
        .join(""),
      "暂无卡池记录",
    ) +
    section(
      "近期卡池变动",
      "",
      (data.changes || [])
        .map(
          (x) =>
            '<div class="line"><time>' +
            time(x.time) +
            '</time><div class="grow">' +
            esc(x.text) +
            "</div></div>",
        )
        .join(""),
      "没有检测到变动。",
    )
  );
}
function sources() {
  const groups = new Map();
  for (const r of data.requests) {
    if (!groups.has(r.host)) groups.set(r.host, []);
    groups.get(r.host).push(r);
  }
  const graph = [...groups]
    .map(([key, entries]) => {
      const recent = entries.slice(-36),
        last = recent.at(-1),
        max = Math.max(1, ...recent.map((x) => x.ms));
      return (
        '<div class="line source"><div class="grow"><b>' +
        esc(key) +
        "</b><p>" +
        time(last.time) +
        " · " +
        last.ms +
        ' ms</p></div><div class="bars" aria-label="最近请求耗时">' +
        recent
          .map(
            (r) =>
              '<i class="' +
              (r.status === "ok" ? "" : "fault") +
              '" title="' +
              esc(time(r.time) + " · " + r.ms + " ms · " + r.status) +
              '" style="height:' +
              (100 * r.ms) / max +
              '%"></i>',
          )
          .join("") +
        "</div><small>" +
        recent.filter((x) => x.status === "ok").length +
        " / " +
        recent.length +
        " 成功</small></div>"
      );
    })
    .join("");
  return (
    section(
      "数据源状态",
      action("refresh", "强制刷新"),
      data.sources
        .map(
          (x) =>
            '<div class="line"><div class="grow"><b>' +
            esc(x.name) +
            "</b><p>" +
            esc(x.message) +
            "</p></div><time>" +
            time(x.time) +
            '</time><b class="' +
            (x.ok ? "good" : "bad") +
            '">' +
            esc(quality[x.status] || x.status) +
            "</b></div>",
        )
        .join(""),
      "尚未完成数据刷新。",
    ) +
    section(
      "本次运行的请求趋势",
      "<small>各站最近 36 次 · 红色表示异常</small>",
      graph,
      "发起请求后会显示耗时和成功比例。",
    )
  );
}
function settings() {
  if (!draft) draft = structuredClone(data.settings);
  const order = [
    ...draft.sections,
    ...Object.keys(labels).filter((k) => !draft.sections.includes(k)),
  ];
  return (
    '<div class="settings">' +
    section(
      "栏目顺序",
      "",
      order
        .map(
          (k, i) =>
            '<div class="line"><label class="choice"><input type="checkbox" data-section="' +
            k +
            '" ' +
            (draft.sections.includes(k) ? "checked" : "") +
            ">" +
            esc(labels[k]) +
            '</label><div class="actions">' +
            (draft.sections.includes(k)
              ? (i ? action("up", "上移", k, "light") : "") +
                (i < draft.sections.length - 1
                  ? action("down", "下移", k, "light")
                  : "")
              : "") +
            "</div></div>",
        )
        .join(""),
    ) +
    '<section class="sheet pad"><div class="bar"><h2>日历主题</h2><select aria-label="日历主题" id="theme">' +
    Object.entries(themes)
      .map(
        ([k, v]) =>
          '<option value="' +
          k +
          '" ' +
          (draft.theme === k ? "selected" : "") +
          ">" +
          v +
          "</option>",
      )
      .join("") +
    '</select></div><div class="theme ' +
    esc(draft.theme) +
    '"><small style="color:inherit">排版示意　/　' +
    esc(data.date) +
    "</small><strong>罗德岛行动终端</strong>" +
    draft.sections.map((k) => "<div>" + esc(labels[k]) + "</div>").join("") +
    '</div><div class="bar" style="margin-top:18px">' +
    action("reset", "撤销编辑") +
    action("save", "保存模板", "", "primary") +
    '</div><p style="margin-top:12px">预览使用已保存模板和本地快照。更改数据栏目后可能需要刷新数据。</p>' +
    action("preview", "预览已保存模板", "", "light") +
    "</section></div>"
  );
}

function render() {
  $("#stamp").textContent =
    (quality[data.quality] || data.quality) +
    "  /  " +
    time(data.generated) +
    " 北京时间";
  let html;
  if (view === "home") html = schedule();
  if (view === "sources") html = sources();
  if (view === "settings") html = settings();
  if (view === "subscriptions")
    html =
      section(
        "订阅提醒 · " + data.subscriptions.length,
        "",
        data.subscriptions
          .slice()
          .sort((a, b) => a.at.localeCompare(b.at))
          .map(
            (s) =>
              '<div class="line"><div class="grow"><b>' +
              esc(s.name) +
              "</b>　" +
              esc(s.stage || "前一天") +
              "<p>" +
              esc(s.sid) +
              " · " +
              esc(s.user) +
              "</p></div><time>" +
              time(s.at) +
              '</time><span class="' +
              (s.sent ? "good" : "muted") +
              '">' +
              (s.sent
                ? "已提醒"
                : Date.parse(s.end) < Date.now()
                  ? "已结束"
                  : "待发送") +
              "</span></div>",
          )
          .join(""),
        "尚未添加订阅。",
      ) +
      section(
        "蹲池与进店 · " + data.watches.length,
        "",
        data.watches
          .map(
            (w) =>
              '<div class="line"><b>' +
              esc(w.kind + " · " + w.name) +
              "</b><small>" +
              esc(w.sid + " · " + w.user) +
              "</small></div>",
          )
          .join(""),
        "尚未关注干员。",
      );
  if (view === "push")
    html =
      section(
        "推送目标",
        "",
        (data.targets || [])
          .map((x) => '<div class="line">' + esc(x) + "</div>")
          .join(""),
        "请在插件设置中配置推送会话。",
      ) +
      section(
        "投递历史",
        "",
        data.history
          .slice()
          .reverse()
          .sort((a, b) => String(b.time).localeCompare(String(a.time)))
          .map(
            (x, index, rows) =>
              '<div class="line"><div class="grow"><b>' +
              esc(x.kind === "weekly" ? "周报" : "日报") +
              " · " +
              esc(x.sid) +
              "</b><p>" +
              time(x.time) +
              " · " +
              esc(x.attempts) +
              " 次 " +
              esc(x.error) +
              '</p></div><b class="' +
              (x.success ? "good" : "bad") +
              '">' +
              (x.success ? "已提交" : "失败") +
              "</b>" +
              (!x.success &&
              data.pending.includes(x.id) &&
              rows.findIndex((r) => r.id === x.id) === index
                ? action("retry", "重试", x.id)
                : "") +
              "</div>",
          )
          .join(""),
        "暂无投递记录。",
      );
  if (view === "cache")
    html =
      section(
        "缓存占用",
        action("usage", "统计占用"),
        Object.entries(data.usage || {})
          .map(
            ([k, v]) =>
              '<div class="line"><b class="grow">' +
              esc(
                {
                  cache: "数据与状态",
                  assets: "图片素材",
                  render: "渲染结果与字体",
                  bilibili_gacha_banners: "公告横幅",
                }[k],
              ) +
              "</b><small>" +
              v.count +
              " 个文件</small><code>" +
              size(v.bytes) +
              "</code></div>",
          )
          .join(""),
        "点击统计占用读取各目录大小。",
      ) +
      section(
        "分项刷新",
        "",
        '<div class="line">活动与寻访数据' +
          action("refresh", "刷新数据") +
          '</div><div class="line">日历图片 · ' +
          esc(
            { valid: "可用", stale: "待刷新", missing: "未生成" }[
              data.status.state
            ],
          ) +
          action("render", "重新渲染") +
          '</div><div class="line">帮助与订阅说明' +
          action("help", "预热缺失图片") +
          "</div>",
      );
  const hint = ["home", "cache", "sources"].includes(view)
    ? '<p style="margin-bottom:12px">预览、重新渲染和导出 ICS 只使用本地快照，不触发推送。「刷新数据」会访问数据源，可能触发提醒。</p>'
    : "";
  $("#content").innerHTML =
    (data.warning ? '<p class="bad">' + esc(data.warning) + "</p>" : "") + hint + html;
  reveal();
}
document.addEventListener("change", (e) => {
  const t = e.target,
    k = t.dataset.section;
  if (t.id === "theme") {
    draft.theme = t.value;
    render();
    $("#theme").focus();
  }
  if (k) {
    if (t.checked) draft.sections.push(k);
    else draft.sections = draft.sections.filter((x) => x !== k);
    render();
    $('[data-section="' + k + '"]').focus();
  }
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b || busy) return;
  if (b.dataset.view) {
    notify();
    view = b.dataset.view;
    if (data) render();
    return;
  }
  const { act, id } = b.dataset;
  if (!act) return;
  if (!data || act === "reload") {
    if (
      draft &&
      JSON.stringify(draft) !== JSON.stringify(data.settings) &&
      !(await modal("重新读取", "当前的模板编辑尚未保存。", "放弃编辑"))
    )
      return;
    draft = null;
    return run(reload);
  }
  if (act === "filter") {
    category = id;
    render();
    document
      .querySelector("[data-act=filter][aria-pressed=true]")
      .focus({ preventScroll: true });
    return;
  }
  if (["prev", "next", "today"].includes(act)) {
    offset = act === "today" ? -3 : offset + (act === "next" ? 14 : -14);
    render();
    return;
  }
  if (act === "item") {
    const x = data.timeline[Number(id)];
    const text = [
      x.type,
      time(x.start) + " — " + time(x.end) + " 北京时间",
      ...[
        ["六星 UP", x.six],
        ["五星 UP", x.five],
        ["四星 UP", x.four],
        ["特殊加权", x.weighted],
        ["自选范围", x.choices],
      ]
        .filter(([_, v]) => v.length)
        .map(([k, v]) => k + "　" + v.join("、")),
      x.image ? "已收录宣传图" : "暂无宣传图",
    ].join("\n\n");
    return modal(
      x.name,
      text +
        (x.announcement ? "\n\n关联公告（可复制链接）\n" + x.announcement : ""),
    );
  }
  if (act === "up" || act === "down") {
    const i = draft.sections.indexOf(id),
      j = i + (act === "up" ? -1 : 1);
    if (i < 0 || j < 0 || j >= draft.sections.length) return;
    [draft.sections[i], draft.sections[j]] = [
      draft.sections[j],
      draft.sections[i],
    ];
    render();
    $('[data-section="' + id + '"]').focus();
    return;
  }
  if (act === "reset") {
    draft = null;
    render();
    return;
  }
  if (
    act === "retry" &&
    !(await modal(
      "重新投递",
      "确认向 " +
        data.history.find((x) => x.id === id).sid +
        " 再次发送该报告？",
      "重新投递",
    ))
  )
    return;
  return run(
    async () => {
      const r = await post(
        act,
        act === "save"
          ? { ...draft, previous: data.settings }
          : act === "retry"
            ? { id, confirmed: true }
            : {},
      );
      if (act === "save") draft = null;
      if (act === "ics") {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(
          new Blob([r.content], { type: "text/calendar;charset=utf-8" }),
        );
        a.download = "ark-" + r.date + ".ics";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
        notify(
          "已导出 ICS · " + (quality[r.quality] || r.quality) +
            " · 快照时间 " + time(r.time) + " 北京时间",
        );
        return;
      }
      if (r.image) {
        const img = document.createElement("img");
        img.src = "data:" + r.type + ";base64," + r.image;
        img.alt = "日历预览";
        const source = r.state === "fallback"
          ? "渲染失败，显示回退图片"
          : (r.state === "cache" ? "缓存图片" : "日历预览") +
            " · " + (quality[r.quality] || "本地快照");
        const stamp = r.time ? time(r.time) + " 北京时间" : "未知";
        modal(source + " · 图片快照时间 " + stamp, img);
        if (view !== "cache") return;
      }
      await reload();
      notify(r.message || "");
    },
    act === "refresh"
      ? "正在更新日程与卡池…"
      : ["preview", "render"].includes(act)
        ? "正在使用本地快照生成日历图片…"
        : "正在处理…",
  );
});
run(reload);
