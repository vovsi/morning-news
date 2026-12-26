/* Morning News — UI */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  digests: [],
  current: null,       // {digest, items}
  hiddenOpen: false,   // "Hidden: N" block expanded
  seenOpen: false,     // "Already seen: N" block expanded
  seenNow: new Set(),  // items marked seen during this page load: stay in the feed until reload
  source: null,        // EventSource
  feedIds: [],         // ids of the news in the main feed list, in feed order
  status: null,
  unread: 0,           // counter on the Feed tab
};

const statusLabel = status => t(`status.${status}`);
const KINDS_WITH_BADGE = new Set(["video", "document", "preview"]);
const ruleKindLabel = kind => (["manual", "topic", "source", "type"].includes(kind) ? t(`rulekind.${kind}`) : kind);

/* ---------------- helpers ---------------- */

function icons() {
  if (window.lucide) window.lucide.createIcons();
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(method, url, body) {
  const opts = { method, headers: { "X-Lang": LANG } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    let detail = data?.detail;
    if (Array.isArray(detail)) detail = detail.map(d => d.msg).join("; ");
    throw new Error(detail || t("error.http", { status: res.status }));
  }
  return data;
}

/* action: optional {label, onClick} — a button inside the toast (e.g. "Undo"). */
function toast(message, type = "info", action = null) {
  const icon = { error: "circle-alert", success: "circle-check", info: "info" }[type];
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `<i data-lucide="${icon}"></i><span>${esc(message)}</span>`
    + (action ? `<button class="toast-action">${esc(action.label)}</button>` : "");
  if (action) {
    $(".toast-action", el).onclick = async e => {
      e.currentTarget.disabled = true;
      el.remove();
      try { await action.onClick(); } catch (err) { toast(err.message, "error"); }
    };
  }
  $("#toasts").appendChild(el);
  icons();
  setTimeout(() => el.remove(), action ? 10000 : type === "error" ? 7000 : 4000);
}

async function withBusy(button, fn) {
  button.disabled = true;
  try { return await fn(); }
  catch (e) { toast(e.message, "error"); }
  finally { button.disabled = false; }
}

function fmtDuration(sec) {
  if (sec === null || sec === undefined) return "—";
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function dayKey(d) { return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`; }

function dayLabel(d) {
  const today = new Date();
  const yesterday = new Date(); yesterday.setDate(today.getDate() - 1);
  const date = d.toLocaleDateString(LOCALE, { day: "numeric", month: "long", weekday: "long" });
  if (dayKey(d) === dayKey(today)) return t("day.today", { date });
  if (dayKey(d) === dayKey(yesterday)) return t("day.yesterday", { date });
  return date;
}

function fmtTime(iso) {
  return new Date(iso).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
}

function fmtDateTime(iso) {
  return new Date(iso).toLocaleString(LOCALE, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function times(n) {
  return t("plural.times", { n });
}

function newsCount(n) {
  return t("plural.news", { n });
}

/* Item reason saved when the LLM failed and the item was shown unfiltered (any UI language). */
function isErrorReason(reason) {
  return /^(Ошибка нейросети|AI error)/.test(reason || "");
}

function initials(title) {
  return esc((title || "?").trim().split(/\s+/).slice(0, 2).map(w => w[0]).join("").toUpperCase());
}

function avatar(url, title) {
  return url
    ? `<img class="avatar" src="${esc(url)}" alt="" loading="lazy">`
    : `<div class="avatar">${initials(title)}</div>`;
}

/* Telegram HTML -> safe HTML (whitelist of tags, only http(s)/tg links). */
const ALLOWED_TAGS = new Set(["B", "STRONG", "I", "EM", "U", "S", "DEL", "STRIKE", "CODE", "PRE", "A", "BLOCKQUOTE", "BR", "TG-SPOILER", "SPAN"]);

function sanitize(html) {
  const tpl = document.createElement("template");
  tpl.innerHTML = html || "";
  const walk = node => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === Node.ELEMENT_NODE) {
        walk(child);
        if (!ALLOWED_TAGS.has(child.tagName)) {
          child.replaceWith(...child.childNodes);
          continue;
        }
        const href = child.tagName === "A" ? child.getAttribute("href") : null;
        const isSpoiler = child.tagName === "TG-SPOILER" || child.classList?.contains("tg-spoiler");
        for (const attr of [...child.attributes]) child.removeAttribute(attr.name);
        if (href && /^(https?:|tg:|mailto:)/i.test(href)) {
          child.setAttribute("href", href);
          child.setAttribute("target", "_blank");
          child.setAttribute("rel", "noopener noreferrer");
        }
        if (isSpoiler) child.setAttribute("class", "spoiler");
      } else if (child.nodeType !== Node.TEXT_NODE) {
        child.remove();
      }
    }
  };
  walk(tpl.content);
  return tpl.innerHTML;
}

/* ---------------- navigation ---------------- */

function showView(view, panel) {
  $$(".tab").forEach(t => t.classList.toggle("active", t.dataset.view === view));
  $$(".view").forEach(v => v.classList.toggle("hidden", v.id !== `view-${view}`));
  if (view === "settings") showPanel(panel || "telegram");
  else if (view === "outages") showOutageTab(panel || "dashboard");
  else if (view === "chats") showChatsTab(panel || "report");
  else if (view === "watch") { history.replaceState(null, "", "#watch"); loadWatch(); }
  else if (view === "digest") { history.replaceState(null, "", "#digest"); openDigestView(); }
  else history.replaceState(null, "", "#feed");
}

// The logo and the "Feed" tab open the feed with a full page reload.
function reloadFeed(e) {
  e?.preventDefault();
  history.replaceState(null, "", "#feed");
  location.reload();
}

function showPanel(panel) {
  $$(".side-tab").forEach(t => t.classList.toggle("active", t.dataset.panel === panel));
  $$(".panel").forEach(p => p.classList.toggle("hidden", p.id !== `panel-${panel}`));
  history.replaceState(null, "", `#settings/${panel}`);
  ({ telegram: renderTelegram, channels: loadChannels, profile: loadQuiz, filter: renderFilter, prefs: loadFilters, llm: renderLLM, morning: renderMorning, interface: renderInterface })[panel]?.();
}

/* Red counter on a tab; hidden at zero. */
function setTabCount(sel, n) {
  const el = $(sel);
  el.textContent = n > 999 ? "999+" : n;
  el.classList.toggle("hidden", !(n > 0));
}

/* Unread news of the feed. */
function updateNewsCount(n) {
  state.unread = Math.max(0, n);
  setTabCount("#news-count", state.unread);
}

/* Yellow warning sign on the Outages tab while there is no power or water; the title tells which. */
function updateOutageAlert(off) {
  $("#outage-alert").classList.toggle("hidden", !off.length);
  $('.tab[data-view="outages"]').title = off.map(u => t(`outage.${u}_off`)).join(", ");
}

/* ---------------- status ---------------- */

async function refreshStatus() {
  try {
    const s = await api("GET", "/api/status");
    state.status = s;
    const tgOk = s.telegram.authorized;
    $("#pill-tg").className = `pill ${tgOk ? "ok" : "bad"}`;
    $("#pill-tg").title = tgOk ? t("pill.tg_ok", { name: s.telegram.user?.name || t("pill.tg_connected") }) : t("pill.tg_off");
    $("#pill-llm").className = `pill ${s.llm.online ? "ok" : "bad"}`;
    $("#pill-llm").title = s.llm.online ? t("pill.llm_ok", { model: s.llm.model }) : t("pill.llm_off");
    updateNewsCount(s.news_unseen - seen.queue.size);  // the queue is not on the server yet
    updateWatchCount(s.watch_unseen);
    updateOutageAlert(s.outages_off);
    updatePeriodHint();
    return s;
  } catch {
    $("#pill-tg").className = "pill bad";
    $("#pill-llm").className = "pill bad";
    return null;
  }
}

/* ---------------- feed: period ---------------- */

function yesterdayStart() {
  const d = new Date();
  d.setDate(d.getDate() - 1);
  d.setHours(0, 0, 0, 0);
  return d;
}

/* A past period picked on the calendar: {from, to} as "YYYY-MM-DD" (local days, inclusive), or null. */
function pickedPeriod() {
  if ($("#period-picker").classList.contains("hidden")) return null;
  const from = $("#period-from").value, to = $("#period-to").value;
  if (!from && !to) return null;
  return { from: from || to, to: to || from };
}

function isoDay(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function fmtDay(day) {
  return new Date(`${day}T00:00`).toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
}

function togglePeriodPicker(show) {
  const picker = $("#period-picker");
  if (show && picker.classList.contains("hidden")) {
    const today = isoDay(new Date()), yesterday = isoDay(yesterdayStart());
    for (const input of [$("#period-from"), $("#period-to")]) {
      input.max = today;
      if (!input.value) input.value = yesterday;
    }
  }
  picker.classList.toggle("hidden", !show);
  $("#btn-period").classList.toggle("hidden", show);
  updatePeriodHint();
}

function onPeriodChange(event) {
  const from = $("#period-from"), to = $("#period-to");
  // Keep the range valid: moving one end past the other moves the other end too.
  if (from.value && to.value && from.value > to.value) {
    if (event.target === from) to.value = from.value; else from.value = to.value;
  }
  to.min = from.value || "";
  updatePeriodHint();
}

function updatePeriodHint() {
  const p = state.status?.next_period;
  const hint = $("#period-hint");
  const picked = pickedPeriod();
  if (picked && state.status?.channels) {
    hint.textContent = picked.from === picked.to
      ? t("period.custom_day", { date: fmtDay(picked.from) })
      : t("period.custom", { from: fmtDay(picked.from), to: fmtDay(picked.to) });
    return;
  }
  if (!p || !state.status.channels) { hint.textContent = ""; return; }
  if (!p.since) {
    hint.textContent = t("period.first", { date: fmtDateTime(yesterdayStart().toISOString()) });
    return;
  }
  hint.textContent = t("period.since", { date: fmtDateTime(p.since) })
    + (p.has_unfetched ? t("period.new_channels") : "");
}

/* ---------------- feed: digests ---------------- */

async function loadDigests() {
  state.digests = await api("GET", "/api/digests");
  updatePeriodHint();
}

async function loadDigest(id) {
  state.current = await api("GET", id ? `/api/digests/${id}` : "/api/digests/latest");
  renderFeed();
}

function renderDigestMeta(d) {
  $("#digest-bar").classList.remove("hidden");
  const meta = [
    `<span><i data-lucide="calendar"></i>${fmtDateTime(d.period_from)} — ${fmtDateTime(d.period_to)}</span>`,
    `<span><i data-lucide="inbox"></i>${esc(t("meta.collected", { n: d.total }))}</span>`,
    `<span><i data-lucide="eye"></i>${esc(t("meta.shown", { n: d.shown }))}</span>`,
    `<span><i data-lucide="eye-off"></i>${esc(t("meta.hidden", { n: d.hidden }))}</span>`,
  ];
  if (d.duplicates) meta.push(`<span title="${esc(t("meta.duplicates_title"))}"><i data-lucide="copy-x"></i>${esc(t("meta.duplicates", { n: d.duplicates }))}</span>`);
  if (d.status !== "done") meta.push(`<span class="warn"><i data-lucide="triangle-alert"></i>${esc(statusLabel(d.status))}</span>`);
  if (d.errors) meta.push(`<span class="warn" title="${esc(d.error || "")}"><i data-lucide="circle-alert"></i>${esc(t("plural.errors", { n: d.errors }))}</span>`);
  $("#digest-meta").innerHTML = meta.join("");
}

function renderFeed() {
  const feed = $("#feed");
  const data = state.current;
  $("#btn-refilter").classList.toggle("hidden", !data?.digest);
  if (!data?.digest) {
    $("#digest-bar").classList.add("hidden");
    feed.innerHTML = emptyState();
    state.feedIds = [];
    updateHighlights();
    icons();
    return;
  }
  renderDigestMeta(data.digest);

  const visible = data.items.filter(i => !i.hidden);
  const items = visible.filter(i => !i.seen || state.seenNow.has(i.id));
  const seenItems = visible.filter(i => i.seen && !state.seenNow.has(i.id));
  const hiddenItems = data.items.filter(i => i.hidden);
  // What almost made it into the feed comes first: easier to find what was hidden by mistake.
  if (learning()) hiddenItems.sort((a, b) => (a.mark === "disliked") - (b.mark === "disliked") || (b.score ?? -1) - (a.score ?? -1));
  const html = [];
  if (!items.length && seenItems.length) {
    html.push(`<div class="card empty"><i data-lucide="check-check"></i><h3>${esc(t("feed.all_seen_title"))}</h3>
      <p>${esc(t("feed.all_seen"))}</p></div>`);
  } else if (!items.length) {
    html.push(`<div class="card empty"><i data-lucide="coffee"></i><h3>${esc(t("feed.empty_title"))}</h3>
      <p>${esc(t(data.digest.total ? "feed.empty_filtered" : "feed.empty_none"))}</p></div>`);
  }
  let lastDay = null;
  for (const item of items) {
    const date = new Date(item.posted_at);
    if (dayKey(date) !== lastDay) {
      lastDay = dayKey(date);
      html.push(`<div class="feed-divider">${esc(dayLabel(date))}</div>`);
    }
    html.push(renderPost(item));
  }
  if (seenItems.length) {
    html.push(`
      <details class="card hidden-block" id="seen-block"${state.seenOpen ? " open" : ""}>
        <summary><i data-lucide="check-check"></i><span>${esc(t("feed.seen_count", { n: seenItems.length }))}</span><i data-lucide="chevron-down" class="chev"></i></summary>
        <div class="hidden-list">${seenItems.map(renderPost).join("")}</div>
      </details>`);
  }
  if (hiddenItems.length) {
    html.push(`
      <details class="card hidden-block" id="hidden-block"${state.hiddenOpen ? " open" : ""}>
        <summary><i data-lucide="eye-off"></i><span>${esc(t("feed.hidden_count", { n: hiddenItems.length }))}</span><i data-lucide="chevron-down" class="chev"></i></summary>
        <div class="hidden-list">${hiddenItems.map(renderPost).join("")}</div>
      </details>`);
  }
  feed.innerHTML = html.join("");
  const block = $("#hidden-block");
  if (block) block.ontoggle = () => { state.hiddenOpen = block.open; };
  const seenBlock = $("#seen-block");
  if (seenBlock) seenBlock.ontoggle = () => { state.seenOpen = seenBlock.open; };
  state.feedIds = items.map(i => i.id);
  updateHighlights();
  icons();
  observeSeen();
}

/* ---------------- feed: "Most important" (LLM pick of the feed's news) ---------------- */

const HIGHLIGHTS_MIN_NEWS = 3;  // fewer news in the feed: nothing to pick from, the block is hidden

// ids: the news the pick was asked for; items: [{id, title}] most important first.
const highlights = { digestId: null, ids: null, items: null, loading: false, error: null, token: 0 };
const HIGHLIGHTS_OFF_KEY = "highlights_off";  // set in Settings → Interface; stored per browser

function highlightsEnabled() {
  try { return localStorage.getItem(HIGHLIGHTS_OFF_KEY) !== "1"; } catch { return true; }
}

/* The pick is reused while the feed only loses news (hidden, read); news it never saw ask for a new one. */
function updateHighlights() {
  const h = highlights;
  const digestId = state.current?.digest?.id;
  const ids = state.feedIds;
  if (!highlightsEnabled() || !digestId || ids.length < HIGHLIGHTS_MIN_NEWS) {
    h.token++;
    Object.assign(h, { digestId: null, ids: null, items: null, loading: false, error: null });
    $("#highlights").classList.add("hidden");
    return;
  }
  const covered = h.digestId === digestId && h.ids && ids.every(id => h.ids.has(id));
  if (covered && h.loading) return renderHighlights();
  if (covered && h.items && (ids.length === h.ids.size || h.items.some(x => ids.includes(x.id)))) {
    return renderHighlights();
  }
  fetchHighlights(digestId, ids);
}

async function fetchHighlights(digestId, ids) {
  const h = highlights;
  const token = ++h.token;
  Object.assign(h, { digestId, ids: new Set(ids), items: null, loading: true, error: null });
  renderHighlights();
  try {
    const r = await api("POST", `/api/digests/${digestId}/highlights`, { item_ids: ids });
    if (token === h.token) h.items = r.items;
  } catch (e) {
    if (token === h.token) h.error = e.message;
  } finally {
    if (token === h.token) {
      h.loading = false;
      renderHighlights();
    }
  }
}

function renderHighlights() {
  const h = highlights;
  const box = $("#highlights");
  const head = `<div class="highlights-head"><b><i data-lucide="flame"></i>${esc(t("highlights.title"))}</b>
    <span class="muted">${esc(t("highlights.hint"))}</span></div>`;
  let body;
  if (h.loading) {
    body = `<div class="highlights-state"><i data-lucide="loader-circle" class="spin"></i>${esc(t("highlights.loading"))}</div>`;
  } else if (h.error) {
    body = `<div class="highlights-state"><i data-lucide="circle-alert"></i><span>${esc(h.error)}</span>
      <button class="btn small" data-highlights-retry><i data-lucide="rotate-cw"></i>${esc(t("highlights.retry"))}</button></div>`;
  } else {
    const shown = (h.items || []).filter(x => state.feedIds.includes(x.id) && findItem(x.id));
    body = shown.length
      ? `<ol class="highlights-list">${shown.map((x, n) => {
          const item = findItem(x.id);
          return `<li><button class="highlight" data-highlight="${x.id}" aria-haspopup="dialog">
            <span class="highlight-n">${n + 1}</span>
            <span class="highlight-title">${esc(x.title)}</span>
            <span class="highlight-meta">${esc(item.channel_title)} · ${fmtTime(item.posted_at)}</span>
          </button></li>`;
        }).join("")}</ol>`
      : `<div class="highlights-state"><i data-lucide="check"></i>${esc(t("highlights.empty"))}</div>`;
  }
  box.innerHTML = head + body;
  box.classList.remove("hidden");
  icons();
}

/* ---------------- digest of a period: the main shifts of the chosen days and their impact on IT ---------------- */

const WEEKLY_POLL_MS = 2000;
// from/to — the chosen days ("YYYY-MM-DD"); pick — the first day while the last one is being chosen; month — the shown month.
// shown — the period ("from/to") whose digest the user asked to see: a saved one is not shown on opening the page.
const weekly = { data: null, error: null, timer: null, days: {}, today: null, from: null, to: null, pick: null, month: null, shown: null };
const WEEKLY_HORIZONS = [{ key: "week", icon: "timer" }, { key: "month", icon: "calendar" }, { key: "year", icon: "telescope" }];

const fmtUnix = (ts, opts) => new Date(ts * 1000).toLocaleString(LOCALE, opts);
const parseDay = s => { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); };
const addDays = (s, n) => { const d = parseDay(s); d.setDate(d.getDate() + n); return isoDay(d); };
const fmtDayRange = (from, to) => from === to
  ? parseDay(from).toLocaleDateString(LOCALE, { day: "numeric", month: "long" }) : `${fmtDay(from)} — ${fmtDay(to)}`;

function weekStart(day) {
  const d = parseDay(day);
  d.setDate(d.getDate() - (d.getDay() + 6) % 7);
  return isoDay(d);
}

function rangeNews(from, to) {
  return Object.entries(weekly.days).reduce((sum, [day, n]) => sum + (day >= from && day <= to ? n : 0), 0);
}

async function loadArchiveDays() {
  try {
    const d = await api("GET", "/api/archive/days");
    weekly.days = d.days;
    weekly.today = d.today;
  } catch (e) {
    weekly.today ||= isoDay(new Date());
    toast(e.message, "error");
  }
}

async function openDigestView() {
  await loadArchiveDays();
  if (!weekly.data?.running) weekly.shown = null;  // a digest is shown only after the button is pressed
  if (!weekly.from) setRange(weekStart(weekly.today), weekly.today, false);
  renderCalendar();
  await loadWeekly();
}

const rangeKey = () => `${weekly.from}/${weekly.to}`;

function setRange(from, to, load = true, show = false) {
  [weekly.from, weekly.to] = from <= to ? [from, to] : [to, from];
  weekly.pick = null;
  weekly.shown = show ? rangeKey() : null;
  weekly.month = weekly.to.slice(0, 7);
  weekly.error = null;
  renderCalendar();
  if (load) loadWeekly();
}

function presetRange(preset) {
  const today = weekly.today;
  const monday = weekStart(today);
  if (preset === "week") return [monday, today];
  if (preset === "last_week") return [addDays(monday, -7), addDays(monday, -1)];
  return [addDays(today, 1 - Number(preset)), today];
}

function pickDay(day) {
  if (!weekly.pick) {
    // The first click chooses one day; the second one makes it a range.
    setRange(day, day);
    weekly.pick = day;
    renderCalendar();
  } else {
    setRange(weekly.pick, day);
  }
}

function shiftMonth(step) {
  const d = parseDay(`${weekly.month}-01`);
  d.setMonth(d.getMonth() + step);
  weekly.month = isoDay(d).slice(0, 7);
  renderCalendar();
}

function renderCalendar() {
  const first = parseDay(`${weekly.month}-01`);
  const lead = (first.getDay() + 6) % 7;
  const daysInMonth = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  const weekdays = Array.from({ length: 7 }, (_, i) => new Date(2024, 0, 1 + i).toLocaleDateString(LOCALE, { weekday: "short" }));
  const cells = Array.from({ length: lead }, () => "<span></span>");
  for (let n = 1; n <= daysInMonth; n++) {
    const day = `${weekly.month}-${String(n).padStart(2, "0")}`;
    const news = weekly.days[day] || 0;
    const cls = ["cal-day"];
    if (news) cls.push("has-news");
    if (day >= weekly.from && day <= weekly.to) cls.push("in-range");
    if (day === weekly.from || day === weekly.to) cls.push("edge");
    if (day === weekly.today) cls.push("today");
    const title = news ? t("weekly.day_news", { n: news }) : t("weekly.legend_empty");
    cells.push(`<button class="${cls.join(" ")}" data-day="${day}" title="${esc(title)}"${day > weekly.today ? " disabled" : ""}>${n}</button>`);
  }
  const nextDisabled = weekly.month >= weekly.today.slice(0, 7) ? " disabled" : "";
  $("#digest-cal").innerHTML = `<div class="cal-head">
      <button class="icon-btn" data-cal-step="-1" title="${esc(t("weekly.prev"))}"><i data-lucide="chevron-left"></i></button>
      <span>${esc(`${first.toLocaleDateString(LOCALE, { month: "long" })} ${first.getFullYear()}`)}</span>
      <button class="icon-btn" data-cal-step="1" title="${esc(t("weekly.next"))}"${nextDisabled}><i data-lucide="chevron-right"></i></button>
    </div>
    <div class="cal-grid">${weekdays.map(w => `<span class="cal-wd">${esc(w)}</span>`).join("")}${cells.join("")}</div>`;
  const news = rangeNews(weekly.from, weekly.to);
  $("#digest-range").innerHTML = `<b>${esc(fmtDayRange(weekly.from, weekly.to))}</b>
    <div class="muted">${esc(weekly.pick ? t("weekly.pick_end") : news ? t("weekly.range_news", { n: news }) : t("weekly.no_news"))}</div>`;
  $$("#view-digest [data-preset]").forEach(b => {
    const [from, to] = presetRange(b.dataset.preset);
    b.classList.toggle("active", from === weekly.from && to === weekly.to);
  });
  updateBuildButton();
  icons();
}

function updateBuildButton() {
  const btn = $("#btn-digest-build");
  const report = weekly.data?.report && weekly.data.date_from === weekly.from && weekly.data.date_to === weekly.to;
  const [icon, label] = !report ? ["sparkles", "weekly.build"]
    : weekly.shown === rangeKey() ? ["rotate-cw", "weekly.rebuild"] : ["eye", "weekly.show"];
  btn.disabled = Boolean(weekly.data?.running);
  btn.innerHTML = `<i data-lucide="${icon}"></i><span>${esc(t(label))}</span>`;
}

async function loadWeekly() {
  clearTimeout(weekly.timer);
  const [from, to] = [weekly.from, weekly.to];
  try {
    const data = await api("GET", `/api/weekly?date_from=${from}&date_to=${to}`);
    if (from !== weekly.from || to !== weekly.to) return;  // another period was chosen meanwhile
    const loaded = weekly.data?.loading && !data.loading;
    weekly.data = data;
    if (loaded) {  // the missing days were read from the channels: show them green
      await loadArchiveDays();
      renderCalendar();
    }
  } catch (e) {
    weekly.error = e.message;
  }
  renderWeekly();
  if (weekly.data?.running && !$("#view-digest").classList.contains("hidden")) weekly.timer = setTimeout(loadWeekly, WEEKLY_POLL_MS);
}

async function buildWeekly() {
  weekly.error = null;
  const saved = weekly.data?.report && weekly.data.date_from === weekly.from && weekly.data.date_to === weekly.to;
  if (saved && weekly.shown !== rangeKey()) {  // a saved digest: the first press only shows it
    weekly.shown = rangeKey();
    return renderWeekly();
  }
  weekly.shown = rangeKey();
  try {
    weekly.data = await api("POST", "/api/weekly", { date_from: weekly.from, date_to: weekly.to });
  } catch (e) {
    weekly.error = e.message;
  }
  renderWeekly();
  if (weekly.data?.running) {
    clearTimeout(weekly.timer);
    weekly.timer = setTimeout(loadWeekly, WEEKLY_POLL_MS);
  }
}

function renderSaved() {
  const saved = weekly.data?.saved || [];
  $("#digest-saved").classList.toggle("hidden", !saved.length);
  $("#digest-saved").innerHTML = saved.length ? `<div class="digest-saved-head">${esc(t("weekly.saved"))}</div>
    <div class="digest-saved-list">${saved.map(s => {
      const active = s.date_from === weekly.from && s.date_to === weekly.to ? " active" : "";
      return `<button class="btn small ghost${active}" data-saved="${s.date_from}/${s.date_to}" title="${esc(t("weekly.saved_shifts", { n: s.shifts }))}">${esc(fmtDayRange(s.date_from, s.date_to))}</button>`;
    }).join("")}</div>` : "";
}

function renderWeekly() {
  const d = weekly.data;
  const shown = weekly.shown === rangeKey();
  const report = shown ? d?.report : null;
  const error = weekly.error || (shown ? d?.error : null);
  const parts = [];
  if (d?.running) {
    const b = d.building;
    parts.push(`<div class="callout"><i data-lucide="loader-circle" class="spin"></i><div>
      <b>${esc(d.loading ? t("weekly.loading_tg", { n: d.missing })
        : t("weekly.building", { from: fmtDay(b.date_from), to: fmtDay(b.date_to), done: d.done, total: d.total }))}</b>
      <div class="muted">${esc(t("weekly.building_hint"))}</div></div></div>`);
  } else if (error) {
    parts.push(`<div class="weekly-state"><i data-lucide="circle-alert"></i><span>${esc(error)}</span></div>`);
  }
  if (report) {
    const meta = t("weekly.meta", {
      from: fmtUnix(report.period_from, { day: "numeric", month: "long" }),
      to: fmtUnix(report.period_to - 1, { day: "numeric", month: "long" }),
      news: report.news_count,
      at: fmtUnix(report.created_at, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
    });
    parts.push(`<div class="weekly-meta"><span class="muted">${esc(meta)}</span></div>`);
    parts.push(report.shifts.map((x, n) => `<section class="weekly-shift">
      <h4><span class="weekly-n">${n + 1}</span><span>${esc(x.title)}</span>${x.facts?.length ? `<button class="btn small ghost text-btn weekly-ai" type="button" data-shift-ai="${n}" title="${esc(t("weekly.ai_prompt_hint"))}"><i data-lucide="clipboard-copy"></i><span>${esc(t("post.ai_prompt"))}</span></button>` : ""}</h4>
      ${x.summary ? `<p class="weekly-summary">${esc(x.summary)}</p>` : ""}
      ${x.facts?.length ? `<ul class="weekly-facts">${x.facts.map((f, i) => `<li><button class="weekly-fact" data-fact="${n}/${i}" aria-haspopup="dialog" title="${esc(t("weekly.fact_open"))}">${esc(f)}</button></li>`).join("")}</ul>` : ""}
      <div class="weekly-impact">
        ${WEEKLY_HORIZONS.filter(h => x[h.key]).map(h => `<div class="weekly-horizon">
          <div class="weekly-horizon-head"><i data-lucide="${h.icon}"></i>${esc(t(`weekly.${h.key}`))}</div>
          <div>${esc(x[h.key])}</div></div>`).join("")}
      </div>
      ${x.personal ? `<div class="weekly-personal">
        <div class="weekly-personal-head"><i data-lucide="user-round"></i>${esc(t("weekly.personal"))}</div>
        <div>${esc(x.personal)}</div>
      </div>` : ""}
      ${x.actions?.length ? `<div class="weekly-actions">
        <div class="weekly-actions-head"><i data-lucide="list-checks"></i>${esc(t("weekly.actions"))}</div>
        <ul>${x.actions.map(a => `<li><i data-lucide="circle-check"></i><span>${esc(a)}</span></li>`).join("")}</ul>
      </div>` : ""}</section>`).join(""));
    if (report.noise) parts.push(`<p class="weekly-noise"><i data-lucide="filter-x"></i><span><b>${esc(t("weekly.noise"))}:</b> ${esc(report.noise)}</span></p>`);
  } else if (shown && d && !d.running && !error) {
    parts.push(`<div class="weekly-state"><i data-lucide="info"></i><span>${esc(t("weekly.empty"))}</span></div>`);
  }
  const body = $("#weekly-body");
  body.innerHTML = parts.join("");
  body.classList.toggle("hidden", !parts.length);
  renderSaved();
  updateBuildButton();
  icons();
}

function bindDigestView() {
  $("#btn-digest-build").onclick = buildWeekly;
  $("#view-digest").addEventListener("click", e => {
    const day = e.target.closest("[data-day]");
    if (day && !day.disabled) return pickDay(day.dataset.day);
    const step = e.target.closest("[data-cal-step]");
    if (step && !step.disabled) return shiftMonth(Number(step.dataset.calStep));
    const preset = e.target.closest("[data-preset]");
    if (preset) return setRange(...presetRange(preset.dataset.preset));
    const saved = e.target.closest("[data-saved]");
    if (saved) return setRange(...saved.dataset.saved.split("/"), true, true);
    const fact = e.target.closest("[data-fact]");
    if (fact) return openFact(...fact.dataset.fact.split("/").map(Number));
    const ai = e.target.closest("[data-shift-ai]");
    if (ai && !ai.disabled) copyShiftPrompt(ai);
  });
}

function newsModalTitle(icon, text, cls) {
  const title = $("#news-modal .news-modal-title");
  title.className = `news-modal-title ${cls}`;
  title.innerHTML = `<i data-lucide="${icon}"></i> <span>${esc(text)}</span>`;
}

function showNewsModal(html) {
  $("#news-body").innerHTML = html;
  $("#news-modal").classList.remove("hidden");
  $("#news-body").scrollTop = 0;
  icons();
}

/* Archived news shown in the window, by "a<id>": a feed-like item, so "AI" and "Translate" work on it too. */
const archiveItems = new Map();

function archiveItem(news) {
  const key = `a${news.id}`;
  if (!archiveItems.has(key)) {
    archiveItems.set(key, {
      ...news, id: key, newsId: news.id, archive: true, merged_text: news.text,
      posted_at: new Date(news.posted_at * 1000).toISOString(), textMode: null,
    });
  }
  return archiveItems.get(key);
}

function archivePost(news) {
  const item = archiveItem(news);
  const channelSub = item.channel_username ? `@${esc(item.channel_username)} · ` : "";
  return `<article class="source-post" data-item="${item.id}">
    <div class="post-head">
      ${avatar(item.channel_avatar, item.channel_title)}
      <div>
        <div class="post-channel">${esc(item.channel_title)}</div>
        <div class="post-time"><i data-lucide="clock"></i>${channelSub}${fmtDateTime(item.posted_at)}</div>
      </div>
      <div class="post-actions">
        ${textButtons(item)}
        <a class="icon-btn post-link" href="${esc(item.link)}" target="_blank" rel="noopener noreferrer" title="${esc(t("post.open_tg"))}"><i data-lucide="external-link"></i></a>
      </div>
    </div>
    ${postText(item)}
    ${alsoIn(item.also_in)}
  </article>`;
}

/* The archived news behind a fact of the digest of a period, found by the fact's words. */
let factToken = 0;
async function openFact(shiftIndex, factIndex) {
  const report = weekly.data?.report;
  const shift = report?.shifts[shiftIndex];
  const fact = shift?.facts?.[factIndex];
  if (!fact) return;
  const token = ++factToken;
  newsModalTitle("newspaper", fact, "is-fact");
  showNewsModal(`<div class="weekly-state"><i data-lucide="loader-circle" class="spin"></i><span>${esc(t("weekly.fact_loading"))}</span></div>`);
  let html;
  try {
    // Digests built since facts cite their news carry the ids; older ones are matched by the fact's words.
    const ids = shift.fact_news?.[factIndex] || [];
    const q = ids.length ? new URLSearchParams(ids.map(id => ["ids", id]))
      : new URLSearchParams({ fact, context: shift.title, period_from: report.period_from, period_to: report.period_to });
    const { news } = await api("GET", `/api/weekly/news?${q}`);
    html = news.length
      ? `<div class="fact-news">${news.map(archivePost).join("")}</div>`
      : `<div class="weekly-state"><i data-lucide="search-x"></i><span>${esc(t("weekly.fact_none"))}</span></div>`;
  } catch (e) {
    html = `<div class="weekly-state"><i data-lucide="circle-alert"></i><span>${esc(e.message)}</span></div>`;
  }
  if (token !== factToken || $("#news-modal").classList.contains("hidden")) return;
  showNewsModal(html);
}

/* "Copy for AI" on a point of the digest: a prompt with the point and all the news behind its facts. */
async function shiftNews(report, shift) {
  if (shift.newsCache) return shift.newsCache;
  const lists = await Promise.all(shift.facts.map((fact, i) => {
    const ids = shift.fact_news?.[i] || [];
    const q = ids.length ? new URLSearchParams(ids.map(id => ["ids", id]))
      : new URLSearchParams({ fact, context: shift.title, period_from: report.period_from, period_to: report.period_to });
    return api("GET", `/api/weekly/news?${q}`).then(r => r.news);
  }));
  const seen = new Set();
  shift.newsCache = lists.flat().filter(news => !seen.has(news.id) && seen.add(news.id));
  return shift.newsCache;
}

function shiftPrompt(shift, news) {
  const head = [shift.title, shift.summary].filter(Boolean).join("\n");
  const body = news.map((x, i) => {
    const source = [x.channel_title, fmtDateTime(new Date(x.posted_at * 1000).toISOString()), x.link].filter(Boolean).join(" · ");
    return `[${i + 1}] ${source}\n"""\n${(x.text || "").trim()}\n"""`;
  }).join("\n\n");
  return t("weekly.ai_prompt_text", { topic: head, news: body });
}

async function copyShiftPrompt(button) {
  const report = weekly.data?.report;
  const shift = report?.shifts[Number(button.dataset.shiftAi)];
  if (!shift) return;
  await withBusy(button, async () => {
    button.classList.add("loading");
    try {
      const news = await shiftNews(report, shift);
      if (!news.length) throw new Error(t("weekly.fact_none"));
      await copyText(shiftPrompt(shift, news));
      toast(t("ai_prompt.copied"), "success");
    } finally {
      button.classList.remove("loading");
    }
  });
}

/* The full news in a window; opening it counts as reading it. */
function openNews(id) {
  const item = findItem(id);
  if (!item) return;
  const media = item.media || [];
  const channelSub = item.channel_username ? `@${esc(item.channel_username)} · ` : "";
  noteOpened(item);
  newsModalTitle("flame", t("highlights.title"), "");
  showNewsModal(`
    <article class="source-post" data-item="${item.id}">
      <div class="post-head">
        ${avatar(item.channel_avatar, item.channel_title)}
        <div>
          <div class="post-channel">${esc(item.channel_title)}</div>
          <div class="post-time"><i data-lucide="clock"></i>${channelSub}${fmtDateTime(item.posted_at)}</div>
        </div>
        <div class="post-actions">
          ${item.text_html || item.merged_text ? textButtons(item) : ""}
          ${item.link ? `<a class="icon-btn post-link" href="${esc(item.link)}" target="_blank" rel="noopener noreferrer" title="${esc(t("post.open_tg"))}"><i data-lucide="external-link"></i></a>` : ""}
        </div>
      </div>
      ${media.length ? `<div class="source-media">${media.map(m => mediaTile(m, item.link)).join("")}</div>` : ""}
      ${postText(item)}
      ${item.sources?.length > 1 ? alsoIn(item.sources.map(src => ({ channel: src.channel, link: src.link }))) : alsoIn(item.also_in)}
    </article>`);
  const card = $(`#feed > .post[data-item="${item.id}"]`);
  if (card && !item.seen) markSeen(item.id, card);
}

function closeNews() {
  $("#news-modal").classList.add("hidden");
}

/* ---------------- feed: "seen" marks ---------------- */

const SEEN_VISIBLE_SHARE = 0.6;  // part of the card (or of the screen for tall cards) that must be visible
const SEEN_DELAY_MS = 1000;      // ...for this long
const SEEN_FLUSH_MS = 1500;

const seen = { observer: null, timers: new Map(), queue: new Set(), flushTimer: null };

function observeSeen() {
  seen.observer?.disconnect();
  seen.timers.forEach(clearTimeout);
  seen.timers.clear();
  if (!("IntersectionObserver" in window)) return;
  seen.observer = new IntersectionObserver(onSeenIntersect, { threshold: [0, 0.2, 0.4, 0.6, 0.8, 1] });
  for (const card of $$("#feed > .post[data-item]")) {
    const item = findItem(card.dataset.item);
    if (item && !item.seen) seen.observer.observe(card);
  }
}

function onSeenIntersect(entries) {
  for (const e of entries) {
    const id = Number(e.target.dataset.item);
    const share = Math.max(e.intersectionRatio, e.intersectionRect.height / window.innerHeight);
    if (e.isIntersecting && share >= SEEN_VISIBLE_SHARE) {
      if (!seen.timers.has(id)) {
        seen.timers.set(id, setTimeout(() => markSeen(id, e.target), SEEN_DELAY_MS));
      }
    } else if (seen.timers.has(id)) {
      clearTimeout(seen.timers.get(id));
      seen.timers.delete(id);
    }
  }
}

function markSeen(id, card) {
  seen.timers.delete(id);
  seen.observer?.unobserve(card);
  const item = findItem(id);
  if (item) item.seen = true;
  updateNewsCount(state.unread - 1);
  state.seenNow.add(id);
  seen.queue.add(id);
  const pending = pendingSeen();
  pending.add(id);
  savePendingSeen(pending);
  clearTimeout(seen.flushTimer);
  seen.flushTimer = setTimeout(flushSeen, SEEN_FLUSH_MS);
}

/* Seen marks the server has not confirmed yet: a reload or a server restart must not lose them. */
const SEEN_PENDING_KEY = "seenPending";

function pendingSeen() {
  try { return new Set(JSON.parse(localStorage.getItem(SEEN_PENDING_KEY) || "[]")); } catch { return new Set(); }
}

function savePendingSeen(ids) {
  if (ids.size) localStorage.setItem(SEEN_PENDING_KEY, JSON.stringify([...ids]));
  else localStorage.removeItem(SEEN_PENDING_KEY);
}

function confirmSeen(item_ids) {
  const pending = pendingSeen();
  item_ids.forEach(id => pending.delete(id));
  savePendingSeen(pending);
}

function flushSeen(beacon = false) {
  clearTimeout(seen.flushTimer);
  if (!seen.queue.size) return;
  const item_ids = [...seen.queue];
  seen.queue.clear();
  const body = JSON.stringify({ item_ids });
  // A beacon is not confirmed: its marks stay pending and go again on the next load.
  if (beacon && navigator.sendBeacon) {
    navigator.sendBeacon("/api/items/seen", new Blob([body], { type: "application/json" }));
    return;
  }
  api("POST", "/api/items/seen", { item_ids })
    .then(() => confirmSeen(item_ids))
    .catch(() => item_ids.forEach(id => seen.queue.add(id)));
}

/* Before the feed loads: a beacon sent on reload may reach the server after the feed request. */
async function resendPendingSeen() {
  const item_ids = [...pendingSeen()];
  if (!item_ids.length) return;
  try {
    await api("POST", "/api/items/seen", { item_ids });
    confirmSeen(item_ids);
  } catch { /* stays pending for the next load */ }
}

function hideReason(item) {
  if (item.mark === "disliked" && !item.rule_id) return `
    <div class="hide-reason">
      <i data-lucide="thumbs-down"></i>
      <span class="grow">${esc(t("mark.disliked"))}</span>
      <button class="btn small" data-unmark="${item.id}"><i data-lucide="undo-2"></i>${esc(t("common.undo"))}</button>
    </div>`;
  const reason = item.rule_text || item.reason || t("hide.default_reason");
  const review = item.rule_id && item.rule_needs_review ? `
    <div class="rule-review">
      <i data-lucide="lightbulb"></i>
      <span class="grow">${esc(t("hide.review", { times: times(item.rule_false_hides) }))}</span>
      <button class="btn small" data-rule-edit="${item.rule_id}"><i data-lucide="pencil"></i>${esc(t("common.edit"))}</button>
      ${item.rule_active ? `<button class="btn small" data-rule-off="${item.rule_id}"><i data-lucide="power"></i>${esc(t("common.disable"))}</button>` : ""}
    </div>` : "";
  return `
    <div class="hide-reason">
      <i data-lucide="eye-off"></i>
      <span class="grow">${esc(reason)}${item.rule_id && !item.rule_active ? ` <span class="muted">${esc(t("hide.rule_off"))}</span>` : ""}</span>
      <button class="btn small" data-restore="${item.id}"><i data-lucide="undo-2"></i>${esc(t("hide.restore"))}</button>
    </div>${review}`;
}

/* A picture opens in the lightbox; a video plays in place (only its thumbnail is kept). */
function mediaTile(m, postLink, withBadge = false) {
  const badge = withBadge && KINDS_WITH_BADGE.has(m.kind)
    ? `<span class="media-badge"><i data-lucide="${m.kind === "video" ? "play" : m.kind === "preview" ? "link" : "file"}"></i>${esc(t(`kind.${m.kind}`))}</span>`
    : "";
  const img = `<img src="${esc(m.url)}" alt="" loading="lazy">`;
  const link = m.kind === "video" ? m.link || postLink : "";
  if (link) {
    return `<a class="m is-video" href="${esc(link)}" data-video="${esc(link)}" data-poster="${esc(m.url)}" target="_blank" rel="noopener noreferrer" title="${esc(t("post.play"))}">${img}<span class="play-overlay"><i data-lucide="play"></i></span>${badge}</a>`;
  }
  return `<div class="m" data-full="${esc(m.url)}">${img}${badge}</div>`;
}

/* With no picture left the "AI" and "Translate" buttons move from over the pictures to the header. */
function dropBrokenMedia(img) {
  const media = img.closest(".post-media");
  img.closest(".m").remove();
  if (media.querySelector(".m")) return;
  const card = media.closest("[data-item]");
  const item = card && findItem(card.dataset.item);
  const actions = media.querySelector(".media-actions");
  media.remove();
  if (item && actions) {
    $(".post-actions", card)?.insertAdjacentHTML("afterbegin", textButtons(item));
    icons();
  }
}

function openLightbox(el) {
  $("#lightbox img").src = el.dataset.full;
  $("#lightbox").classList.remove("hidden");
}

/* A video plays in place of its thumbnail, streamed from Telegram. Ctrl/Cmd-click keeps the plain link to Telegram. */
function playInline(el, e) {
  if (e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault();
  const tile = document.createElement("div");
  tile.className = "m is-video playing";
  const video = document.createElement("video");
  Object.assign(video, { controls: true, autoplay: true, playsInline: true, poster: el.dataset.poster || "" });
  video.src = `/api/video?link=${encodeURIComponent(el.dataset.video)}`;
  video.onerror = () => toast(t("video.failed"), "error");
  tile.append(video);
  el.replaceWith(tile);
}

function openMedia(e) {
  const video = e.target.closest("[data-video]");
  if (video) return playInline(video, e);
  const picture = e.target.closest("[data-full]");
  if (picture) openLightbox(picture);
}

function renderPost(item) {
  const media = item.media || [];
  const cls = media.length === 1 ? "n1" : media.length === 2 ? "n2" : media.length === 3 ? "n3" : "many";
  const mediaHtml = media.length ? `<div class="post-media ${cls}">${media.map(m => mediaTile(m, item.link, true)).join("")}${item.text_html || item.merged_text ? `<div class="media-actions">${textButtons(item, true)}</div>` : ""}</div>` : "";
  const channelSub = item.channel_username ? `@${esc(item.channel_username)} · ` : "";
  return `
    <article class="card post${item.hidden ? " is-hidden" : ""}" data-item="${item.id}">
      <div class="post-head">
        ${avatar(item.channel_avatar, item.channel_title)}
        <div>
          <div class="post-channel">${esc(item.channel_title)}${item.explored && !item.hidden ? ` <span class="badge accent" title="${esc(t("mark.explored_title"))}">${esc(t("mark.explored"))}</span>` : ""}</div>
          <div class="post-time"><i data-lucide="clock"></i>${channelSub}${fmtDateTime(item.posted_at)}</div>
        </div>
        <div class="post-actions">
          ${(item.text_html || item.merged_text) && !media.length ? textButtons(item) : ""}
          ${item.hidden ? "" : learning() ? markButtons(item) : `<button class="btn ghost small dislike-btn" data-dislike="${item.id}" title="${esc(t("post.dislike"))}" aria-haspopup="menu"><i data-lucide="eye-off"></i><span>${esc(t("post.dislike"))}</span></button>`}
          <a class="icon-btn post-link" href="${esc(item.link)}" target="_blank" rel="noopener noreferrer" title="${esc(t("post.open_tg"))}"><i data-lucide="external-link"></i></a>
        </div>
      </div>
      ${item.hidden ? hideReason(item) : isErrorReason(item.reason) ? `<div class="hide-reason"><i data-lucide="circle-alert"></i>${esc(item.reason)}</div>` : ""}
      ${mediaHtml}
      ${postText(item)}
      ${item.sources?.length > 1 ? sourcesButton(item) : alsoIn(item.also_in)}
    </article>`;
}

/* ---------------- feed: "Not interesting" / "More like this" (filter systems 2.0–4.0 learn from the marks) ---------------- */

const RULES_SYSTEM = "1.0";
const FILTER_SYSTEMS = ["1.0", "2.0", "3.0", "4.0"];

/* The feed was built by a system that learns from marks. */
function learning() {
  const system = state.current?.digest?.system;
  return !!system && system !== RULES_SYSTEM;
}

function markButtons(item) {
  const liked = item.mark === "liked";
  return `<button class="icon-btn like-btn${liked ? " active" : ""}" data-like="${item.id}" aria-pressed="${liked}" title="${esc(t("mark.like"))}"><i data-lucide="thumbs-up"></i></button>
    <button class="btn ghost small dislike-btn" data-not-interesting="${item.id}" title="${esc(t("mark.dislike"))}"><i data-lucide="thumbs-down"></i><span>${esc(t("mark.dislike"))}</span></button>`;
}

async function putMark(item, mark) {
  await api("PUT", `/api/items/${item.id}/mark`, { mark });
  const hidden = mark === "disliked";
  if (hidden !== !!item.hidden && state.current?.digest) {
    const d = state.current.digest;
    d.hidden += hidden ? 1 : -1;
    d.shown -= hidden ? 1 : -1;
    renderDigestMeta(d);
    icons();
  }
  item.mark = mark;
  item.hidden = hidden;
}

/* One click and on with the feed: the card folds into a line with "Undo". */
async function notInteresting(button) {
  const item = findItem(button.dataset.notInteresting);
  const card = button.closest(".post");
  if (!item || !card) return;
  await withBusy(button, async () => {
    await putMark(item, "disliked");
    if (!item.seen) markSeen(item.id, card);
    const text = (item.merged_text || card.querySelector(".post-text")?.textContent || "").trim().replace(/\s+/g, " ");
    await animateOut(item.id);
    card.outerHTML = `
      <div class="card marked-line" data-item="${item.id}">
        <i data-lucide="thumbs-down"></i>
        <span class="grow">${esc(t("mark.noted"))} <span class="muted">${esc(text.slice(0, 120))}</span></span>
        <button class="btn small ghost" data-unmark="${item.id}"><i data-lucide="undo-2"></i>${esc(t("common.undo"))}</button>
      </div>`;
    icons();
  });
}

async function unmark(button) {
  const item = findItem(button.dataset.unmark);
  const line = button.closest(".marked-line");
  if (!item) return;
  await withBusy(button, async () => {
    await putMark(item, null);
    if (!line) return reloadCurrent();  // from the "Hidden" block
    line.outerHTML = renderPost(item);
    icons();
  });
}

async function toggleLike(button) {
  const item = findItem(button.dataset.like);
  if (!item) return;
  await withBusy(button, async () => {
    await putMark(item, item.mark === "liked" ? null : "liked");
    const liked = item.mark === "liked";
    button.classList.toggle("active", liked);
    button.setAttribute("aria-pressed", liked);
  });
}

/* Opening a news in any way tells that it is interesting; no click of the user's own is needed. */
function noteOpened(item) {
  if (!item || item.archive || item.hidden || !learning() || ["liked", "opened", "restored"].includes(item.mark)) return;
  item.mark = "opened";
  api("PUT", `/api/items/${item.id}/mark`, { mark: "opened" }).catch(() => { item.mark = null; });
}

/* ---------------- feed: "Briefly" / "Translate" (LLM text in place of the post's own) ---------------- */

/* item.textMode: null (the post as is), "summary" or "translation". */
const TEXT_MODES = {
  summary: { key: "summary", label: "post.summary", back: "post.full", icon: "sparkles", backIcon: "align-left" },
  translation: { key: "translation", label: "post.translate", back: "post.original", icon: "languages", backIcon: "undo-2" },
};

/* onMedia: float over the bottom-right corner of the post's pictures instead of sitting in the header.
   "AI" opens on hover: "Briefly" and "Copy for AI"; "Translate" stays a button of its own. */
function textButtons(item, onMedia = false) {
  return aiMenu(item, onMedia) + textButton(item, "translation", onMedia);
}

function aiMenu(item, onMedia) {
  return `<div class="ai-menu${onMedia ? " on-media" : ""}">
      <button class="btn small text-btn ai-btn${onMedia ? " on-media" : " ghost"}" type="button" aria-haspopup="menu" title="AI"><i data-lucide="sparkles"></i><span>AI</span></button>
      <div class="ai-menu-list" role="menu">${aiMenuText(item)}<button class="ai-menu-item" type="button" role="menuitem" data-ai-prompt="${item.id}" title="${esc(t("post.ai_prompt_hint"))}"><i data-lucide="clipboard-copy"></i><span>${esc(t("post.ai_prompt"))}</span></button></div>
    </div>`;
}

/* "Briefly" in the AI menu: turns into "Full text" while the summary is shown. */
function aiMenuText(item) {
  const m = TEXT_MODES.summary;
  const active = item.textMode === "summary";
  return `<button class="ai-menu-item" type="button" role="menuitem" data-text-mode="summary" data-item-id="${item.id}"><i data-lucide="${active ? m.backIcon : m.icon}"></i><span>${esc(t(active ? m.back : m.label))}</span></button>`;
}

function textButton(item, mode, onMedia) {
  const m = TEXT_MODES[mode];
  const active = item.textMode === mode;
  const label = t(active ? m.back : m.label);
  return `<button class="btn small text-btn${onMedia ? " on-media" : " ghost"}" data-text-mode="${mode}" data-item-id="${item.id}" title="${esc(label)}"><i data-lucide="${active ? m.backIcon : m.icon}"></i><span>${esc(label)}</span></button>`;
}

function postText(item) {
  if (item.textMode === "summary") return `<div class="post-text is-summary">${esc(item.summary)}</div>`;
  if (item.textMode === "translation") return `<div class="post-text is-summary">${esc(item.translation)}</div>`;
  if (item.merged_text) return `<div class="post-text is-merged">${esc(item.merged_text)}</div>`;
  return `<div class="post-text">${sanitize(item.text_html)}</div>`;
}

/* A translation made in another UI language is made again. */
function hasModeText(item, mode) {
  if (mode === "translation") return !!item.translation && item.translation_lang === LANG;
  return !!item.summary;
}

async function toggleTextMode(button) {
  const item = findItem(button.dataset.itemId);
  const mode = button.dataset.textMode;
  if (!item) return;
  // In the AI menu the spinner goes on the "AI" button: the menu closes once the mouse leaves it.
  const spinner = button.closest(".ai-menu")?.querySelector(".ai-btn") || button;
  if (button.closest(".ai-menu")) document.activeElement?.blur();
  if (item.textMode !== mode && !hasModeText(item, mode)) {
    await withBusy(button, async () => {
      spinner.classList.add("loading");
      try {
        const base = item.archive ? `/api/archive/news/${item.newsId}` : `/api/items/${item.id}`;
        if (mode === "summary") {
          item.summary = (await api("POST", `${base}/summary`)).summary;
        } else {
          item.translation = (await api("POST", `${base}/translate`)).translation;
          item.translation_lang = LANG;
        }
      } finally {
        spinner.classList.remove("loading");
      }
    });
    if (!hasModeText(item, mode)) return;
  }
  item.textMode = item.textMode === mode ? null : mode;
  if (item.textMode === "summary") noteOpened(item);
  // The same news may be shown twice: in the feed and in the window.
  for (const card of $$(`[data-item="${item.id}"]`)) {
    const text = $(".post-text", card);
    if (text) text.outerHTML = postText(item);
    for (const b of card.querySelectorAll("[data-text-mode]")) {
      b.outerHTML = b.closest(".ai-menu") ? aiMenuText(item) : textButton(item, b.dataset.textMode, b.classList.contains("on-media"));
    }
  }
  icons();
}

/* ---------------- feed: "Copy for AI" (a prompt with the news to paste into any AI chat and add a question) ---------------- */

function aiPrompt(item) {
  const box = document.createElement("div");
  box.innerHTML = item.merged_text ? esc(item.merged_text) : sanitize(item.text_html);
  const source = [item.channel_title, fmtDateTime(item.posted_at), item.link].filter(Boolean).join(" · ");
  return t("ai_prompt.text", { source, text: box.textContent.trim() });
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // No Clipboard API (not a secure context or no permission): the old way.
    const area = Object.assign(document.createElement("textarea"), { value: text });
    area.style.cssText = "position:fixed;opacity:0";
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) throw new Error(t("ai_prompt.failed"));
  }
}

async function copyAiPrompt(button) {
  document.activeElement?.blur();
  const item = findItem(button.dataset.aiPrompt);
  if (!item) return;
  try {
    await copyText(aiPrompt(item));
    noteOpened(item);
    toast(t("ai_prompt.copied"), "success");
  } catch (e) {
    toast(e.message, "error");
  }
}

/* ---------------- feed: news combined from several channels ---------------- */

function sourcesButton(item) {
  const names = [...new Set(item.sources.map(src => src.channel))].join(", ");
  return `<button class="sources-btn" data-sources="${item.id}" aria-haspopup="dialog">
      <i data-lucide="layers"></i>
      <span class="sources-label">${esc(t("post.sources", { n: item.sources.length }))}</span>
      <span class="sources-names">${esc(names)}</span>
      <i data-lucide="chevron-right" class="sources-chev"></i>
    </button>`;
}

function renderSource(src) {
  const media = src.media || [];
  const channelSub = src.username ? `@${esc(src.username)} · ` : "";
  return `
    <article class="source-post">
      <div class="post-head">
        ${avatar(src.avatar, src.channel)}
        <div>
          <div class="post-channel">${esc(src.channel)}</div>
          <div class="post-time"><i data-lucide="clock"></i>${channelSub}${fmtDateTime(src.posted_at)}</div>
        </div>
        <div class="post-actions">
          ${src.link ? `<a class="icon-btn post-link" href="${esc(src.link)}" target="_blank" rel="noopener noreferrer" title="${esc(t("post.open_tg"))}"><i data-lucide="external-link"></i></a>` : ""}
        </div>
      </div>
      ${media.length ? `<div class="source-media">${media.map(m => mediaTile(m, src.link)).join("")}</div>` : ""}
      <div class="post-text">${sanitize(src.text_html || "")}</div>
    </article>`;
}

function openSources(button) {
  const item = findItem(button.dataset.sources);
  if (!item?.sources?.length) return;
  noteOpened(item);
  $("#sources-body").innerHTML = item.sources.map(renderSource).join("");
  $("#sources-modal").classList.remove("hidden");
  $("#sources-body").scrollTop = 0;
  icons();
}

function closeSources() {
  $("#sources-modal").classList.add("hidden");
}

/* Channels whose copies of this news were removed as duplicates (digests made before news were combined). */
function alsoIn(copies) {
  if (!copies?.length) return "";
  const links = copies.map(c => `<a href="${esc(c.link)}" target="_blank" rel="noopener noreferrer">${esc(c.channel)}</a>`);
  return `<div class="also-in"><i data-lucide="copy"></i><span>${esc(t("post.also_in"))} ${links.join(", ")}</span></div>`;
}

function emptyState() {
  const s = state.status;
  if (s && !s.telegram.authorized) {
    return `<div class="card empty"><i data-lucide="send"></i><h3>${esc(t("empty.tg_title"))}</h3>
      <p>${esc(t("empty.tg_text"))}</p>
      <button class="btn primary" onclick="showView('settings','telegram')"><i data-lucide="settings"></i>${esc(t("empty.open_settings"))}</button></div>`;
  }
  if (s && !s.channels) {
    return `<div class="card empty"><i data-lucide="radio-tower"></i><h3>${esc(t("empty.ch_title"))}</h3>
      <p>${esc(t("empty.ch_text"))}</p>
      <button class="btn primary" onclick="showView('settings','channels')"><i data-lucide="plus"></i>${esc(t("empty.add_channels"))}</button></div>`;
  }
  return `<div class="card empty"><i data-lucide="sun"></i><h3>${esc(t("empty.welcome_title"))}</h3>
    <p>${esc(t("empty.welcome_text"))}</p></div>`;
}

/* ---------------- feed: "Don't show similar" ---------------- */

// diagnosis: why the item got into the feed (caught / relevance / missed);
// similar: an existing rule on the same topic; texts: text per mode —
// "profile" (a "doesn't concern me" line), "extend" the similar rule or create a "new" one; "hide" needs no text.
const dislike = { itemId: null, kind: null, token: 0, diagnosis: null, similar: null, mode: "new", texts: {} };
let refilterQueued = false;  // a fix was saved while the feed was being filtered: filter it again afterwards

function findItem(id) {
  if (String(id).startsWith("a")) return archiveItems.get(String(id));
  return state.current?.items.find(i => i.id === Number(id));
}

async function reloadCurrent() {
  const id = state.current?.digest?.id;
  await loadDigests();
  await loadDigest(id);
}

function openDislikeMenu(button) {
  const menu = $("#dislike-menu");
  if (!menu.classList.contains("hidden") && dislike.itemId === Number(button.dataset.dislike)) {
    closeDislikeMenu();
    return;
  }
  dislike.itemId = Number(button.dataset.dislike);
  menu.classList.remove("hidden");
  const r = button.getBoundingClientRect();
  const h = menu.offsetHeight, w = menu.offsetWidth;
  const top = r.bottom + 6 + h > window.innerHeight ? r.top - h - 6 : r.bottom + 6;
  menu.style.top = `${Math.max(8, top)}px`;
  menu.style.left = `${Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8))}px`;
  $("button", menu).focus();
}

function closeDislikeMenu() {
  $("#dislike-menu").classList.add("hidden");
}

function closeRuleModal() {
  dislike.token++;  // ignore a suggestion that arrives after closing
  $("#rule-modal").classList.add("hidden");
}

async function suggestRule() {
  const token = ++dislike.token;
  const body = $("#rule-body");
  body.innerHTML = `<p class="muted rule-loading"><i data-lucide="loader-circle" class="spin"></i> ${esc(t("rule.thinking"))}</p>`;
  icons();
  try {
    const r = await api("POST", `/api/items/${dislike.itemId}/suggest_rule`, { kind: dislike.kind });
    if (token !== dislike.token) return;
    const d = r.diagnosis;
    dislike.diagnosis = d;
    if (d?.cause === "caught") {
      dislike.mode = "hide";
      body.innerHTML = `
        <div class="callout"><i data-lucide="info"></i><p>${esc(t("diag.caught"))}${d.rules.map(x => `<br><b>${esc(x.rule)}</b>`).join("")}</p></div>
        <p class="muted">${esc(t("diag.caught_hint"))}</p>
        <div class="row end">
          <button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
          <button class="btn primary" id="rule-save"><i data-lucide="eye-off"></i><span>${esc(t("diag.hide"))}</span></button>
        </div>`;
      icons();
      $("#rule-save").focus();
      $("#rule-save").onclick = e => withBusy(e.currentTarget, saveRule);
      return;
    }
    dislike.similar = r.similar;
    dislike.texts = { profile: r.profile_note, new: r.text, extend: r.similar?.extended };
    const modes = [r.profile_note && "profile", r.similar && "extend", "new"].filter(Boolean);
    dislike.mode = modes[0];
    let why = "";
    if (d?.cause === "relevance" && d.rule) {
      why = `<div class="callout"><i data-lucide="user-round"></i><p>${esc(t("diag.relevance"))}<br><b>${esc(d.rule.rule)}</b>`
        + (d.reason ? `<br><span class="muted">${esc(t("diag.filter_reason", { reason: d.reason }))}</span>` : "") + `</p></div>`;
    } else if (r.similar) {
      why = `<div class="callout"><i data-lucide="copy"></i><p>${esc(t(d?.cause === "missed" ? "diag.missed_similar" : "rule.similar_found"))}<br><b>${esc(r.similar.rule)}</b></p></div>`;
    }
    const radios = modes.length > 1 ? `<div class="rule-modes">${modes.map((m, i) => `
        <label><input type="radio" name="rule-mode" value="${m}"${i ? "" : " checked"}> ${esc(t(`rule.mode_${m}`))}</label>`).join("")}
      </div>` : "";
    body.innerHTML = `${why}${radios}
      <p class="muted">${esc(t("rule.editable"))}</p>
      <textarea id="rule-text" rows="3">${esc(dislike.texts[dislike.mode])}</textarea>
      <div class="row end">
        <button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
        <button class="btn primary" id="rule-save"><i data-lucide="check"></i><span>${esc(t("common.save"))}</span></button>
      </div>`;
    icons();
    const text = $("#rule-text");
    $$("input[name=rule-mode]", body).forEach(radio => radio.onchange = () => {
      dislike.texts[dislike.mode] = text.value;  // keep edits when switching back
      dislike.mode = radio.value;
      text.value = dislike.texts[dislike.mode];
    });
    text.focus();
    text.setSelectionRange(text.value.length, text.value.length);
    text.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) $("#rule-save").click(); };
    $("#rule-save").onclick = e => withBusy(e.currentTarget, saveRule);
  } catch (e) {
    if (token !== dislike.token) return;
    body.innerHTML = `
      <div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>
      <div class="row end">
        <button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
        <button class="btn primary" id="rule-retry"><i data-lucide="refresh-cw"></i>${esc(t("common.retry"))}</button>
      </div>`;
    icons();
    $("#rule-retry").onclick = suggestRule;
  }
}

