/* Morning News — UI */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  digests: [],
  current: null,       // {digest, items}
  hiddenOpen: false,   // "Скрыто: N" block expanded
  source: null,        // EventSource
  status: null,
};

const STATUS_LABELS = { done: "Готово", failed: "Ошибка", cancelled: "Остановлено", running: "Формируется" };
const KIND_LABELS = { video: "Видео", document: "Файл", preview: "Превью ссылки" };
const RULE_KIND_LABELS = { manual: "Вручную", topic: "Тема", source: "Источник", type: "Тип новостей" };

/* ---------------- helpers ---------------- */

function icons() {
  if (window.lucide) window.lucide.createIcons();
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(method, url, body) {
  const opts = { method, headers: {} };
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
    throw new Error(detail || `Ошибка ${res.status}`);
  }
  return data;
}

/* action: optional {label, onClick} — a button inside the toast (e.g. "Отменить"). */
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
  const date = d.toLocaleDateString("ru-RU", { day: "numeric", month: "long", weekday: "long" });
  if (dayKey(d) === dayKey(today)) return `Сегодня, ${date}`;
  if (dayKey(d) === dayKey(yesterday)) return `Вчера, ${date}`;
  return date;
}

function fmtTime(iso) {
  return new Date(iso).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}

function fmtDateTime(iso) {
  return new Date(iso).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function times(n) {
  const mod10 = n % 10, mod100 = n % 100;
  return mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? `${n} раза` : `${n} раз`;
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
  else history.replaceState(null, "", "#feed");
}

function showPanel(panel) {
  $$(".side-tab").forEach(t => t.classList.toggle("active", t.dataset.panel === panel));
  $$(".panel").forEach(p => p.classList.toggle("hidden", p.id !== `panel-${panel}`));
  history.replaceState(null, "", `#settings/${panel}`);
  ({ telegram: renderTelegram, channels: loadChannels, prefs: () => { loadFilters(); loadProfile(); }, llm: renderLLM })[panel]?.();
}

/* ---------------- status ---------------- */

async function refreshStatus() {
  try {
    const s = await api("GET", "/api/status");
    state.status = s;
    const tgOk = s.telegram.authorized;
    $("#pill-tg").className = `pill ${tgOk ? "ok" : "bad"}`;
    $("#pill-tg").title = tgOk ? `Telegram: ${s.telegram.user?.name || "подключён"}` : "Telegram не подключён";
    $("#pill-llm").className = `pill ${s.llm.online ? "ok" : "bad"}`;
    $("#pill-llm").title = s.llm.online ? `LM Studio: ${s.llm.model}` : `LM Studio недоступна`;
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

function updatePeriodHint() {
  const p = state.status?.next_period;
  const hint = $("#period-hint");
  if (!p || !state.status.channels) { hint.textContent = ""; return; }
  if (!p.since) {
    hint.textContent = `Первая сводка: новости с ${fmtDateTime(yesterdayStart().toISOString())} по текущий момент`;
    return;
  }
  hint.textContent = `Новости с прошлого получения (${fmtDateTime(p.since)}) по текущий момент`
    + (p.has_unfetched ? " · новые каналы — со вчерашнего дня" : "");
}

/* ---------------- feed: digests ---------------- */

async function loadDigests() {
  state.digests = await api("GET", "/api/digests");
  const sel = $("#history-select");
  sel.innerHTML = state.digests.map(d =>
    `<option value="${d.id}">${fmtDateTime(d.started_at)} · ${d.shown} новостей${d.status !== "done" ? " · " + STATUS_LABELS[d.status] : ""}</option>`
  ).join("");
  updatePeriodHint();
}

async function loadDigest(id) {
  state.current = await api("GET", id ? `/api/digests/${id}` : "/api/digests/latest");
  if (state.current.digest) $("#history-select").value = state.current.digest.id;
  renderFeed();
}

function renderFeed() {
  const feed = $("#feed");
  const data = state.current;
  if (!data?.digest) {
    $("#digest-bar").classList.add("hidden");
    feed.innerHTML = emptyState();
    icons();
    return;
  }
  const d = data.digest;
  $("#digest-bar").classList.remove("hidden");
  const meta = [
    `<span><i data-lucide="calendar"></i>${fmtDateTime(d.period_from)} — ${fmtDateTime(d.period_to)}</span>`,
    `<span><i data-lucide="inbox"></i>${d.total} собрано</span>`,
    `<span><i data-lucide="eye"></i>${d.shown} показано</span>`,
    `<span><i data-lucide="eye-off"></i>${d.hidden} скрыто</span>`,
  ];
  if (d.status !== "done") meta.push(`<span class="warn"><i data-lucide="triangle-alert"></i>${esc(STATUS_LABELS[d.status])}</span>`);
  if (d.errors) meta.push(`<span class="warn" title="${esc(d.error || "")}"><i data-lucide="circle-alert"></i>${d.errors} ошибок</span>`);
  $("#digest-meta").innerHTML = meta.join("");

  const items = data.items.filter(i => !i.hidden);
  const hiddenItems = data.items.filter(i => i.hidden);
  const html = [];
  if (!items.length) {
    html.push(`<div class="card empty"><i data-lucide="coffee"></i><h3>Новостей нет</h3>
      <p>${d.total ? "Все новости за период отфильтрованы вашими правилами." : "За выбранный период в каналах ничего не публиковалось."}</p></div>`);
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
  if (hiddenItems.length) {
    html.push(`
      <details class="card hidden-block" id="hidden-block"${state.hiddenOpen ? " open" : ""}>
        <summary><i data-lucide="eye-off"></i><span>Скрыто: ${hiddenItems.length}</span><i data-lucide="chevron-down" class="chev"></i></summary>
        <div class="hidden-list">${hiddenItems.map(renderPost).join("")}</div>
      </details>`);
  }
  feed.innerHTML = html.join("");
  const block = $("#hidden-block");
  if (block) block.ontoggle = () => { state.hiddenOpen = block.open; };
  icons();
}

function hideReason(item) {
  const reason = item.rule_text || item.reason || "Скрыто фильтром";
  const review = item.rule_id && item.rule_needs_review ? `
    <div class="rule-review">
      <i data-lucide="lightbulb"></i>
      <span class="grow">Это правило уже ${times(item.rule_false_hides)} скрыло лишнее — измените или выключите его.</span>
      <button class="btn small" data-rule-edit><i data-lucide="pencil"></i>Изменить</button>
      ${item.rule_active ? `<button class="btn small" data-rule-off="${item.rule_id}"><i data-lucide="power"></i>Выключить</button>` : ""}
    </div>` : "";
  return `
    <div class="hide-reason">
      <i data-lucide="eye-off"></i>
      <span class="grow">${esc(reason)}${item.rule_id && !item.rule_active ? ` <span class="muted">(правило выключено)</span>` : ""}</span>
      <button class="btn small" data-restore="${item.id}"><i data-lucide="undo-2"></i>Зря скрыто</button>
    </div>${review}`;
}

function renderPost(item) {
  const media = item.media || [];
  const cls = media.length === 1 ? "n1" : media.length === 2 ? "n2" : media.length === 3 ? "n3" : "many";
  const mediaHtml = media.length ? `<div class="post-media ${cls}">${media.map(m => `
      <div class="m" data-full="${esc(m.url)}">
        <img src="${esc(m.url)}" alt="" loading="lazy">
        ${KIND_LABELS[m.kind] ? `<span class="media-badge"><i data-lucide="${m.kind === "video" ? "play" : m.kind === "preview" ? "link" : "file"}"></i>${KIND_LABELS[m.kind]}</span>` : ""}
      </div>`).join("")}</div>` : "";
  const channelSub = item.channel_username ? `@${esc(item.channel_username)} · ` : "";
  return `
    <article class="card post${item.hidden ? " is-hidden" : ""}" data-item="${item.id}">
      <div class="post-head">
        ${avatar(item.channel_avatar, item.channel_title)}
        <div>
          <div class="post-channel">${esc(item.channel_title)}</div>
          <div class="post-time"><i data-lucide="clock"></i>${channelSub}${fmtDateTime(item.posted_at)}</div>
        </div>
        <div class="post-actions">
          ${item.hidden ? "" : `<button class="btn ghost small dislike-btn" data-dislike="${item.id}" title="Не показывать похожее" aria-haspopup="menu"><i data-lucide="eye-off"></i><span>Не показывать похожее</span></button>`}
          <a class="icon-btn post-link" href="${esc(item.link)}" target="_blank" rel="noopener noreferrer" title="Открыть в Telegram"><i data-lucide="external-link"></i></a>
        </div>
      </div>
      ${item.hidden ? hideReason(item) : item.reason?.startsWith("Ошибка") ? `<div class="hide-reason"><i data-lucide="circle-alert"></i>${esc(item.reason)}</div>` : ""}
      ${mediaHtml}
      <div class="post-text">${sanitize(item.text_html)}</div>
    </article>`;
}

function emptyState() {
  const s = state.status;
  if (s && !s.telegram.authorized) {
    return `<div class="card empty"><i data-lucide="send"></i><h3>Подключите Telegram</h3>
      <p>Чтобы собирать новости, авторизуйтесь в Telegram.</p>
      <button class="btn primary" onclick="showView('settings','telegram')"><i data-lucide="settings"></i>Открыть настройки</button></div>`;
  }
  if (s && !s.channels) {
    return `<div class="card empty"><i data-lucide="radio-tower"></i><h3>Добавьте каналы</h3>
      <p>Укажите Telegram-каналы, из которых собирать новости.</p>
      <button class="btn primary" onclick="showView('settings','channels')"><i data-lucide="plus"></i>Добавить каналы</button></div>`;
  }
  return `<div class="card empty"><i data-lucide="sun"></i><h3>Доброе утро!</h3>
    <p>Нажмите «Получить новости» — соберу всё, что вышло с прошлого раза.</p></div>`;
}

/* ---------------- feed: "Не показывать похожее" ---------------- */

const dislike = { itemId: null, kind: null, token: 0 };

function findItem(id) {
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
  body.innerHTML = `<p class="muted rule-loading"><i data-lucide="loader-circle" class="spin"></i> Нейросеть формулирует правило…</p>`;
  icons();
  try {
    const r = await api("POST", `/api/items/${dislike.itemId}/suggest_rule`, { kind: dislike.kind });
    if (token !== dislike.token) return;
    body.innerHTML = `
      <p class="muted">Правило можно отредактировать. Новости, которые касаются вас лично, оно не скроет.</p>
      <textarea id="rule-text" rows="3">${esc(r.text)}</textarea>
      <div class="row end">
        <button class="btn" data-close><i data-lucide="x"></i>Отмена</button>
        <button class="btn primary" id="rule-save"><i data-lucide="check"></i><span>Сохранить</span></button>
      </div>`;
    icons();
    const text = $("#rule-text");
    text.focus();
    text.setSelectionRange(text.value.length, text.value.length);
    text.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) $("#rule-save").click(); };
    $("#rule-save").onclick = e => withBusy(e.currentTarget, saveRule);
  } catch (e) {
    if (token !== dislike.token) return;
    body.innerHTML = `
      <div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>
      <div class="row end">
        <button class="btn" data-close><i data-lucide="x"></i>Отмена</button>
        <button class="btn primary" id="rule-retry"><i data-lucide="refresh-cw"></i>Повторить</button>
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
  const text = $("#rule-text").value.trim();
  if (!text) { toast("Правило не может быть пустым", "error"); return; }
  const itemId = dislike.itemId;
  const r = await api("POST", "/api/filters/from_item", { item_id: itemId, kind: dislike.kind, text });
  closeRuleModal();
  await animateOut(itemId);
  await reloadCurrent();
  toast("Скрыто по правилу", "success", {
    label: "Отменить",
    onClick: async () => {
      await api("POST", `/api/filters/${r.rule.id}/undo`, { item_id: itemId });
      await reloadCurrent();
      toast("Правило удалено, новость возвращена");
    },
  });
}

async function restoreItem(button) {
  await withBusy(button, async () => {
    const id = Number(button.dataset.restore);
    const r = await api("POST", `/api/items/${id}/restore`);
    await animateOut(id);
    await reloadCurrent();
    if (r.rule?.needs_review && r.rule.active) {
      toast(`Правило «${r.rule.rule}» уже ${times(r.rule.false_hides)} скрыло лишнее — измените или выключите его`, "info",
        { label: "К правилам", onClick: () => showView("settings", "prefs") });
    } else {
      toast("Новость возвращена в ленту", "success");
    }
  });
}

async function disableRule(button) {
  await withBusy(button, async () => {
    await api("PATCH", `/api/filters/${button.dataset.ruleOff}`, { active: false });
    toast("Правило выключено", "success");
    await reloadCurrent();
  });
}

/* ---------------- feed: building & progress ---------------- */

async function buildDigest() {
  const btn = $("#btn-build");
  await withBusy(btn, async () => {
    await api("POST", "/api/digest/start", { first_since: yesterdayStart().toISOString() });
    attachProgress();
  });
}

async function resetDigests(button) {
  if (!confirm("Удалить все собранные сводки и новости?\n\nСледующее «Получить новости» соберёт всё заново со вчерашнего дня. Каналы и правила останутся.")) return;
  await withBusy(button, async () => {
    await api("POST", "/api/digests/reset");
    state.current = null;
    toast("Новости удалены — можно собрать сводку заново", "success");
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
    $("#progress-phase").textContent = `Сбор новостей: канал ${Math.min(p.channels_done + 1, p.channels_total)} из ${p.channels_total}`;
    $("#bar-caption").textContent = p.current_channel ? `Читаю «${p.current_channel}»…` : "";
    percent = p.channels_total ? (p.channels_done / p.channels_total) * 100 : 0;
    fill.classList.toggle("indeterminate", p.channels_done === 0);
  } else {
    $("#progress-phase").textContent = p.llm_used ? "Нейросеть фильтрует новости…" : "Загрузка новостей…";
    $("#bar-caption").textContent = `${p.processed} из ${p.total}`;
    percent = p.total ? (p.processed / p.total) * 100 : 100;
    fill.classList.remove("indeterminate");
  }
  fill.style.width = `${percent}%`;
  $("#bar-percent").textContent = `${Math.floor(percent)}%`;
  $("#st-total").textContent = p.total;
  $("#st-processed").textContent = p.processed;
  $("#st-shown").textContent = p.shown;
  $("#st-hidden").textContent = p.hidden;
  $("#st-elapsed").textContent = fmtDuration(p.elapsed);
  $("#st-eta").textContent = fmtDuration(p.eta);
  $("#st-estimate").textContent = fmtDuration(p.estimated_total);
}

async function finishProgress(p) {
  $("#progress-card").classList.add("hidden");
  $("#btn-build").disabled = false;
  $("#btn-reset").disabled = false;
  if (p?.status === "done") toast(`Сводка готова: ${p.shown} новостей, скрыто ${p.hidden}`, "success");
  else if (p?.status === "failed") toast(`Ошибка: ${p.error}`, "error");
  else if (p?.status === "cancelled") toast("Остановлено — при следующем запуске эти новости соберутся снова", "info");
  await refreshStatus();
  await loadDigests();
  await loadDigest(p?.digest_id);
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
        <p><b>Нужны ключи Telegram API.</b> Получите <code>api_id</code> и <code>api_hash</code> на
        <a href="https://my.telegram.org/apps" target="_blank" rel="noopener">my.telegram.org/apps</a>,
        впишите их в файл <code>.env</code> (<code>TG_API_ID</code>, <code>TG_API_HASH</code>, <code>TG_PHONE</code>)
        и перезапустите контейнер: <code>docker compose up -d</code>.</p>
      </div></div>`;
  } else if (s.authorized) {
    body.innerHTML = `
      <div class="callout ok"><i data-lucide="circle-check"></i><div class="user-card">
        <div><p><b>${esc(s.user.name)}</b> ${s.user.username ? `<span class="muted">@${esc(s.user.username)}</span>` : ""}</p>
        <p class="muted">${esc(s.user.phone)} · <span class="badge ok"><i data-lucide="plug"></i>подключено</span></p></div>
      </div></div>
      <div class="row"><button class="btn danger" id="tg-logout"><i data-lucide="log-out"></i>Отключить Telegram</button></div>`;
    $("#tg-logout").onclick = e => withBusy(e.currentTarget, async () => {
      if (!confirm("Выйти из Telegram? Сессия будет удалена.")) return;
      await api("POST", "/api/telegram/logout");
      toast("Telegram отключён");
      await renderTelegram(); refreshStatus();
    });
  } else {
    const step = s.password_needed ? "password" : s.code_sent ? "code" : "phone";
    body.innerHTML = `
      ${s.error ? `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(s.error)}</p></div>` : ""}
      <p class="muted">Вход выполняется под вашим аккаунтом — так можно читать любые каналы, на которые вы подписаны. Сессия хранится локально в <code>data/</code>.</p>
      <div class="field">
        <label><i data-lucide="phone"></i> Телефон</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="phone"></i><input id="tg-phone" placeholder="${s.phone_in_env ? esc(s.phone_hint) + " (из .env)" : "+380…"}" ${s.phone_in_env ? "disabled" : ""}></div>
          <button class="btn ${step === "phone" ? "primary" : ""}" id="tg-send"><i data-lucide="message-square-code"></i>${step === "phone" ? "Получить код" : "Отправить снова"}</button>
        </div>
      </div>
      ${step === "code" ? `
      <div class="field">
        <label>Код из Telegram</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="hash"></i><input id="tg-code" inputmode="numeric" autocomplete="one-time-code" placeholder="12345"></div>
          <button class="btn primary" id="tg-signin"><i data-lucide="log-in"></i>Войти</button>
        </div>
      </div>` : ""}
      ${step === "password" ? `
      <div class="field">
        <label>Пароль двухфакторной аутентификации</label>
        <div class="row" style="margin:0">
          <div class="input-icon"><i data-lucide="lock"></i><input id="tg-password" type="password" autocomplete="current-password"></div>
          <button class="btn primary" id="tg-pass"><i data-lucide="log-in"></i>Подтвердить</button>
        </div>
        <p class="muted">Можно задать <code>TG_PASSWORD</code> в <code>.env</code>, чтобы не вводить вручную.</p>
      </div>` : ""}`;

    $("#tg-send").onclick = e => withBusy(e.currentTarget, async () => {
      await api("POST", "/api/telegram/send_code", { phone: $("#tg-phone").value || null });
      toast("Код отправлен в Telegram", "success");
      await renderTelegram();
      $("#tg-code")?.focus();
    });
    const signIn = e => withBusy(e.currentTarget || $("#tg-signin"), async () => {
      const r = await api("POST", "/api/telegram/sign_in", { code: $("#tg-code").value });
      if (!r.password_needed) toast("Telegram подключён", "success");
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
        toast("Telegram подключён", "success");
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
    list.innerHTML = `<div class="list-empty"><i data-lucide="radio-tower"></i>Каналов пока нет</div>`;
  } else {
    list.innerHTML = channels.map(c => `
      <div class="list-item${c.enabled ? "" : " disabled"}">
        ${avatar(c.avatar, c.title)}
        <div class="grow">
          <div class="title">${esc(c.title)}</div>
          <div class="sub">${c.username ? `@${esc(c.username)}` : "приватный канал"}</div>
        </div>
        <label class="switch" title="${c.enabled ? "Выключить" : "Включить"}"><input type="checkbox" data-toggle="${c.id}" ${c.enabled ? "checked" : ""}><span class="slider"></span></label>
        <button class="icon-btn danger" data-del="${c.id}" title="Удалить"><i data-lucide="trash-2"></i></button>
      </div>`).join("");
  }
  $$("[data-toggle]", list).forEach(el => el.onchange = async () => {
    try { await api("PATCH", `/api/channels/${el.dataset.toggle}`, { enabled: el.checked }); }
    catch (e) { toast(e.message, "error"); }
    loadChannels();
  });
  $$("[data-del]", list).forEach(el => el.onclick = () => withBusy(el, async () => {
    if (!confirm("Удалить канал из источников?")) return;
    await api("DELETE", `/api/channels/${el.dataset.del}`);
    loadChannels(); refreshStatus();
  }));
  icons();
}

async function addChannel(payload, button) {
  return withBusy(button, async () => {
    const ch = await api("POST", "/api/channels", payload);
    toast(`Канал «${ch.title}» добавлен`, "success");
    loadChannels(); refreshStatus();
    return ch;
  });
}

let dialogsCache = [];

async function openDialogs(button) {
  await withBusy(button, async () => {
    dialogsCache = await api("GET", "/api/telegram/dialogs");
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
        <div class="sub">${d.broadcast ? "канал" : "группа"}${d.username ? ` · @${esc(d.username)}` : ""}</div>
      </div>
      ${d.added ? `<span class="badge ok"><i data-lucide="check"></i>добавлен</span>`
                : `<button class="btn small" data-add="${d.tg_id}"><i data-lucide="plus"></i>Добавить</button>`}
    </div>`).join("") : `<div class="list-empty">Ничего не найдено</div>`;
  $$("[data-add]", $("#dialogs-list")).forEach(el => el.onclick = async () => {
    const ch = await addChannel({ tg_id: Number(el.dataset.add) }, el);
    if (ch) {
      dialogsCache.find(d => d.tg_id === Number(el.dataset.add)).added = true;
      renderDialogs();
    }
  });
  icons();
}

/* ---------------- settings: preferences ---------------- */

async function loadFilters() {
  const list = $("#filters-list");
  let filters;
  try { filters = await api("GET", "/api/filters"); }
  catch (e) { toast(e.message, "error"); return; }
  if (!filters.length) {
    list.innerHTML = `<div class="list-empty"><i data-lucide="filter-x"></i>Фильтров нет — в ленту попадут все новости</div>`;
  } else {
    list.innerHTML = filters.map((f, i) => `
      <div class="list-item filter-item${f.active ? "" : " disabled"}" data-id="${f.id}">
        <div class="filter-icon"><b>${i + 1}</b></div>
        <div class="grow">
          <div class="rule">${esc(f.rule)}</div>
          <div class="source"><i data-lucide="message-square-quote"></i><span>${esc(f.source_text)}</span></div>
          <div class="rule-meta">
            <span class="badge">${esc(RULE_KIND_LABELS[f.kind] || f.kind)}</span>
            <span class="badge" title="Сколько новостей скрыло правило"><i data-lucide="eye-off"></i>скрыто ${f.hits}</span>
            <span class="badge${f.needs_review ? " warn" : ""}" title="Сколько раз вы нажали «Зря скрыто»"><i data-lucide="undo-2"></i>зря скрыто ${f.false_hides}</span>
            ${f.active ? "" : `<span class="badge"><i data-lucide="power-off"></i>выключено</span>`}
          </div>
          ${f.needs_review && f.active ? `<div class="rule-review"><i data-lucide="lightbulb"></i><span>Правило несколько раз скрыло нужное — уточните его текст или выключите.</span></div>` : ""}
        </div>
        <button class="btn small" data-active="${f.active ? 0 : 1}"><i data-lucide="${f.active ? "power-off" : "power"}"></i>${f.active ? "Выключить" : "Включить"}</button>
        <button class="icon-btn" data-edit title="Редактировать"><i data-lucide="pencil"></i></button>
        <button class="icon-btn danger" data-del title="Удалить"><i data-lucide="trash-2"></i></button>
      </div>`).join("");
  }
  $$(".filter-item", list).forEach(row => {
    const id = row.dataset.id;
    $("[data-del]", row).onclick = e => withBusy(e.currentTarget, async () => {
      if (!confirm("Удалить правило?")) return;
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
          <button class="btn small" data-cancel><i data-lucide="x"></i>Отмена</button>
          <button class="btn small primary" data-save><i data-lucide="check"></i>Сохранить</button>
        </div>`;
      icons();
      $("[data-cancel]", ruleEl).onclick = loadFilters;
      $("[data-save]", ruleEl).onclick = e => withBusy(e.currentTarget, async () => {
        await api("PUT", `/api/filters/${id}`, { rule: $("textarea", ruleEl).value });
        toast("Правило сохранено", "success");
        loadFilters();
      });
    };
  });
  icons();
}

async function loadProfile() {
  try { $("#profile-input").value = (await api("GET", "/api/profile")).text; }
  catch (e) { toast(e.message, "error"); }
}

async function saveProfile(ev) {
  ev.preventDefault();
  await withBusy($("#btn-profile"), async () => {
    await api("PUT", "/api/profile", { text: $("#profile-input").value });
    toast("Сохранено", "success");
  });
}

async function addFilter(ev) {
  ev.preventDefault();
  const btn = $("#btn-filter");
  const label = $("span", btn);
  const text = $("#filter-input").value.trim();
  if (!text) return;
  label.textContent = "Нейросеть думает…";
  await withBusy(btn, async () => {
    const f = await api("POST", "/api/filters", { text });
    $("#filter-input").value = "";
    toast(`Правило добавлено: ${f.rule}`, "success");
    loadFilters(); refreshStatus();
  });
  label.textContent = "Добавить";
}

/* ---------------- settings: LLM ---------------- */

async function renderLLM() {
  const body = $("#llm-body");
  body.innerHTML = `<p class="muted"><i data-lucide="loader-circle" class="spin"></i> Проверяю LM Studio…</p>`;
  icons();
  let s;
  try { s = await api("GET", "/api/llm/status"); }
  catch (e) { body.innerHTML = `<div class="callout bad"><i data-lucide="circle-alert"></i><p>${esc(e.message)}</p></div>`; icons(); return; }
  const options = s.models.map(m =>
    `<option value="${esc(m.id)}" ${s.selected === m.id ? "selected" : ""}>${esc(m.id)}${m.loaded ? " — загружена" : ""}</option>`).join("");
  body.innerHTML = `
    <div class="callout ${s.online ? "ok" : "bad"}"><i data-lucide="${s.online ? "circle-check" : "circle-alert"}"></i><div>
      <p><b>${s.online ? "LM Studio доступна" : "LM Studio недоступна"}</b> <span class="muted">${esc(s.url)}</span></p>
      ${s.online ? `<p class="muted">Используется модель: <b>${esc(s.model)}</b> · параллельных запросов: ${s.concurrency}</p>`
                 : `<p class="muted">${esc(s.error || "")}</p><p class="muted">Запустите сервер в LM Studio (Developer → Start Server) и загрузите модель. На Linux включите «Serve on Local Network».</p>`}
    </div></div>
    ${s.online ? `
    <div class="field">
      <label>Модель</label>
      <div class="row" style="margin:0">
        <label class="select-wrap" style="flex:1"><i data-lucide="box"></i>
          <select id="llm-model" style="width:100%">
            <option value="">Авто${s.env_model ? ` (из .env: ${esc(s.env_model)})` : " (первая загруженная)"}</option>${options}
          </select></label>
        <button class="btn" id="llm-refresh" title="Обновить"><i data-lucide="refresh-cw"></i></button>
      </div>
    </div>` : `<div class="row"><button class="btn" id="llm-refresh"><i data-lucide="refresh-cw"></i>Проверить снова</button></div>`}`;
  $("#llm-refresh").onclick = () => { renderLLM(); refreshStatus(); };
  if ($("#llm-model")) {
    $("#llm-model").onchange = async e => {
      try { await api("PUT", "/api/llm/model", { model: e.target.value }); toast("Модель сохранена", "success"); }
      catch (err) { toast(err.message, "error"); }
      renderLLM(); refreshStatus();
    };
  }
  icons();
}

/* ---------------- init ---------------- */

function bind() {
  $$(".tab").forEach(t => t.onclick = () => showView(t.dataset.view));
  $$(".side-tab").forEach(t => t.onclick = () => showPanel(t.dataset.panel));
  $("#btn-build").onclick = buildDigest;
  $("#btn-reset").onclick = e => resetDigests(e.currentTarget);
  $("#btn-cancel").onclick = e => withBusy(e.currentTarget, () => api("POST", "/api/digest/cancel"));
  $("#history-select").onchange = e => loadDigest(e.target.value).catch(err => toast(err.message, "error"));

  $("#channel-form").onsubmit = async e => {
    e.preventDefault();
    const input = $("#channel-input");
    if (!input.value.trim()) return;
    if (await addChannel({ ref: input.value }, $("button[type=submit]", e.target))) input.value = "";
  };
  $("#btn-dialogs").onclick = e => openDialogs(e.currentTarget);
  $("#dialogs-search").oninput = renderDialogs;
  $("#modal").onclick = e => { if (e.target.id === "modal" || e.target.closest("[data-close]")) $("#modal").classList.add("hidden"); };

  $("#filter-form").onsubmit = addFilter;
  $("#filter-input").onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) addFilter(e); };
  $("#profile-form").onsubmit = saveProfile;

  $("#dislike-menu").onclick = e => {
    const item = e.target.closest("[data-kind]");
    if (item) chooseDislikeKind(item.dataset.kind);
  };
  document.addEventListener("click", e => {
    if (!e.target.closest("#dislike-menu, [data-dislike]")) closeDislikeMenu();
  });
  window.addEventListener("scroll", closeDislikeMenu, { passive: true });
  window.addEventListener("resize", closeDislikeMenu);
  $("#rule-modal").onclick = e => { if (e.target.id === "rule-modal" || e.target.closest("[data-close]")) closeRuleModal(); };

  $("#feed").onclick = e => {
    const action = e.target.closest("[data-dislike], [data-restore], [data-rule-off], [data-rule-edit]");
    if (action) {
      if (action.dataset.dislike) openDislikeMenu(action);
      else if (action.dataset.restore) restoreItem(action);
      else if (action.dataset.ruleOff) disableRule(action);
      else showView("settings", "prefs");
      return;
    }
    const media = e.target.closest("[data-full]");
    if (media) {
      $("#lightbox img").src = media.dataset.full;
      $("#lightbox").classList.remove("hidden");
    }
    const spoiler = e.target.closest(".spoiler");
    if (spoiler) spoiler.classList.add("open");
  };
  $("#lightbox").onclick = () => $("#lightbox").classList.add("hidden");
  document.onkeydown = e => {
    if (e.key === "Escape") {
      $("#lightbox").classList.add("hidden");
      $("#modal").classList.add("hidden");
      closeDislikeMenu();
      closeRuleModal();
    }
  };
}

/* ---------------- theme ---------------- */

const THEMES = ["system", "light", "dark"];
const THEME_META = {
  system: { icon: "sun-moon", label: "Тема: как в системе" },
  light: { icon: "sun", label: "Тема: светлая" },
  dark: { icon: "moon", label: "Тема: тёмная" },
};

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
  const meta = THEME_META[theme];
  btn.title = meta.label;
  btn.setAttribute("aria-label", meta.label);
  btn.innerHTML = `<i data-lucide="${meta.icon}"></i>`;
  icons();
}

function bindTheme() {
  applyTheme(currentTheme());
  $("#btn-theme").addEventListener("click", () => {
    const next = THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length];
    applyTheme(next);
  });
}

async function init() {
  bindTheme();
  bind();
  icons();
  const [view, panel] = location.hash.replace("#", "").split("/");
  showView(view === "settings" ? "settings" : "feed", panel);
  const s = await refreshStatus();
  try {
    await loadDigests();
    if (s?.digest.running) attachProgress();
    else await loadDigest();
  } catch (e) { toast(e.message, "error"); }
  setInterval(refreshStatus, 20000);
}

init();