function chooseDislikeKind(kind) {
  closeDislikeMenu();
  if (!kind) return;
  dislike.kind = kind;
  $("#rule-modal").classList.remove("hidden");
  suggestRule();
}

function animateOut(itemId) {
  const card = $(`.post[data-item="${itemId}"]`);
  if (!card) return Promise.resolve();
  card.style.height = `${card.offsetHeight}px`;
  card.offsetHeight;  // reflow so the transition starts from the current height
  card.classList.add("leaving");
  return new Promise(resolve => setTimeout(resolve, 280));
}

async function saveRule() {
  const itemId = dislike.itemId, mode = dislike.mode;
  const text = mode === "hide" ? "" : $("#rule-text").value.trim();
  if (mode !== "hide" && !text) { toast(t("rule.empty"), "error"); return; }
  let r, done, undo;
  if (mode === "hide") {
    r = await api("POST", `/api/items/${itemId}/hide`, { rule_id: dislike.diagnosis.rule.id });
    done = "diag.hidden_toast";
    undo = { url: `/api/items/${itemId}/unhide`, body: {}, done: "diag.item_back" };
  } else if (mode === "profile") {
    r = await api("POST", `/api/items/${itemId}/not_relevant`, { rule_id: dislike.diagnosis.rule.id, note: text });
    done = "diag.profile_toast";
    undo = { url: `/api/items/${itemId}/unhide`, body: { previous_profile: r.previous_profile }, done: "diag.profile_undone" };
  } else {
    const extend_rule_id = mode === "extend" ? dislike.similar.id : null;
    r = await api("POST", "/api/filters/from_item", { item_id: itemId, kind: dislike.kind, text, extend_rule_id });
    done = extend_rule_id ? "rule.extended_toast" : "rule.hidden_toast";
    undo = {
      url: `/api/filters/${r.rule.id}/undo`, body: { item_id: itemId, previous_rule: r.previous_rule ?? null },
      done: extend_rule_id ? "rule.extend_undone" : "rule.undone",
    };
  }
  closeRuleModal();
  await animateOut(itemId);
  await reloadCurrent();
  toast(t(done), "success", {
    label: t("common.undo"),
    onClick: async () => {
      await api("POST", undo.url, undo.body);
      await reloadCurrent();
      toast(t(undo.done));
    },
  });
  if (r.refined) toast(t("diag.refined", { rule: r.rule.rule }), "info");
  if (r.caught === false) toast(t("diag.not_caught"), "error");
  autoRefilter();
}

/* After a fix, check the rest of the feed against it: similar news disappear without another click. */
async function autoRefilter() {
  const id = state.current?.digest?.id;
  const item_ids = (state.current?.items || []).filter(i => !i.hidden).map(i => i.id);
  if (!id || !item_ids.length) return;
  if (state.source) { refilterQueued = true; return; }
  try {
    await api("POST", `/api/digests/${id}/refilter`, { item_ids });
    attachProgress();
  } catch (e) {
    refilterQueued = true;  // something is running: try again when it ends
    const s = await refreshStatus();
    if (s?.digest.running && !state.source) attachProgress();
    else if (!s?.digest.running) { refilterQueued = false; toast(e.message, "error"); }
  }
}

async function restoreItem(button) {
  await withBusy(button, async () => {
    const id = Number(button.dataset.restore);
    const r = await api("POST", `/api/items/${id}/restore`);
    await animateOut(id);
    await reloadCurrent();
    toast(t("restore.done"), "success");
    if (r.rule?.needs_review && r.rule.active) openRuleReview(r.rule);
  });
}

/* Window with the rule that keeps hiding the wrong news: edit, keep or delete it right here. */
function openRuleReview(rule) {
  const body = $("#review-body");
  body.innerHTML = `
    <p class="muted">${esc(t("review.text", { times: times(rule.false_hides) }))}</p>
    <textarea id="review-text" rows="3">${esc(rule.rule)}</textarea>
    <div class="rule-meta">
      <span class="badge" title="${esc(t("filters.hits_title"))}"><i data-lucide="eye-off"></i>${esc(t("filters.hits", { n: rule.hits }))}</span>
      <span class="badge warn" title="${esc(t("filters.false_title"))}"><i data-lucide="undo-2"></i>${esc(t("filters.false", { n: rule.false_hides }))}</span>
    </div>
    <div class="row end">
      <button class="btn danger" id="review-del"><i data-lucide="trash-2"></i>${esc(t("common.delete"))}</button>
      <button class="btn" data-close><i data-lucide="check"></i>${esc(t("review.keep"))}</button>
      <button class="btn primary" id="review-save" disabled><i data-lucide="pencil"></i>${esc(t("common.save"))}</button>
    </div>`;
  $("#review-modal").classList.remove("hidden");
  icons();
  const text = $("#review-text");
  text.oninput = () => { $("#review-save").disabled = !text.value.trim() || text.value.trim() === rule.rule; };
  text.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !$("#review-save").disabled) $("#review-save").click(); };
  $("#review-save").onclick = e => withBusy(e.currentTarget, async () => {
    await api("PUT", `/api/filters/${rule.id}`, { rule: text.value });
    closeRuleReview();
    toast(t("filters.saved"), "success");
    await reloadCurrent();
  });
  $("#review-del").onclick = e => withBusy(e.currentTarget, async () => {
    if (!confirm(t("filters.delete_confirm"))) return;
    await api("DELETE", `/api/filters/${rule.id}`);
    closeRuleReview();
    toast(t("review.deleted"), "success");
    await reloadCurrent();
  });
}

function closeRuleReview() {
  $("#review-modal").classList.add("hidden");
}

async function editRule(button) {
  await withBusy(button, async () => openRuleReview(await api("GET", `/api/filters/${button.dataset.ruleEdit}`)));
}

async function disableRule(button) {
  await withBusy(button, async () => {
    await api("PATCH", `/api/filters/${button.dataset.ruleOff}`, { active: false });
    toast(t("rule.disabled"), "success");
    await reloadCurrent();
  });
}

/* ---------------- feed: building & progress ---------------- */

async function buildDigest() {
  const btn = $("#btn-build");
  await withBusy(btn, async () => {
    const body = { first_since: yesterdayStart().toISOString() };
    const picked = pickedPeriod();
    if (picked) Object.assign(body, { date_from: picked.from, date_to: picked.to });
    await api("POST", "/api/digest/start", body);
    attachProgress();
  });
}

async function refilterDigest(button) {
  const id = state.current?.digest?.id;
  if (!id) return;
  const item_ids = state.current.items.filter(i => !i.hidden).map(i => i.id);
  await withBusy(button, async () => {
    await api("POST", `/api/digests/${id}/refilter`, { item_ids });
    attachProgress();
  });
}

async function resetDigests(button) {
  if (!confirm(t("reset.confirm"))) return;
  await withBusy(button, async () => {
    await api("POST", "/api/digests/reset");
    state.current = null;
    toast(t("reset.done"), "success");
    await refreshStatus();
    await loadDigests();
    await loadDigest();
  });
}

function attachProgress() {
  if (state.source) state.source.close();
  $("#progress-card").classList.remove("hidden");
  $("#btn-build").disabled = true;
  $("#btn-reset").disabled = true;
  $("#btn-refilter").disabled = true;
  const source = new EventSource("/api/digest/progress");
  state.source = source;
  source.onmessage = ev => {
    const p = JSON.parse(ev.data);
    renderProgress(p);
    if (!p.running) {
      source.close();
      state.source = null;
      finishProgress(p);
    }
  };
  source.onerror = () => {
    source.close();
    state.source = null;
    setTimeout(async () => {
      const s = await refreshStatus();
      if (s?.digest.running) attachProgress(); else finishProgress(s?.digest);
    }, 1500);
  };
}

function renderProgress(p) {
  const fill = $("#bar-fill");
  let percent = 0;
  if (p.phase === "collecting") {
    $("#progress-phase").textContent = t("progress.channel", { n: Math.min(p.channels_done + 1, p.channels_total), total: p.channels_total });
    $("#bar-caption").textContent = p.current_channel ? t("progress.reading", { channel: p.current_channel }) : "";
    percent = p.channels_total ? (p.channels_done / p.channels_total) * 100 : 0;
    fill.classList.toggle("indeterminate", p.channels_done === 0);
  } else if (p.phase === "dedup") {
    $("#progress-phase").textContent = t("progress.dedup");
    $("#bar-caption").textContent = "";
    fill.classList.add("indeterminate");
  } else {
    const unique = p.total - p.duplicates;
    $("#progress-phase").textContent = t(p.llm_used ? "progress.filtering" : "progress.loading");
    $("#bar-caption").textContent = t("progress.of", { n: p.processed, total: unique });
    percent = unique ? (p.processed / unique) * 100 : 100;
    fill.classList.remove("indeterminate");
  }
  fill.style.width = `${percent}%`;
  $("#bar-percent").textContent = `${Math.floor(percent)}%`;
  $("#st-total").textContent = p.total;
  $("#st-processed").textContent = p.processed;
  // A learning system and deciding the feed anew judge all the news at once, at the very end: a zero would be false.
  const decided = p.shown + p.hidden > 0;
  $("#st-shown").textContent = decided ? p.shown : "—";
  $("#st-hidden").textContent = decided ? p.hidden : "—";
  // Duplicates are looked for once, after collecting; a re-filtering never looks for them.
  const deduped = !p.refilter && !["collecting", "dedup"].includes(p.phase);
  $("#st-duplicates").textContent = deduped ? p.duplicates : "—";
  $("#st-elapsed").textContent = fmtDuration(p.elapsed);
  $("#st-eta").textContent = fmtDuration(p.eta);
  $("#st-estimate").textContent = fmtDuration(p.estimated_total);
}

async function finishProgress(p) {
  $("#progress-card").classList.add("hidden");
  $("#btn-build").disabled = false;
  $("#btn-reset").disabled = false;
  $("#btn-refilter").disabled = false;
  if (p?.status === "done" && p.reranked) toast(t("refilter.reranked", { shown: newsCount(p.shown), hidden: p.hidden }), "success");
  else if (p?.status === "done" && p.refilter) toast(t("refilter.toast", { hidden: p.hidden }), "success");
  else if (p?.status === "done") toast(t("done.toast", { shown: newsCount(p.shown), hidden: p.hidden }), "success");
  else if (p?.status === "failed") toast(t("failed.toast", { error: p.error }), "error");
  else if (p?.status === "cancelled") toast(t(p.refilter ? "refilter.cancelled" : "cancelled.toast"), "info");
  await refreshStatus();
  await loadDigests();
  await loadDigest(p?.digest_id);
  if (refilterQueued) {
    refilterQueued = false;
    autoRefilter();
  }
}

/* ---------------- settings: telegram ---------------- */

async function renderTelegram() {
  const body = $("#tg-body");
  let s;
  try { s = await api("GET", "/api/telegram/status"); }
  catch (e) { body.innerHTML = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>`; icons(); return; }

  if (!s.configured) {
    body.innerHTML = `
      <div class="callout"><i data-lucide="key-round"></i><div>
        <p>${t("tg.need_keys", { link: `<a href="https://my.telegram.org/apps" target="_blank" rel="noopener">my.telegram.org/apps</a>` })}</p>
      </div></div>`;
  } else if (s.authorized) {
    body.innerHTML = `
      <div class="callout ok"><i data-lucide="circle-check"></i><div class="user-card">
        <div><p><b>${esc(s.user.name)}</b> ${s.user.username ? `<span class="muted">@${esc(s.user.username)}</span>` : ""}</p>
        <p class="muted">${esc(s.user.phone)} · <span class="badge ok"><i data-lucide="plug"></i>${esc(t("tg.connected"))}</span></p></div>
      </div></div>
      <div class="row"><button class="btn danger" id="tg-logout"><i data-lucide="log-out"></i>${esc(t("tg.logout"))}</button></div>`;
    $("#tg-logout").onclick = e => withBusy(e.currentTarget, async () => {
      if (!confirm(t("tg.logout_confirm"))) return;
      await api("POST", "/api/telegram/logout");
      toast(t("tg.logged_out"));
      await renderTelegram(); refreshStatus();
    });
  } else {
    const step = s.password_needed ? "password" : s.code_sent ? "code" : "phone";
    body.innerHTML = `
      ${s.error ? `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(s.error)}</p></div>` : ""}
      <p class="muted">${t("tg.login_hint")}</p>
      <div class="field">
        <label><i data-lucide="phone"></i> ${esc(t("tg.phone"))}</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="phone"></i><input id="tg-phone" placeholder="${s.phone_in_env ? esc(s.phone_hint) + " " + esc(t("tg.from_env")) : "+380…"}" ${s.phone_in_env ? "disabled" : ""}></div>
          <button class="btn ${step === "phone" ? "primary" : ""}" id="tg-send"><i data-lucide="message-square-code"></i>${esc(t(step === "phone" ? "tg.get_code" : "tg.resend"))}</button>
        </div>
      </div>
      ${step === "code" ? `
      <div class="field">
        <label>${esc(t("tg.code_label"))}</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="hash"></i><input id="tg-code" inputmode="numeric" autocomplete="one-time-code" placeholder="12345"></div>
          <button class="btn primary" id="tg-signin"><i data-lucide="log-in"></i>${esc(t("tg.sign_in"))}</button>
        </div>
      </div>` : ""}
      ${step === "password" ? `
      <div class="field">
        <label>${esc(t("tg.password_label"))}</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="lock"></i><input id="tg-password" type="password" autocomplete="current-password"></div>
          <button class="btn primary" id="tg-pass"><i data-lucide="log-in"></i>${esc(t("tg.confirm"))}</button>
        </div>
        <p class="muted">${t("tg.password_hint")}</p>
      </div>` : ""}`;

    $("#tg-send").onclick = e => withBusy(e.currentTarget, async () => {
      await api("POST", "/api/telegram/send_code", { phone: $("#tg-phone").value || null });
      toast(t("tg.code_sent"), "success");
      await renderTelegram();
      $("#tg-code")?.focus();
    });
    const signIn = e => withBusy(e.currentTarget || $("#tg-signin"), async () => {
      const r = await api("POST", "/api/telegram/sign_in", { code: $("#tg-code").value });
      if (!r.password_needed) toast(t("tg.connected_toast"), "success");
      await renderTelegram(); refreshStatus();
      $("#tg-password")?.focus();
    });
    if ($("#tg-signin")) {
      $("#tg-signin").onclick = signIn;
      $("#tg-code").onkeydown = e => { if (e.key === "Enter") $("#tg-signin").click(); };
    }
    if ($("#tg-pass")) {
      $("#tg-pass").onclick = e => withBusy(e.currentTarget, async () => {
        await api("POST", "/api/telegram/password", { password: $("#tg-password").value });
        toast(t("tg.connected_toast"), "success");
        await renderTelegram(); refreshStatus();
      });
      $("#tg-password").onkeydown = e => { if (e.key === "Enter") $("#tg-pass").click(); };
    }
  }
  icons();
}

/* ---------------- settings: channels ---------------- */

async function loadChannels() {
  const list = $("#channels-list");
  let channels;
  try { channels = await api("GET", "/api/channels"); }
  catch (e) { toast(e.message, "error"); return; }
  if (!channels.length) {
    list.innerHTML = `<div class="list-empty"><i data-lucide="radio-tower"></i>${esc(t("channels.empty"))}</div>`;
  } else {
    list.innerHTML = channels.map(c => `
      <div class="list-item${c.enabled ? "" : " disabled"}">
        ${avatar(c.avatar, c.title)}
        <div class="grow">
          <div class="title">${esc(c.title)}</div>
          <div class="sub">${c.username ? `@${esc(c.username)}` : esc(t("channels.private"))}</div>
        </div>
        <label class="switch" title="${esc(t(c.enabled ? "common.disable" : "common.enable"))}"><input type="checkbox" data-toggle="${c.id}" ${c.enabled ? "checked" : ""}><span class="slider"></span></label>
        <button class="icon-btn danger" data-del="${c.id}" title="${esc(t("common.delete"))}"><i data-lucide="trash-2"></i></button>
      </div>`).join("");
  }
  $$("[data-toggle]", list).forEach(el => el.onchange = async () => {
    try { await api("PATCH", `/api/channels/${el.dataset.toggle}`, { enabled: el.checked }); }
    catch (e) { toast(e.message, "error"); }
    loadChannels();
  });
  $$("[data-del]", list).forEach(el => el.onclick = () => withBusy(el, async () => {
    if (!confirm(t("channels.delete_confirm"))) return;
    await api("DELETE", `/api/channels/${el.dataset.del}`);
    loadChannels(); refreshStatus();
  }));
  icons();
}

async function addChannel(payload, button) {
  return withBusy(button, async () => {
    const ch = await api("POST", "/api/channels", payload);
    toast(t("channels.added", { title: ch.title }), "success");
    loadChannels(); refreshStatus();
    return ch;
  });
}

let dialogsCache = [];
let dialogsMode = "channels";  // "chats": group chats for the Talks page

async function openDialogs(button, mode = "channels") {
  await withBusy(button, async () => {
    dialogsMode = mode;
    dialogsCache = await api("GET", mode === "chats" ? "/api/chats/dialogs" : "/api/telegram/dialogs");
    $("#dialogs-title").textContent = t(mode === "chats" ? "chats.dialogs_title" : "dialogs.title");
    $("#dialogs-search").value = "";
    renderDialogs();
    $("#modal").classList.remove("hidden");
    $("#dialogs-search").focus();
  });
}

function renderDialogs() {
  const q = $("#dialogs-search").value.trim().toLowerCase();
  const items = dialogsCache.filter(d => !q || d.title.toLowerCase().includes(q) || (d.username || "").toLowerCase().includes(q));
  $("#dialogs-list").innerHTML = items.length ? items.map(d => `
    <div class="list-item">
      <div class="avatar">${initials(d.title)}</div>
      <div class="grow">
        <div class="title">${esc(d.title)}</div>
        <div class="sub">${esc(t(d.broadcast ? "dialogs.channel" : "dialogs.group"))}${d.username ? ` · @${esc(d.username)}` : ""}</div>
      </div>
      ${d.added ? `<span class="badge ok"><i data-lucide="check"></i>${esc(t("dialogs.added"))}</span>`
                : `<button class="btn small" data-add="${d.tg_id}" data-peer="${esc(d.peer_kind || "")}"><i data-lucide="plus"></i>${esc(t("common.add"))}</button>`}
    </div>`).join("") : `<div class="list-empty">${esc(t("dialogs.not_found"))}</div>`;
  $$("[data-add]", $("#dialogs-list")).forEach(el => el.onclick = async () => {
    const d = items.find(x => x.tg_id === Number(el.dataset.add) && (x.peer_kind || "") === el.dataset.peer);
    const added = dialogsMode === "chats"
      ? await addChatSource({ tg_id: d.tg_id, peer_kind: d.peer_kind }, el)
      : await addChannel({ tg_id: d.tg_id }, el);
    if (added) {
      d.added = true;
      renderDialogs();
    }
  });
  icons();
}

/* ---------------- settings: preferences ---------------- */

const merge = { token: 0, groups: [] };

function closeMergeModal() {
  merge.token++;  // ignore an answer that arrives after closing
  $("#merge-modal").classList.add("hidden");
}

async function openMerge() {
  const token = ++merge.token;
  const body = $("#merge-body");
  $("#merge-modal").classList.remove("hidden");
  body.innerHTML = `<p class="muted rule-loading"><i data-lucide="loader-circle" class="spin"></i> ${esc(t("merge.thinking"))}</p>`;
  icons();
  let r;
  try { r = await api("POST", "/api/filters/merge/preview"); }
  catch (e) {
    if (token !== merge.token) return;
    body.innerHTML = `
      <div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>
      <div class="row end">
        <button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
        <button class="btn primary" id="merge-retry"><i data-lucide="refresh-cw"></i>${esc(t("common.retry"))}</button>
      </div>`;
    icons();
    $("#merge-retry").onclick = openMerge;
    return;
  }
  if (token !== merge.token) return;
  merge.groups = r.groups;
  if (!r.groups.length) {
    body.innerHTML = `
      <div class="callout ok"><i data-lucide="circle-check"></i><p>${esc(t("merge.none"))}</p></div>
      <div class="row end"><button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button></div>`;
    icons();
    return;
  }
  body.innerHTML = `
    <p class="muted">${esc(t("merge.summary", { before: r.before, after: r.after }))}</p>
    ${r.groups.map((g, i) => `
      <div class="merge-group" data-group="${i}">
        <label class="switch"><input type="checkbox" checked><span class="slider"></span>${esc(t("merge.group", { n: g.rule_ids.length }))}</label>
        <textarea rows="2">${esc(g.rule)}</textarea>
        ${g.note ? `<p class="merge-note"><i data-lucide="triangle-alert"></i>${esc(g.note)}</p>` : ""}
        <ul class="merge-sources muted">${g.sources.map(src => `<li>${esc(src.rule)}</li>`).join("")}</ul>
      </div>`).join("")}
    <div class="row end">
      <button class="btn" data-close><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
      <button class="btn primary" id="merge-apply"><i data-lucide="combine"></i><span>${esc(t("merge.apply"))}</span></button>
    </div>`;
  icons();
  $$(".merge-group", body).forEach(el => {
    const box = $("input[type=checkbox]", el);
    box.onchange = () => el.classList.toggle("off", !box.checked);
  });
  $("#merge-apply").onclick = e => withBusy(e.currentTarget, applyMerge);
}

async function applyMerge() {
  const groups = $$("#merge-body .merge-group")
    .filter(el => $("input[type=checkbox]", el).checked)
    .map(el => ({ rule_ids: merge.groups[Number(el.dataset.group)].rule_ids, rule: $("textarea", el).value.trim() }));
  if (!groups.length) { closeMergeModal(); return; }
  if (groups.some(g => !g.rule)) { toast(t("rule.empty"), "error"); return; }
  const r = await api("POST", "/api/filters/merge/apply", { groups });
  closeMergeModal();
  toast(t("merge.done", { n: r.created.length }), "success");
  loadFilters(); refreshStatus();
}

async function loadFilters() {
  const list = $("#filters-list");
  let filters;
  try { filters = await api("GET", "/api/filters"); }
  catch (e) { toast(e.message, "error"); return; }
  const system = state.status?.filter_system || RULES_SYSTEM;
  $("#prefs-off").classList.toggle("hidden", system === RULES_SYSTEM);
  $("#prefs-off p").textContent = t("filter.rules_off", { system });
  $("#merge-row").classList.toggle("hidden", filters.filter(f => f.active).length < 2);
  if (!filters.length) {
    list.innerHTML = `<div class="list-empty"><i data-lucide="filter-x"></i>${esc(t("filters.empty"))}</div>`;
  } else {
    list.innerHTML = filters.map((f, i) => `
      <div class="list-item filter-item${f.active ? "" : " disabled"}" data-id="${f.id}">
        <div class="filter-icon"><b>${i + 1}</b></div>
        <div class="grow">
          <div class="rule">${esc(f.rule)}</div>
          <div class="source"><i data-lucide="message-square-quote"></i><span>${esc(f.source_text)}</span></div>
          <div class="rule-meta">
            <span class="badge">${esc(ruleKindLabel(f.kind))}</span>
            <span class="badge" title="${esc(t("filters.hits_title"))}"><i data-lucide="eye-off"></i>${esc(t("filters.hits", { n: f.hits }))}</span>
            <span class="badge${f.needs_review ? " warn" : ""}" title="${esc(t("filters.false_title"))}"><i data-lucide="undo-2"></i>${esc(t("filters.false", { n: f.false_hides }))}</span>
            ${f.active ? "" : `<span class="badge"><i data-lucide="power-off"></i>${esc(t("filters.off"))}</span>`}
          </div>
          ${f.needs_review && f.active ? `<div class="rule-review"><i data-lucide="lightbulb"></i><span>${esc(t("filters.review"))}</span></div>` : ""}
        </div>
        <button class="btn small" data-active="${f.active ? 0 : 1}"><i data-lucide="${f.active ? "power-off" : "power"}"></i>${esc(t(f.active ? "common.disable" : "common.enable"))}</button>
        <button class="icon-btn" data-edit title="${esc(t("common.edit_title"))}"><i data-lucide="pencil"></i></button>
        <button class="icon-btn danger" data-del title="${esc(t("common.delete"))}"><i data-lucide="trash-2"></i></button>
      </div>`).join("");
  }
  $$(".filter-item", list).forEach(row => {
    const id = row.dataset.id;
    $("[data-del]", row).onclick = e => withBusy(e.currentTarget, async () => {
      if (!confirm(t("filters.delete_confirm"))) return;
      await api("DELETE", `/api/filters/${id}`);
      loadFilters(); refreshStatus();
    });
    $("[data-active]", row).onclick = e => withBusy(e.currentTarget, async () => {
      await api("PATCH", `/api/filters/${id}`, { active: e.currentTarget.dataset.active === "1" });
      loadFilters();
    });
    $("[data-edit]", row).onclick = () => {
      const ruleEl = $(".rule", row);
      const current = ruleEl.textContent;
      ruleEl.innerHTML = `<textarea rows="2">${esc(current)}</textarea>
        <div class="row end" style="margin:8px 0 0">
          <button class="btn small" data-cancel><i data-lucide="x"></i>${esc(t("common.cancel"))}</button>
          <button class="btn small primary" data-save><i data-lucide="check"></i>${esc(t("common.save"))}</button>
        </div>`;
      icons();
      $("[data-cancel]", ruleEl).onclick = loadFilters;
      $("[data-save]", ruleEl).onclick = e => withBusy(e.currentTarget, async () => {
        await api("PUT", `/api/filters/${id}`, { rule: $("textarea", ruleEl).value });
        toast(t("filters.saved"), "success");
        loadFilters();
      });
    };
  });
  icons();
}

/* ---------------- "About me" questionnaire: answers tell the AI which news matter to the user ---------------- */

const quiz = { questions: [], answers: {}, step: 0 };

async function loadQuiz() {
  try {
    const d = await api("GET", "/api/questionnaire");
    quiz.questions = d.questions;
    quiz.answers = d.answers;
  } catch (e) {
    return toast(e.message, "error");
  }
  renderQuizSummary();
}

function quizAnswerText(q) {
  const a = quiz.answers[q.id];
  if (!a) return "";
  const labels = Object.fromEntries(q.options.map(o => [o.id, o.label]));
  return [a.options.map(id => labels[id]).filter(Boolean).join(", "), a.text].filter(Boolean).join("; ");
}

function renderQuizSummary() {
  const answered = quiz.questions.filter(q => quiz.answers[q.id]);
  $("#quiz-progress").textContent = t("quiz.progress", { n: answered.length, total: quiz.questions.length });
  $("#btn-quiz").innerHTML = `<i data-lucide="${answered.length ? "pencil" : "list-checks"}"></i><span>${esc(t(answered.length ? "quiz.edit" : "quiz.start"))}</span>`;
  $("#quiz-summary").innerHTML = answered.map(q => `<button type="button" class="quiz-answer" data-quiz-step="${quiz.questions.indexOf(q)}">
    <span class="muted">${esc(q.question)}</span><span>${esc(quizAnswerText(q))}</span></button>`).join("");
  icons();
}

function openQuiz(step) {
  if (!quiz.questions.length) return;
  // Without a given question: the first unanswered one.
  const unanswered = quiz.questions.findIndex(q => !quiz.answers[q.id]);
  quiz.step = step ?? Math.max(0, unanswered);
  $("#quiz-modal").classList.remove("hidden");
  renderQuizStep();
}

function renderQuizStep() {
  const q = quiz.questions[quiz.step];
  const a = quiz.answers[q.id] || { options: [], text: "" };
  const total = quiz.questions.length;
  $("#quiz-bar").style.width = `${(quiz.step + 1) / total * 100}%`;
  const chips = q.options.map(o => `<button type="button" class="quiz-chip${a.options.includes(o.id) ? " on" : ""}" data-opt="${esc(o.id)}">${esc(o.label)}</button>`);
  $("#quiz-step").innerHTML = `<div class="muted quiz-count">${esc(t("quiz.step", { n: quiz.step + 1, total }))}</div>
    <h4 class="quiz-question">${esc(q.question)}</h4>
    ${chips.length ? `<div class="quiz-options">${chips.join("")}</div>` : ""}
    <textarea id="quiz-text" rows="2" placeholder="${esc(q.hint)}">${esc(a.text)}</textarea>`;
  $("#quiz-back").disabled = quiz.step === 0;
  const last = quiz.step === total - 1;
  $("#quiz-next").innerHTML = `<span>${esc(t(last ? "quiz.finish" : "quiz.next"))}</span><i data-lucide="${last ? "check" : "arrow-right"}"></i>`;
  icons();
  $("#quiz-text").focus();
}

// The shown step's answer into quiz.answers.
function takeQuizStep() {
  const q = quiz.questions[quiz.step];
  const options = [...document.querySelectorAll("#quiz-step .quiz-chip.on")].map(b => b.dataset.opt);
  const text = $("#quiz-text").value.trim();
  if (options.length || text) quiz.answers[q.id] = { options, text };
  else delete quiz.answers[q.id];
}

async function saveQuiz() {
  try {
    await api("PUT", "/api/questionnaire", { answers: quiz.answers });
  } catch (e) {
    toast(e.message, "error");
  }
  renderQuizSummary();
}

function moveQuiz(step, take = true) {
  if (take) takeQuizStep();
  saveQuiz();
  if (step >= quiz.questions.length) return closeQuiz(true);
  quiz.step = Math.max(0, step);
  renderQuizStep();
}

function closeQuiz(finished = false) {
  const modal = $("#quiz-modal");
  if (modal.classList.contains("hidden")) return;
  if (!finished) { takeQuizStep(); saveQuiz(); }
  modal.classList.add("hidden");
  if (finished) toast(t("quiz.saved"), "success");
}

function bindQuiz() {
  $("#btn-quiz").onclick = () => openQuiz();
  $("#quiz-summary").onclick = e => {
    const answer = e.target.closest("[data-quiz-step]");
    if (answer) openQuiz(Number(answer.dataset.quizStep));
  };
  $("#quiz-modal").onclick = e => {
    if (e.target.id === "quiz-modal" || e.target.closest("[data-close]")) return closeQuiz();
    const chip = e.target.closest(".quiz-chip");
    if (chip) chip.classList.toggle("on");
  };
  $("#quiz-back").onclick = () => moveQuiz(quiz.step - 1);
  $("#quiz-skip").onclick = () => moveQuiz(quiz.step + 1, false);
  $("#quiz-next").onclick = () => moveQuiz(quiz.step + 1);
}

async function addFilter(ev) {
  ev.preventDefault();
  const btn = $("#btn-filter");
  const label = $("span", btn);
  const text = $("#filter-input").value.trim();
  if (!text) return;
  label.textContent = t("filters.thinking");
  await withBusy(btn, async () => {
    const f = await api("POST", "/api/filters", { text });
    $("#filter-input").value = "";
    toast(t("filters.added", { rule: f.rule }), "success");
    loadFilters(); refreshStatus();
  });
  label.textContent = t("common.add");
}

/* ---------------- settings: LLM ---------------- */

async function renderLLM() {
  const body = $("#llm-body");
  body.innerHTML = `<p class="muted"><i data-lucide="loader-circle" class="spin"></i> ${esc(t("llm.checking"))}</p>`;
  icons();
  let s;
  try { s = await api("GET", "/api/llm/status"); }
  catch (e) { body.innerHTML = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>`; icons(); return; }
  const options = s.models.map(m =>
    `<option value="${esc(m.id)}" ${s.selected === m.id ? "selected" : ""}>${esc(m.id)}${m.loaded ? esc(t("llm.loaded")) : ""}</option>`).join("");
  body.innerHTML = `
    <div class="callout ${s.online ? "ok" : "bad"}"><i data-lucide="${s.online ? "circle-check" : "circle-alert"}"></i><div>
      <p><b>${esc(t(s.online ? "llm.online" : "llm.offline"))}</b> <span class="muted">${esc(s.url)}</span></p>
      ${s.online ? `<p class="muted">${t("llm.model_used", { model: esc(s.model), n: s.concurrency })}</p>`
                 : `<p class="muted">${esc(s.error || "")}</p><p class="muted">${esc(t("llm.start_hint"))}</p>`}
    </div></div>
    ${s.online ? `
    <div class="field">
      <label>${esc(t("llm.model"))}</label>
      <div class="row" style="margin:0">
        <label class="select-wrap" style="flex:1"><i data-lucide="box"></i>
          <select id="llm-model" style="width:100%">
            <option value="">${esc(t("llm.auto"))}${s.env_model ? esc(t("llm.auto_env", { model: s.env_model })) : esc(t("llm.auto_first"))}</option>${options}
          </select></label>
        <button class="btn" id="llm-refresh" title="${esc(t("common.refresh"))}"><i data-lucide="refresh-cw"></i></button>
      </div>
    </div>
    <div class="field">
      <label class="switch"><input type="checkbox" id="llm-fast" ${s.fast_filter ? "checked" : ""}><span class="slider"></span>${esc(t("llm.fast"))}</label>
      <p class="muted">${esc(t("llm.fast_hint", { n: s.fast_post_chars }))}</p>
    </div>` : `<div class="row"><button class="btn" id="llm-refresh"><i data-lucide="refresh-cw"></i>${esc(t("llm.check_again"))}</button></div>`}
    <div id="llm-scout" class="scout"></div>`;
  loadScout();
  $("#llm-refresh").onclick = () => { renderLLM(); refreshStatus(); };
  if ($("#llm-model")) {
    $("#llm-model").onchange = async e => {
      try { await api("PUT", "/api/llm/model", { model: e.target.value }); toast(t("llm.saved"), "success"); }
      catch (err) { toast(err.message, "error"); }
      renderLLM(); refreshStatus();
    };
    $("#llm-fast").onchange = async e => {
      try {
        await api("PUT", "/api/llm/fast_filter", { enabled: e.target.checked });
        toast(t(e.target.checked ? "llm.fast_on" : "llm.fast_off"), "success");
      } catch (err) { toast(err.message, "error"); e.target.checked = !e.target.checked; }
    };
  }
  icons();
}

/* ---------------- settings: news filter (which system builds the feed) ---------------- */

const FILTER_ICONS = { "1.0": "list-checks", "2.0": "copy", "3.0": "brain-circuit", "4.0": "newspaper" };
const percentOf = (n, total) => (total ? Math.round((n / total) * 100) : 0);

/* Share of uninteresting news by day: the lower, the better the system knows the user. */
function filterDays(days) {
  if (!days.length) return "";
  return `<div class="filter-days" title="${esc(t("filter.days_title"))}">${days.map(d => {
    const share = percentOf(d.disliked, d.seen);
    return `<span class="filter-day" title="${esc(t("filter.day_title", { day: fmtDay(d.day), disliked: d.disliked, seen: d.seen }))}">
        <span class="filter-bar"><i style="height:${Math.max(share, 3)}%"></i></span><small>${share}%</small></span>`;
  }).join("")}</div>`;
}

function filterStats(s) {
  if (!s.seen && !s.restored) return `<p class="muted filter-stats">${esc(t("filter.no_stats"))}</p>`;
  return `<div class="filter-stats rule-meta">
      <span class="badge" title="${esc(t("filter.seen_title"))}"><i data-lucide="eye"></i>${esc(t("filter.seen", { n: s.seen }))}</span>
      <span class="badge" title="${esc(t("filter.disliked_title"))}"><i data-lucide="thumbs-down"></i>${esc(t("filter.disliked", { n: percentOf(s.disliked, s.seen) }))}</span>
      <span class="badge" title="${esc(t("filter.restored_title"))}"><i data-lucide="undo-2"></i>${esc(t("filter.restored", { n: s.restored }))}</span>
    </div>${filterDays(s.days)}`;
}

function filterCard(id, f) {
  const s = f.stats[id], on = f.system === id, learns = id !== RULES_SYSTEM;
  const noModel = ["2.0", "3.0"].includes(id) && f.embedding.available === false;
  return `
    <div class="filter-system${on ? " active" : ""}">
      <label>
        <input type="radio" name="filter-system" value="${id}" ${on ? "checked" : ""}>
        <i data-lucide="${FILTER_ICONS[id]}"></i>
        <span class="grow"><b>${id} · ${esc(t(`filter.name.${id}`))}</b><span class="muted">${esc(t(`filter.about.${id}`))}</span></span>
      </label>
      ${noModel ? `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(t("filter.no_model", { model: f.embedding.model }))}</p></div>` : ""}
      ${filterStats(s)}
      ${id === "4.0" && f.memo ? `<details class="filter-memo"><summary>${esc(t("filter.memo"))}</summary><pre>${esc(f.memo)}</pre></details>` : ""}
      ${learns && (s.seen || s.restored) ? `<button class="btn small ghost" data-forget="${id}"><i data-lucide="rotate-ccw"></i>${esc(t("filter.forget"))}</button>` : ""}
    </div>`;
}

async function renderFilter() {
  const body = $("#filter-body");
  let f;
  try { f = await api("GET", "/api/filter"); }
  catch (e) { body.innerHTML = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>`; icons(); return; }
  const [low, high] = f.news_per_day_range;
  body.innerHTML = `
    <div class="filter-systems" role="radiogroup">${FILTER_SYSTEMS.map(id => filterCard(id, f)).join("")}</div>
    <div class="field">
      <label for="news-per-day">${esc(t("filter.per_day"))}</label>
      <input type="number" id="news-per-day" min="${low}" max="${high}" step="1" value="${f.news_per_day}">
      <p class="muted">${esc(t("filter.per_day_hint"))}</p>
    </div>`;
  const save = async (change, done) => {
    try { await api("PUT", "/api/filter", change); toast(done, "success"); }
    catch (e) { toast(e.message, "error"); }
    await refreshStatus();
    renderFilter();
  };
  $$("input[name=filter-system]", body).forEach(radio => {
    radio.onchange = () => save({ system: radio.value }, t("filter.switched", { system: radio.value }));
  });
  $("#news-per-day").onchange = e => save({ news_per_day: Number(e.target.value) || low }, t("filter.per_day_saved"));
  $$("[data-forget]", body).forEach(button => {
    button.onclick = () => {
      if (!confirm(t("filter.forget_confirm", { system: button.dataset.forget }))) return;
      withBusy(button, async () => {
        await api("DELETE", `/api/filter/${button.dataset.forget}/marks`);
        toast(t("filter.forgotten"), "success");
        renderFilter();
      });
    };
  });
  icons();
}

/* ---------------- settings: LLM → new model scout ---------------- */

const scoutDay = iso => new Date(iso).toLocaleDateString(LOCALE, { day: "numeric", month: "short", year: "numeric" });

/* Number of new model candidates on the "LM Studio" settings tab. */
function scoutBadge(s) {
  const tab = $('.side-tab[data-panel="llm"]');
  $(".scout-count", tab)?.remove();
  const n = s?.candidates?.length || 0;
  if (n) tab.insertAdjacentHTML("beforeend", `<span class="badge accent scout-count" title="${esc(t("scout.title"))}">${n}</span>`);
}

const SCOUT_TIER_ICONS = { best: "trophy", try: "flask-conical", skip: "thumbs-down" };

function scoutItem(c) {
  const facts = [
    c.size_gb != null ? t("scout.size", { n: c.size_gb }) : "",
    c.total_b != null ? t("scout.params", { n: c.total_b }) : "",
    c.moe ? (c.active_b != null ? t("scout.active", { n: c.active_b }) : t("scout.moe")) : t("scout.dense"),
    t("scout.downloads", { n: c.downloads.toLocaleString(LOCALE) }),
    t("scout.released", { date: scoutDay(c.created_at) }),
  ].filter(Boolean).map(f => `<span class="badge">${esc(f)}</span>`).join("");
  const reasons = [
    ...(c.pros || []).map(r => `<li class="pro"><i data-lucide="check"></i>${esc(t(`scout.reason.${r}`))}</li>`),
    ...(c.cons || []).map(r => `<li class="con"><i data-lucide="triangle-alert"></i>${esc(t(`scout.reason.${r}`))}</li>`),
  ].join("");
  return `<div class="list-item scout-item tier-${c.tier}">
    <div class="scout-rank" title="${esc(t("scout.score", { n: c.score }))}">${c.rank}</div>
    <div class="grow">
      <div class="title"><a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.family)}</a>
        <span class="muted">MLX ${c.bits}bit</span>
        <span class="badge scout-tier"><i data-lucide="${SCOUT_TIER_ICONS[c.tier]}"></i>${esc(t(`scout.tier.${c.tier}`))}</span>
        ${c.installed ? `<span class="badge ok">${esc(t("scout.installed"))}</span>` : ""}</div>
      ${reasons ? `<ul class="scout-reasons">${reasons}</ul>` : ""}
      <div class="scout-facts">${facts}</div>
    </div>
    <button class="btn small ghost" data-scout-dismiss="${esc(c.id)}" title="${esc(t("scout.dismiss_title"))}"><i data-lucide="eye-off"></i>${esc(t("scout.dismiss"))}</button>
  </div>`;
}

function renderScout(s) {
  const box = $("#llm-scout");
  scoutBadge(s);
  if (!box) return;
  const c = s.criteria;
  const status = s.running ? `<i data-lucide="loader-circle" class="spin"></i> ${esc(t("scout.checking"))}`
    : s.checked_at ? esc(t("scout.checked", { when: fmtDateTime(s.checked_at) })) : esc(t("scout.never"));
  const baseline = s.current && s.baseline ? `<p class="muted">${esc(t("scout.baseline", { model: s.current, date: scoutDay(s.baseline) }))}</p>` : "";
  const list = s.candidates.length ? `<p class="muted scout-order">${esc(t("scout.order"))}</p><div class="list">${s.candidates.map(scoutItem).join("")}</div>`
    : s.checked_at && !s.running ? `<p class="muted">${esc(t("scout.none"))}</p>` : "";
  box.innerHTML = `
    <h3><i data-lucide="sparkles"></i> ${esc(t("scout.title"))}</h3>
    <p class="muted">${esc(t("scout.hint", { gb: c.max_gb, bits: c.bits, active: c.max_active_b, downloads: c.min_downloads.toLocaleString(LOCALE), days: c.interval_days }))}</p>
    <form class="row scout-ram" id="scout-ram">
      <label for="scout-ram-input">${esc(t("scout.ram"))}</label>
      <input type="number" id="scout-ram-input" min="4" max="1024" step="1" value="${c.ram_gb ?? ""}" placeholder="${esc(t("scout.ram_placeholder"))}">
      <button class="btn" type="submit" ${s.running ? "disabled" : ""}><i data-lucide="save"></i>${esc(t("common.save"))}</button>
      <span class="muted">${esc(c.ram_gb ? t("scout.ram_limit", { gb: c.max_gb, share: Math.round(c.ram_share * 100) }) : t("scout.ram_env", { gb: c.max_gb }))}</span>
    </form>
    <div class="row" style="align-items:center">
      <button class="btn" id="scout-check" ${s.running ? "disabled" : ""}><i data-lucide="search"></i>${esc(t("scout.check"))}</button>
      <span class="muted">${status}</span>
    </div>
    ${s.error ? `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(t("scout.error", { error: s.error }))}</p></div>` : ""}
    ${baseline}${list}
    ${s.dismissed ? `<p class="muted">${esc(t("scout.hidden", { n: s.dismissed }))}</p>` : ""}`;
  $("#scout-ram").onsubmit = async e => {
    e.preventDefault();
    const value = Number($("#scout-ram-input").value) || null;
    renderScout({ ...s, running: true, error: null });
    try { renderScout(await api("PUT", "/api/llm/scout/ram", { ram_gb: value })); toast(t("scout.ram_saved"), "success"); }
    catch (err) { toast(err.message, "error"); loadScout(); }
  };
  $("#scout-check").onclick = async e => {
    renderScout({ ...s, running: true, error: null });
    try { renderScout(await api("POST", "/api/llm/scout/check")); }
    catch (err) { toast(err.message, "error"); loadScout(); }
  };
  $$("[data-scout-dismiss]", box).forEach(b => b.onclick = async () => {
    try { renderScout(await api("POST", "/api/llm/scout/dismiss", { model_id: b.dataset.scoutDismiss })); toast(t("scout.dismissed"), "success"); }
    catch (err) { toast(err.message, "error"); }
  });
  icons();
}

async function loadScout() {
  try { renderScout(await api("GET", "/api/llm/scout")); }
  catch (e) { const box = $("#llm-scout"); if (box) box.innerHTML = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>`; }
}

/* ---------------- settings: morning run ---------------- */

const MORNING_STEP_ICONS = { digest: "newspaper", weekly: "calendar-range", outages: "zap", chats: "messages-square", watch: "radar" };
const MORNING_STEPS = ["digest", "weekly", "outages", "chats", "watch"];
const MORNING_PERIODS = ["yesterday", "since_yesterday", "3d", "7d", "30d", "this_week", "last_week"];
const morningUi = { timer: null };

const timeOf = iso => (iso ? new Date(iso).toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit" }) : "");
const dateTimeOf = iso => (iso ? new Date(iso).toLocaleString(LANG, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

function morningStepLine(step) {
  const counts = step.total ? ` · ${step.processed}/${step.total}` : "";
  const speed = step.speed_per_min ? ` · ${t("morning.speed", { n: step.speed_per_min })}` : "";
  return `<div class="morning-step ${esc(step.status)}">
    <i data-lucide="${MORNING_STEP_ICONS[step.name] || "circle"}"></i>
    <span>${esc(t(`morning.step.${step.name}`))}</span>
    <span class="muted">${esc(t(`morning.status.${step.status}`))}${step.status === "running" ? esc(counts + speed) : ""}</span>
    ${step.error && step.status === "failed" ? `<span class="muted morning-error">${esc(step.error)}</span>` : ""}
    ${step.note && step.status === "done" ? `<span class="muted morning-error">${esc(step.note)}</span>` : ""}
  </div>`;
}

function morningStepsHtml(s) {
  const rows = MORNING_STEPS.map(name => {
    const on = s.selected_steps.includes(name);
    const period = name === "weekly" ? `<div class="select-wrap"><i data-lucide="clock"></i><select id="morning-period" ${on ? "" : "disabled"}>${MORNING_PERIODS.map(p =>
      `<option value="${p}" ${p === s.weekly_period ? "selected" : ""}>${esc(t(`morning.period.${p}`))}</option>`).join("")}</select></div>` : "";
    return `<div class="morning-choice">
      <label class="switch"><input type="checkbox" data-morning-step="${name}" ${on ? "checked" : ""}><span class="slider"></span><i data-lucide="${MORNING_STEP_ICONS[name]}"></i>${esc(t(`morning.step.${name}`))}</label>
      ${period}
    </div>`;
  }).join("");
  return `<div class="field">
    <label>${esc(t("morning.steps"))}</label>
    <div class="morning-choices">${rows}</div>
  </div>`;
}

function morningRunHtml(s) {
  if (!s.started_at) return `<p class="muted">${esc(t("morning.never"))}</p>`;
  const running = s.status === "running";
  const news = s.news || {};
  return `<div class="field">
    <label>${esc(t(running ? "morning.running" : "morning.last_run", { time: dateTimeOf(s.started_at) }))}</label>
    ${running ? `<div class="bar"><div class="bar-fill" style="width:${s.percent}%"></div></div>
      <div class="bar-caption"><span>${esc(t("morning.step_of", { n: s.step_number, total: s.steps_total }))}</span><span>${s.percent}%</span></div>` : ""}
    <div class="morning-steps">${s.steps.map(morningStepLine).join("")}</div>
    ${news.collected ? `<p class="muted">${esc(t("morning.news", { collected: news.collected, shown: news.shown, hidden: news.hidden, duplicates: news.duplicates }))}</p>` : ""}
    ${!running && s.finished_at ? `<p class="muted">${esc(t("morning.finished", { time: timeOf(s.finished_at), min: Math.max(1, Math.round(s.elapsed_sec / 60)) }))}</p>` : ""}
  </div>`;
}

async function renderMorning() {
  clearTimeout(morningUi.timer);
  const body = $("#morning-body");
  let s;
  try { s = await api("GET", "/api/morning"); }
  catch (err) { body.innerHTML = `<p class="muted">${esc(err.message)}</p>`; return; }
  body.innerHTML = `
    <div class="field">
      <label class="switch"><input type="checkbox" id="morning-enabled" ${s.enabled ? "checked" : ""}><span class="slider"></span>${esc(t("morning.enabled"))}</label>
    </div>
    <div class="field">
      <label for="morning-time">${esc(t("morning.time"))}</label>
      <input type="time" id="morning-time" value="${esc(s.time)}" required>
      <p class="muted">${esc(t("morning.time_hint"))}</p>
    </div>
    ${morningStepsHtml(s)}
    <div class="field">
      <p class="muted">${esc(s.agent_seen_at ? t("morning.agent_seen", { time: dateTimeOf(s.agent_seen_at) }) : t("morning.agent_none"))}</p>
    </div>
    ${morningRunHtml(s)}
    <div class="row"><button class="btn" id="morning-now" ${s.status === "running" ? "disabled" : ""}><i data-lucide="play"></i>${esc(t("morning.run_now"))}</button></div>`;
  const save = async () => {
    const time = $("#morning-time").value;
    if (!time) return;
    const steps = [...document.querySelectorAll("[data-morning-step]")].filter(c => c.checked).map(c => c.dataset.morningStep);
    try {
      await api("PUT", "/api/morning/settings", { enabled: $("#morning-enabled").checked, time, steps, weekly_period: $("#morning-period").value });
      toast(t("morning.saved"), "success");
    } catch (err) { toast(err.message, "error"); }
    renderMorning();
  };
  $("#morning-enabled").onchange = save;
  $("#morning-time").onchange = save;
  $("#morning-period").onchange = save;
  document.querySelectorAll("[data-morning-step]").forEach(c => { c.onchange = save; });
  $("#morning-now").onclick = e => withBusy(e.currentTarget, async () => {
    const r = await api("POST", "/api/morning/run", { force: true });
    if (r.result === "not_ready") toast(r.detail || t("morning.not_ready"), "error");
    else if (r.result === "no_steps") toast(t("morning.no_steps"), "error");
    renderMorning();
  });
  icons();
  // While it runs and the panel is open: refresh the progress.
  if (s.status === "running") {
    morningUi.timer = setTimeout(() => { if (!$("#panel-morning").classList.contains("hidden")) renderMorning(); }, 2000);
  }
}

/* ---------------- settings: interface ---------------- */

function renderInterface() {
  const select = $("#lang-select");
  select.innerHTML = Object.entries(LANGS)
    .map(([code, meta]) => `<option value="${code}" ${code === LANG ? "selected" : ""}>${esc(meta.name)}</option>`)
    .join("");
  select.onchange = () => setLang(select.value);
  const toggle = $("#highlights-toggle");
  toggle.checked = highlightsEnabled();
  toggle.onchange = () => {
    try {
      if (toggle.checked) localStorage.removeItem(HIGHLIGHTS_OFF_KEY);
      else localStorage.setItem(HIGHLIGHTS_OFF_KEY, "1");
    } catch { /* storage unavailable */ }
    updateHighlights();
  };
}

/* ---------------- outages ---------------- */

const UTILITIES = ["power", "water"];
const UTILITY_ICONS = { power: ["zap", "zap-off"], water: ["droplet", "droplet-off"] };
const outage = { tab: "dashboard", report: null, timer: null };

function showOutageTab(tab) {
  outage.tab = tab === "settings" ? "settings" : "dashboard";
  $$(".subtab", $("#view-outages")).forEach(b => b.classList.toggle("active", b.dataset.outageTab === outage.tab));
  $("#outage-dashboard").classList.toggle("hidden", outage.tab !== "dashboard");
  $("#outage-bar").classList.toggle("invisible", outage.tab !== "dashboard");
  $("#outage-settings").classList.toggle("hidden", outage.tab !== "settings");
  history.replaceState(null, "", outage.tab === "settings" ? "#outages/settings" : "#outages");
  if (outage.tab === "settings") loadOutageSettings();
  else loadOutages();
}

/* Time of day for today, date and time otherwise. */
function fmtWhen(iso) {
  const d = new Date(iso);
  return dayKey(d) === dayKey(new Date()) ? fmtTime(iso) : fmtDateTime(iso);
}

function fmtLeft(iso) {
  const min = Math.max(0, Math.round((new Date(iso) - Date.now()) / 60000));
  const h = Math.floor(min / 60), m = min % 60;
  return t("outage.in", { left: h ? t("outage.left_hm", { h, m }) : t("outage.left_m", { m }) });
}

function fmtRange(start, end) {
  if (!end) return `${fmtWhen(start)} — ?`;
  const s = new Date(start), e = new Date(end);
  const midnight = e.getHours() === 0 && e.getMinutes() === 0 && dayKey(e) !== dayKey(s) && e - s < 86400000;
  return `${fmtWhen(start)} — ${midnight ? "24:00" : dayKey(e) === dayKey(s) ? fmtTime(end) : fmtWhen(end)}`;
}

async function loadOutages() {
  try { outage.report = await api("GET", "/api/outages"); }
  catch (e) { toast(e.message, "error"); return; }
  renderOutages();
  refreshStatus();
}

function renderOutages() {
  const r = outage.report;
  if (!r) return;
  $("#outage-hint").textContent = r.analyzed_at ? t("outage.analyzed", { date: fmtWhen(r.analyzed_at) }) : "";
  $("#outage-cards").innerHTML = UTILITIES.map(u => outageCard(u, r[u], r)).join("");
  icons();
}

function outageCard(utility, part, report) {
  const [onIcon, offIcon] = UTILITY_ICONS[utility];
  const name = t(`outage.${utility}`);
  if (!report.analyzed_at || !part.configured || part.error || !part.posts) {
    let body;
    if (!part.configured) {
      body = `<p class="muted">${esc(t("outage.not_configured"))}</p>
        <button class="btn small" data-outage-goto="settings"><i data-lucide="settings-2"></i>${esc(t("outage.go_settings"))}</button>`;
    } else if (!report.analyzed_at) {
      body = `<p class="muted">${esc(t("outage.never"))}</p>`;
    } else if (part.error) {
      body = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(part.error)}</p></div>`;
    } else {
      body = `<p class="muted">${esc(t("outage.no_posts", { hours: report.lookback_hours }))}</p>`;
    }
    return `<div class="card outage-card state-unknown">
      <div class="outage-head"><div class="outage-icon"><i data-lucide="${onIcon}"></i></div>
        <div class="outage-state">${esc(name)}: ${esc(t("outage.unknown").toLowerCase())}</div></div>
      ${body}</div>`;
  }
  const off = part.state === "off";
  let when;
  if (off) {
    // Since when is in the list below; the header says only when it comes back.
    when = part.expected_on
      ? `${esc(t("outage.expected_on", { time: fmtWhen(part.expected_on) }))} (${esc(fmtLeft(part.expected_on))})`
      : esc(t("outage.expected_unknown"));
  } else {
    when = part.next_off
      ? `${esc(t("outage.next_off", { range: fmtRange(part.next_off, part.next_on) }))} · ${esc(fmtLeft(part.next_off))}`
      : esc(t("outage.no_next"));
  }
  const list = outageSchedule(part, off, utility);
  // Without a group the schedules can't be applied: the one thing the user has to fix.
  const noGroup = utility === "power" && !part.group
    ? `<div class="callout"><i data-lucide="circle-alert"></i><p>${esc(t("outage.group_hint"))}</p></div>` : "";
  const sources = part.sources?.length ? `
    <details class="outage-sources"><summary>${esc(t("outage.sources", { n: part.sources.length }))}</summary>
      ${part.summary ? `<p>${esc(part.summary)}</p>` : ""}
      ${part.sources.map(s => `<a href="${esc(s.link)}" target="_blank" rel="noopener noreferrer">${esc(s.channel)} · ${esc(s.time)}</a>`).join("")}
    </details>` : "";
  return `<div class="card outage-card util-${utility} state-${off ? "off" : "on"}">
    <div class="outage-head">
      <div class="outage-icon"><i data-lucide="${off ? offIcon : onIcon}"></i></div>
      <div class="grow">
        <div class="outage-state">${esc(t(`outage.${utility}_${off ? "off" : "on"}`))}</div>
        <div class="outage-when">${when}</div>
      </div>
    </div>
    ${list}${noGroup}${sources}
  </div>`;
}

/* The day as a scale: a 00–24 bar and the on/off stretches still ahead, one per day from today to the last known outage. */
function outageSchedule(part, off, utility) {
  const now = new Date();
  const day0 = new Date(now); day0.setHours(0, 0, 0, 0);
  const plusDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
  // An outage with no known end that is no longer going on has no place on the scale: where it ended is unknown.
  let offs = part.outages.filter(o => o.start && (o.end || o.when !== "past")).map(o => ({
    s: new Date(o.start), e: o.end ? new Date(o.end) : null, o,
  }));
  // Off right now with no outage behind it: still part of the day.
  if (off && !offs.some(x => x.s <= now && (!x.e || x.e > now))) {
    offs.push({ s: part.since ? new Date(part.since) : now, e: part.expected_on ? new Date(part.expected_on) : null, o: null });
  }
  offs = offs.filter(x => !x.e || x.e > day0).sort((x, y) => x.s - y.s);
  if (!offs.length) return "";
  // An outage with no known end doesn't spill into the following days, but one that began earlier still covers today.
  const last = offs.reduce((m, x) => Math.max(m, +(x.e || new Date(Math.max(x.s, now))) + 1), 0);
  const days = [];
  for (let d = day0; +d < last && days.length < 7; d = plusDays(d, 1)) days.push(d);

  const tipOf = x => !x.o ? "" : [
    [t(`outage.tip.${x.o.kind}`), x.o.scope !== "group" && t(`outage.scope.${x.o.scope}`)].filter(Boolean).join(" · "),
    x.o.note,
  ].filter(Boolean).join("\n");
  const hhmm = (d, end) => end && d.getHours() === 0 && d.getMinutes() === 0 ? "24:00" : fmtTime(d.toISOString());

  return days.map(d0 => {
    const d1 = plusDays(d0, 1);
    // Merge the day's outages into off stretches, the gaps between them are on.
    const segs = [];
    for (const x of offs) {
      const s = new Date(Math.max(x.s, d0)), e = new Date(Math.min(x.e || d1, d1));
      if (e <= d0 || s >= d1 || e <= s) continue;
      const prev = segs[segs.length - 1];
      if (prev && s <= prev.e) { if (e > prev.e) prev.e = e; prev.open ||= !x.e; prev.tips.push(tipOf(x)); }
      else segs.push({ s, e, from: x.s, open: !x.e, tips: [tipOf(x)] });
    }
    // Power back for a few minutes between two outages is noise: one outage.
    for (let i = segs.length - 1; i > 0; i--) {
      if (segs[i].s - segs[i - 1].e < 15 * 60000) {
        segs[i - 1].e = segs[i].e; segs[i - 1].open ||= segs[i].open; segs[i - 1].tips.push(...segs[i].tips);
        segs.splice(i, 1);
      }
    }
    const all = [];
    let cur = d0;
    for (const g of segs) {
      if (g.s > cur) all.push({ s: cur, e: g.s, on: true });
      all.push({ ...g, on: false });
      cur = g.e;
    }
    if (cur < d1) all.push({ s: cur, e: d1, on: true });
    const pct = v => ((v - d0) / 864e5 * 100).toFixed(3);
    const nowIn = now >= d0 && now < d1;
    const bar = `<div class="outage-scale">
        ${all.map(g => `<span class="${g.on ? "on" : "off"}${g.open && !g.on ? " open" : ""}${g.e <= now ? " past" : ""}" style="left:${pct(g.s)}%;width:${(pct(g.e) - pct(g.s)).toFixed(3)}%"></span>`).join("")}
        ${nowIn ? `<i class="now" style="left:${pct(now)}%"></i>` : ""}
      </div>
      <div class="outage-ticks"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>`;
    // Only what is still ahead: the past is on the bar, faded.
    const rows = all.filter(g => g.e > now).map(g => {
      const state = g.s <= now ? "now" : "future";
      const tip = g.on ? "" : [...new Set(g.tips.filter(Boolean))].join("\n");
      return `<li class="${g.on ? "is-on" : "is-off"} when-${state}"${tip ? ` data-tip="${esc(tip)}"` : ""}>
        <span class="outage-range">${esc(g.from < d0 ? fmtWhen(g.from.toISOString()) : hhmm(g.s))} — ${esc(g.open && !g.on ? "?" : hhmm(g.e, true))}</span>
        <span class="outage-tags">${esc(t(`outage.${utility}_${g.on ? "on" : "off"}`).toLowerCase())}${state === "now" ? ` · ${esc(t("outage.seg_now"))}` : ""}</span>
      </li>`;
    }).join("");
    return `<div class="outage-day">
      <div class="outage-list-title">${esc(dayKey(d0) === dayKey(now) ? t("outage.schedule") : dayLabel(d0))}</div>
      ${bar}
      <ul class="outage-list">${rows}</ul>
    </div>`;
  }).join("");
}

async function analyzeOutages(button) {
  const label = $("span", button);
  button.disabled = true;
  label.textContent = t("outage.analyzing");
  button.querySelector("svg")?.classList.add("spin");
  try {
    outage.report = await api("POST", "/api/outages/analyze");
    renderOutages();
    refreshStatus();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    button.disabled = false;
    label.textContent = t("outage.analyze");
    button.querySelector("svg")?.classList.remove("spin");
  }
}

async function loadOutageSettings() {
  let data;
  try { data = await api("GET", "/api/outages/settings"); }
  catch (e) { toast(e.message, "error"); return; }
  $("#outage-address").textContent = data.address || t("outage.address_empty");
  $("#outage-address").classList.toggle("muted", !data.address);
  $("#outage-group").value = data.group;
  for (const utility of UTILITIES) {
    const list = $(`#outage-channels-${utility}`);
    const channels = data.channels.filter(c => c.utility === utility);
    list.innerHTML = channels.length ? channels.map(c => `
      <div class="list-item">
        ${avatar(c.avatar, c.title)}
        <div class="grow">
          <div class="title">${esc(c.title)}</div>
          <div class="sub">${c.username ? `@${esc(c.username)}` : esc(t("channels.private"))}</div>
        </div>
        <button class="icon-btn danger" data-outage-del="${c.id}" title="${esc(t("common.delete"))}"><i data-lucide="trash-2"></i></button>
      </div>`).join("")
      : `<div class="list-empty"><i data-lucide="${UTILITY_ICONS[utility][0]}"></i>${esc(t("outage.channels_empty"))}</div>`;
  }
  $$("[data-outage-del]", $("#outage-settings")).forEach(el => el.onclick = () => withBusy(el, async () => {
    if (!confirm(t("outage.channel_delete_confirm"))) return;
    await api("DELETE", `/api/outages/channels/${el.dataset.outageDel}`);
    loadOutageSettings();
  }));
  icons();
}

async function addOutageChannel(form) {
  const input = $("input", form);
  if (!input.value.trim()) return;
  await withBusy($("button[type=submit]", form), async () => {
    const ch = await api("POST", "/api/outages/channels", { utility: form.dataset.utility, ref: input.value });
    toast(t("outage.channel_added", { title: ch.title }), "success");
    input.value = "";
    loadOutageSettings();
  });
}

async function saveOutageGroup(ev) {
  ev.preventDefault();
  await withBusy($("button[type=submit]", ev.target), async () => {
    await api("PUT", "/api/outages/group", { group: $("#outage-group").value });
    toast(t("outage.group_saved"), "success");
  });
}

function bindOutages() {
  if (!$("#view-outages")) return;  // a page cached before the Outages tab existed
  $$(".subtab", $("#view-outages")).forEach(b => b.onclick = () => showOutageTab(b.dataset.outageTab));
  $("#btn-analyze").onclick = e => analyzeOutages(e.currentTarget);
  $("#outage-cards").onclick = e => { if (e.target.closest("[data-outage-goto]")) showOutageTab("settings"); };
  $$(".outage-channel-form").forEach(f => f.onsubmit = e => { e.preventDefault(); addOutageChannel(f); });
  $("#outage-group-form").onsubmit = saveOutageGroup;
  $("#btn-edit-address").onclick = () => showView("settings", "profile");
  // The state depends on the time: refresh it while the dashboard is open.
  outage.timer = setInterval(() => {
    if (!$("#view-outages").classList.contains("hidden") && outage.tab === "dashboard" && !$("#btn-analyze").disabled) loadOutages();
  }, 60000);
}


/* ---------------- talks (group chats) ---------------- */

const CHATS_POLL_MS = 2000;
const CHATS_PERIODS = [0, 6, 12, 24, 72, 168];  // hours back; 0 = since the last report
const CHAT_KIND_ICONS = {
  news: "newspaper", rumor: "ear", alert: "triangle-alert", advice: "lightbulb",
  opinion: "message-circle-more", question: "circle-help", complaint: "thumbs-down",
};
const CHAT_KIND_BADGE = { alert: "bad", rumor: "warn", advice: "ok" };
const IMPORTANCE_MAX = 5;
const talks = { tab: "report", data: null, timer: null, viewId: null, error: null };

function showChatsTab(tab) {
  talks.tab = tab === "settings" ? "settings" : "report";
  $$(".subtab", $("#view-chats")).forEach(b => b.classList.toggle("active", b.dataset.chatsTab === talks.tab));
  $("#chats-report").classList.toggle("hidden", talks.tab !== "report");
  $("#chats-bar").classList.toggle("invisible", talks.tab !== "report");
  $("#chats-settings").classList.toggle("hidden", talks.tab !== "settings");
  history.replaceState(null, "", talks.tab === "settings" ? "#chats/settings" : "#chats");
  if (talks.tab === "settings") loadChatSources();
  else loadTalks();
}

function renderChatPeriods() {
  const select = $("#chats-period");
  const current = select.value;
  const max = talks.data?.max_hours || 168;
  select.innerHTML = CHATS_PERIODS.filter(h => h <= max).map(h =>
    `<option value="${h}">${esc(h ? t("chats.period_hours", { n: h }) : t("chats.period_since_last"))}</option>`).join("");
  if (current) select.value = current;
}

async function loadTalks(reportId = talks.viewId) {
  clearTimeout(talks.timer);
  try {
    talks.data = await api("GET", reportId ? `/api/chats/reports/${reportId}` : "/api/chats");
    talks.viewId = reportId || null;
  } catch (e) {
    talks.error = e.message;
  }
  renderTalks();
  if (talks.data?.running && !$("#view-chats").classList.contains("hidden")) talks.timer = setTimeout(() => loadTalks(), CHATS_POLL_MS);
}

async function buildTalks() {
  talks.error = null;
  try {
    const hours = Number($("#chats-period").value) || null;
    talks.data = await api("POST", "/api/chats/build", { hours });
    talks.viewId = null;
  } catch (e) {
    talks.error = e.message;
  }
  renderTalks();
  if (talks.data?.running) {
    clearTimeout(talks.timer);
    talks.timer = setTimeout(() => loadTalks(null), CHATS_POLL_MS);
  }
}

function fmtPeriod(from, to) {
  const opts = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  const f = new Date(from), e = new Date(to);
  return `${f.toLocaleString(LOCALE, opts)} — ${e.toLocaleString(LOCALE, opts)}`;
}

function talkCard(x, n) {
  const kindClass = CHAT_KIND_BADGE[x.kind] || "";
  const heat = Array.from({ length: IMPORTANCE_MAX }, (_, i) => `<i data-lucide="flame" class="${i < x.importance ? "" : "off"}"></i>`).join("");
  const badges = [
    `<span class="badge ${kindClass}"><i data-lucide="${CHAT_KIND_ICONS[x.kind] || "message-circle"}"></i>${esc(t(`chats.kind.${x.kind}`))}</span>`,
    x.novelty === "new" ? `<span class="badge accent"><i data-lucide="sparkle"></i>${esc(t("chats.new"))}</span>`
      : `<span class="badge"><i data-lucide="repeat"></i>${esc(t("chats.ongoing"))}</span>`,
    `<span class="talk-heat" title="${esc(t("chats.importance", { n: x.importance }))}">${heat}</span>`,
  ];
  const stats = [
    x.messages ? `<span title="${esc(t("chats.stat_messages"))}"><i data-lucide="message-square"></i>${x.messages}</span>` : "",
    x.people ? `<span title="${esc(t("chats.stat_people"))}"><i data-lucide="users-round"></i>${x.people}</span>` : "",
    x.reactions ? `<span title="${esc(t("chats.stat_reactions"))}"><i data-lucide="heart"></i>${x.reactions}</span>` : "",
    x.chats?.length ? `<span><i data-lucide="hash"></i>${esc(x.chats.join(", "))}</span>` : "",
    x.first ? `<span><i data-lucide="clock"></i>${esc(x.first === x.last ? fmtWhen(x.first) : fmtRange(x.first, x.last))}</span>` : "",
  ].filter(Boolean).join("");
  const links = (x.links || []).map(l =>
    `<a href="${esc(l.link)}" target="_blank" rel="noopener" title="${esc(l.title)}"><i data-lucide="external-link"></i>${esc(l.chat)}</a>`).join("");
  return `<section class="talk kind-${esc(x.kind)}">
    <h4><span class="weekly-n">${n}</span><span>${esc(x.title)}</span></h4>
    <div class="talk-badges">${badges.join("")}</div>
    ${x.summary ? `<p class="talk-summary">${esc(x.summary)}</p>` : ""}
    ${x.why ? `<div class="talk-why"><i data-lucide="user-round"></i><span>${esc(x.why)}</span></div>` : ""}
    ${stats ? `<div class="talk-stats">${stats}</div>` : ""}
    ${links ? `<div class="talk-links">${links}</div>` : ""}
  </section>`;
}

function renderTalks() {
  const d = talks.data;
  const parts = [];
  renderChatPeriods();
  $("#btn-chats-build").disabled = Boolean(d?.running);
  if (d && !d.sources) {
    parts.push(`<div class="card"><p class="muted">${esc(t("chats.no_sources"))}</p>
      <button class="btn small" data-chats-goto="settings"><i data-lucide="settings-2"></i>${esc(t("chats.go_settings"))}</button></div>`);
  }
  if (d?.running) {
    parts.push(`<div class="callout"><i data-lucide="loader-circle" class="spin"></i><div>
      <b>${esc(t(`chats.phase.${d.phase || "reading"}`, { done: d.done, total: d.total }))}</b>
      <div class="muted">${esc(t("chats.building_hint"))}</div></div></div>`);
  }
  const error = talks.error || (!d?.running && !talks.viewId ? d?.error : null);
  if (error) parts.push(`<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(error)}</p></div>`);
  const r = d?.report;
  if (r) {
    const saved = d.saved || [];
    const select = saved.length > 1 ? `<select id="chats-saved">${saved.map(s =>
      `<option value="${s.id}"${s.id === r.id ? " selected" : ""}>${esc(fmtPeriod(s.period_from, s.period_to))} · ${esc(t("chats.saved_topics", { n: s.topics }))}</option>`).join("")}</select>` : "";
    const meta = t("chats.meta", { period: fmtPeriod(r.period_from, r.period_to), messages: r.messages, useful: r.useful, chats: r.chats.length });
    const failed = r.chats.filter(c => c.error);
    parts.push(`<div class="card">
      <div class="talks-meta"><span class="muted">${esc(meta)}</span>${select}</div>
      ${r.mood ? `<p class="talks-mood"><i data-lucide="thermometer"></i><span><b>${esc(t("chats.mood"))}:</b> ${esc(r.mood)}</span></p>` : ""}
      ${r.topics.map((x, n) => talkCard(x, n + 1)).join("")}
      ${failed.length ? `<div class="talks-errors">${failed.map(c => `<div>${esc(c.title)}: ${esc(c.error)}</div>`).join("")}</div>` : ""}
    </div>`);
  } else if (d?.sources && !d.running && !error) {
    parts.push(`<div class="card"><p class="muted">${esc(t("chats.never"))}</p></div>`);
  }
  $("#chats-report").innerHTML = parts.join("");
  icons();
}

async function loadChatSources() {
  let sources;
  try { sources = await api("GET", "/api/chats/sources"); }
  catch (e) { toast(e.message, "error"); return; }
  $("#chats-sources").innerHTML = sources.length ? sources.map(c => `
    <div class="list-item">
      ${avatar(c.avatar, c.title)}
      <div class="grow">
        <div class="title">${esc(c.title)}</div>
        <div class="sub">${c.username ? `@${esc(c.username)}` : esc(t("channels.private"))}</div>
      </div>
      <button class="icon-btn danger" data-chat-del="${c.id}" title="${esc(t("common.delete"))}"><i data-lucide="trash-2"></i></button>
    </div>`).join("")
    : `<div class="list-empty"><i data-lucide="messages-square"></i>${esc(t("chats.sources_empty"))}</div>`;
  $$("[data-chat-del]", $("#chats-sources")).forEach(el => el.onclick = () => withBusy(el, async () => {
    if (!confirm(t("chats.delete_confirm"))) return;
    await api("DELETE", `/api/chats/sources/${el.dataset.chatDel}`);
    loadChatSources();
  }));
  icons();
}

async function addChatSource(payload, button) {
  return withBusy(button, async () => {
    const chat = await api("POST", "/api/chats/sources", payload);
    toast(t("chats.added", { title: chat.title }), "success");
    if (talks.tab === "settings") loadChatSources();
    return chat;
  });
}

function bindChats() {
  $$(".subtab", $("#view-chats")).forEach(b => b.onclick = () => showChatsTab(b.dataset.chatsTab));
  $("#btn-chats-build").onclick = buildTalks;
  $("#btn-chats-dialogs").onclick = e => openDialogs(e.currentTarget, "chats");
  $("#chats-source-form").onsubmit = async e => {
    e.preventDefault();
    const input = $("#chats-source-input");
    if (!input.value.trim()) return;
    if (await addChatSource({ ref: input.value }, $("button[type=submit]", e.target))) input.value = "";
  };
  $("#chats-report").onclick = e => { if (e.target.closest("[data-chats-goto]")) showChatsTab("settings"); };
  $("#chats-report").onchange = e => { if (e.target.id === "chats-saved") loadTalks(Number(e.target.value)); };
}

/* ---------------- watch ---------------- */

const WATCH_POLL_MS = 2000;
const WATCH_STATUS = {
  happened: { icon: "circle-check", badge: "ok" },
  announced: { icon: "calendar-clock", badge: "warn" },
  not_yet: { icon: "hourglass", badge: "" },
  unknown: { icon: "circle-help", badge: "" },
};
const watching = { data: null, timer: null };

const watchOpen = () => !$("#view-watch").classList.contains("hidden") && !document.hidden;

/* Counter on the tab: what has happened since the page was last opened. An open page shows it at once instead. */
function updateWatchCount(unseen) {
  if (unseen && watchOpen()) loadWatch();
  else setTabCount("#watch-count", unseen);
}

async function seeWatch() {
  const ids = (watching.data?.items || []).filter(x => x.unseen).map(x => x.id);
  if (!ids.length || !watchOpen()) return;
  try {
    await api("POST", "/api/watch/seen", { item_ids: ids });
    setTabCount("#watch-count", 0);
  } catch { /* the counter stays, the next opening tries again */ }
}

async function loadWatch() {
  clearTimeout(watching.timer);
  try { watching.data = await api("GET", "/api/watch"); }
  catch (e) { toast(e.message, "error"); }
  renderWatch();
  seeWatch();
  pollWatch();
}

function pollWatch() {
  clearTimeout(watching.timer);
  if (watching.data?.running && !$("#view-watch").classList.contains("hidden")) watching.timer = setTimeout(loadWatch, WATCH_POLL_MS);
}

async function checkWatch(item_id = null) {
  try {
    watching.data = await api("POST", "/api/watch/check", { item_id });
    if (!watching.data.started) toast(t("watch.checked_today"), "info");
  }
  catch (e) { toast(e.message, "error"); }
  renderWatch();
  pollWatch();
}

function watchCard(x, d) {
  const r = x.result;
  const s = WATCH_STATUS[r?.status];
  const checking = d.pending.includes(x.id);
  const badges = [
    checking ? `<span class="badge accent"><i data-lucide="loader-circle" class="spin"></i>${esc(t("watch.checking"))}</span>` : "",
    s ? `<span class="badge ${s.badge}"><i data-lucide="${s.icon}"></i>${esc(t(`watch.status.${r.status}`))}</span>`
      : checking ? "" : `<span class="badge">${esc(t("watch.not_checked"))}</span>`,
    r?.changed ? `<span class="badge accent"><i data-lucide="sparkle"></i>${esc(t("watch.changed"))}</span>` : "",
    r?.when ? `<span class="badge"><i data-lucide="calendar"></i>${esc(r.when)}</span>` : "",
  ].join("");
  const links = (r?.sources || []).map(l =>
    `<a href="${esc(l.link)}" target="_blank" rel="noopener noreferrer" title="${esc(l.title)}"><i data-lucide="external-link"></i>${esc(l.source || l.title)}</a>`).join("");
  return `<section class="card watch-item ${r ? `status-${esc(r.status)}` : ""}">
    <div class="watch-item-head">
      <h3>${esc(x.text)}</h3>
      <button class="icon-btn" data-watch-check="${x.id}" title="${esc(t("watch.check_one"))}"${d.running ? " disabled" : ""}><i data-lucide="refresh-cw"></i></button>
      <button class="icon-btn danger" data-watch-del="${x.id}" title="${esc(t("common.delete"))}"><i data-lucide="trash-2"></i></button>
    </div>
    <div class="talk-badges">${badges}</div>
    ${r?.answer ? `<p class="talk-summary">${esc(r.answer)}</p>` : ""}
    ${x.error && !checking ? `<div class="watch-error">${esc(x.error)}</div>` : ""}
    ${r?.web_error ? `<div class="watch-error">${esc(t("watch.web_error", { error: r.web_error }))}</div>` : ""}
    ${links ? `<div class="talk-links">${links}</div>` : ""}
    ${x.finished && !checking ? `<div class="watch-time muted">${esc(t("watch.finished"))}</div>` : ""}
    ${x.checked_at ? `<div class="watch-time muted" title="${esc((r?.queries || []).join("\n"))}">${esc(t("watch.checked_at", { time: fmtDateTime(x.checked_at) }))}</div>` : ""}
  </section>`;
}

function renderWatch() {
  const d = watching.data;
  if (!d) return;
  $("#watch-hint").textContent = t(d.web_search ? "watch.hint_web" : "watch.hint_news");
  $("#btn-watch-check").disabled = d.running || d.items.every(x => x.finished);
  $("#btn-watch-check span").textContent = d.running ? t("watch.progress", { done: d.done, total: d.total }) : t("watch.check");
  $("#watch-list").innerHTML = d.items.length ? d.items.map(x => watchCard(x, d)).join("")
    : `<div class="list-empty"><i data-lucide="radar"></i>${esc(t("watch.empty"))}</div>`;
  icons();
}

function bindWatch() {
  $("#btn-watch-check").onclick = () => checkWatch();
  $("#watch-form").onsubmit = e => {
    e.preventDefault();
    const input = $("#watch-input");
    if (!input.value.trim()) return;
    withBusy($("button[type=submit]", e.target), async () => {
      await api("POST", "/api/watch", { text: input.value });
      input.value = "";
      await loadWatch();
    });
  };
  $("#watch-list").onclick = e => {
    const check = e.target.closest("[data-watch-check]");
    const del = e.target.closest("[data-watch-del]");
    if (check) checkWatch(Number(check.dataset.watchCheck));
    if (del && confirm(t("watch.delete_confirm"))) withBusy(del, async () => {
      await api("DELETE", `/api/watch/${del.dataset.watchDel}`);
      await loadWatch();
    });
  };
}

/* ---------------- init ---------------- */

function bind() {
  $$(".tab").forEach(t => t.onclick = () => t.dataset.view === "feed" ? reloadFeed() : showView(t.dataset.view));
  $(".brand").onclick = reloadFeed;
  $$(".side-tab").forEach(t => t.onclick = () => showPanel(t.dataset.panel));
  $("#btn-build").onclick = buildDigest;
  $("#btn-period").onclick = () => togglePeriodPicker(true);
  $("#period-clear").onclick = () => togglePeriodPicker(false);
  $("#period-from").onchange = onPeriodChange;
  $("#period-to").onchange = onPeriodChange;
  $("#btn-reset").onclick = e => resetDigests(e.currentTarget);
  $("#btn-refilter").onclick = e => refilterDigest(e.currentTarget);
  $("#btn-cancel").onclick = e => withBusy(e.currentTarget, () => api("POST", "/api/digest/cancel"));

  $("#channel-form").onsubmit = async e => {
    e.preventDefault();
    const input = $("#channel-input");
    if (!input.value.trim()) return;
    if (await addChannel({ ref: input.value }, $("button[type=submit]", e.target))) input.value = "";
  };
  $("#btn-dialogs").onclick = e => openDialogs(e.currentTarget, "channels");
  $("#dialogs-search").oninput = renderDialogs;
  $("#modal").onclick = e => { if (e.target.id === "modal" || e.target.closest("[data-close]")) $("#modal").classList.add("hidden"); };

  $("#filter-form").onsubmit = addFilter;
  $("#filter-input").onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) addFilter(e); };

  $("#dislike-menu").onclick = e => {
    const item = e.target.closest("[data-kind]");
    if (item) chooseDislikeKind(item.dataset.kind);
  };
  document.addEventListener("click", e => {
    if (!e.target.closest("#dislike-menu, [data-dislike]")) closeDislikeMenu();
  });
  window.addEventListener("scroll", closeDislikeMenu, { passive: true });
  window.addEventListener("resize", closeDislikeMenu);
  $("#btn-merge").onclick = openMerge;
  $("#merge-modal").onclick = e => { if (e.target.id === "merge-modal" || e.target.closest("[data-close]")) closeMergeModal(); };
  $("#rule-modal").onclick = e => { if (e.target.id === "rule-modal" || e.target.closest("[data-close]")) closeRuleModal(); };
  $("#review-modal").onclick = e => { if (e.target.id === "review-modal" || e.target.closest("[data-close]")) closeRuleReview(); };

  $("#feed").onclick = e => {
    const link = e.target.closest(".post-link");
    if (link) return noteOpened(findItem(link.closest("[data-item]").dataset.item));
    const mark = e.target.closest("[data-not-interesting], [data-unmark], [data-like]");
    if (mark) {
      if (mark.dataset.notInteresting) return notInteresting(mark);
      return mark.dataset.unmark ? unmark(mark) : toggleLike(mark);
    }
    const action = e.target.closest("[data-text-mode], [data-ai-prompt], [data-sources], [data-dislike], [data-restore], [data-rule-off], [data-rule-edit]");
    if (action) {
      if (action.dataset.textMode) toggleTextMode(action);
      else if (action.dataset.aiPrompt) copyAiPrompt(action);
      else if (action.dataset.sources) openSources(action);
      else if (action.dataset.dislike) openDislikeMenu(action);
      else if (action.dataset.restore) restoreItem(action);
      else if (action.dataset.ruleOff) disableRule(action);
      else editRule(action);
      return;
    }
    openMedia(e);
    const spoiler = e.target.closest(".spoiler");
    if (spoiler) spoiler.classList.add("open");
  };
  $("#sources-modal").onclick = e => {
    if (e.target.id === "sources-modal" || e.target.closest("[data-close]")) return closeSources();
    openMedia(e);
    const spoiler = e.target.closest(".spoiler");
    if (spoiler) spoiler.classList.add("open");
  };
  $("#highlights").onclick = e => {
    const button = e.target.closest("[data-highlight]");
    if (button) return openNews(button.dataset.highlight);
    if (e.target.closest("[data-highlights-retry]") && state.current?.digest) {
      fetchHighlights(state.current.digest.id, state.feedIds);
    }
  };
  $("#news-modal").onclick = e => {
    if (e.target.id === "news-modal" || e.target.closest("[data-close]")) return closeNews();
    const action = e.target.closest("[data-text-mode], [data-ai-prompt]");
    if (action) return action.dataset.textMode ? toggleTextMode(action) : copyAiPrompt(action);
    openMedia(e);
    const spoiler = e.target.closest(".spoiler");
    if (spoiler) spoiler.classList.add("open");
  };
  $("#lightbox").onclick = () => $("#lightbox").classList.add("hidden");
  // One video plays at a time.
  document.addEventListener("play", e => {
    document.querySelectorAll("video").forEach(v => { if (v !== e.target) v.pause(); });
  }, true);
  // A picture of the post: until it loads its tile keeps room for the buttons over it; a broken one goes away.
  document.addEventListener("load", e => {
    if (e.target.matches?.(".post-media .m img")) e.target.closest(".m").classList.add("loaded");
  }, true);
  document.addEventListener("error", e => {
    if (e.target.matches?.(".post-media .m img")) dropBrokenMedia(e.target);
  }, true);
  document.onkeydown = e => {
    if (e.key === "Escape") {
      // The picture opened from the sources window closes first, then the window.
      if (!$("#lightbox").classList.contains("hidden")) return $("#lightbox").classList.add("hidden");
      closeSources();
      closeNews();
      $("#modal").classList.add("hidden");
      closeDislikeMenu();
      closeRuleModal();
      closeRuleReview();
      closeQuiz();
    }
  };
}

/* ---------------- theme ---------------- */

const THEMES = ["system", "light", "dark"];
const THEME_ICONS = { system: "sun-moon", light: "sun", dark: "moon" };

function currentTheme() {
  return document.documentElement.dataset.theme || "system";
}

function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "system") delete root.dataset.theme;
  else root.dataset.theme = theme;
  try {
    if (theme === "system") localStorage.removeItem("theme");
    else localStorage.setItem("theme", theme);
  } catch { /* storage unavailable */ }
  const btn = $("#btn-theme");
  const label = t(`theme.${theme}`);
  btn.title = label;
  btn.setAttribute("aria-label", label);
  btn.innerHTML = `<i data-lucide="${THEME_ICONS[theme]}"></i>`;
  icons();
}

function bindTheme() {
  applyTheme(currentTheme());
  $("#btn-theme").addEventListener("click", () => {
    const next = THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length];
    applyTheme(next);
  });
}

/* ---------------- back to top ---------------- */

function bindSeen() {
  window.addEventListener("pagehide", () => flushSeen(true));
  document.addEventListener("visibilitychange", () => { if (document.hidden) flushSeen(true); });
}

function bindToTop() {
  $("#btn-top").addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
}

async function init() {
  applyStaticI18n();
  bindTheme();
  bindToTop();
  bindSeen();
  bind();
  bindOutages();
  bindChats();
  bindWatch();
  bindDigestView();
  bindQuiz();
  icons();
  const [view, panel] = location.hash.replace("#", "").split("/");
  showView(["settings", "outages", "chats", "watch", "digest"].includes(view) ? view : "feed", panel);
  const s = await refreshStatus();
  api("GET", "/api/llm/scout").then(scoutBadge).catch(() => {});
  try {
    await resendPendingSeen();
    await loadDigests();
    if (s?.digest.running) attachProgress();
    else await loadDigest();
  } catch (e) { toast(e.message, "error"); }
  setInterval(refreshStatus, 20000);
}

init();
