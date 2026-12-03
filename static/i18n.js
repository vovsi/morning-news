/* Morning News — UI translations. Plural entries are {one, few, many, other} picked by Intl.PluralRules. */
"use strict";

const LANGS = { en: { name: "English", locale: "en-GB" }, ru: { name: "Русский", locale: "ru-RU" } };
const DEFAULT_LANG = "en";

const I18N = {
  en: {
    "nav.feed": "Feed",
    "nav.settings": "Settings",

    "hero.title": "Morning digest",
    "hero.reset": "Reset news",
    "hero.reset_title": "Delete collected news and collect it again",
    "hero.build": "Get news",
    "hero.refilter": "Filter again",
    "hero.refilter_title": "Check news shown in the feed against the current rules again",

    "progress.collecting_init": "Collecting news…",
    "progress.stop": "Stop",
    "progress.channel": "Collecting news: channel {n} of {total}",
    "progress.reading": "Reading “{channel}”…",
    "progress.filtering": "The AI is filtering news…",
    "progress.loading": "Loading news…",
    "progress.dedup": "Removing duplicates…",
    "progress.of": "{n} of {total}",

    "stat.collected": "collected",
    "stat.processed": "processed",
    "stat.shown": "shown",
    "stat.hidden": "hidden",
    "stat.duplicates": "duplicates",
    "stat.elapsed": "elapsed",
    "stat.eta": "remaining",
    "stat.estimate": "total time",

    "status.done": "Done",
    "status.failed": "Failed",
    "status.cancelled": "Stopped",
    "status.running": "In progress",

    "kind.video": "Video",
    "kind.document": "File",
    "kind.preview": "Link preview",

    "rulekind.manual": "Manual",
    "rulekind.topic": "Topic",
    "rulekind.source": "Source",
    "rulekind.type": "News type",

    "common.add": "Add",
    "common.save": "Save",
    "common.cancel": "Cancel",
    "common.search": "Search…",
    "common.edit": "Edit",
    "common.edit_title": "Edit",
    "common.delete": "Delete",
    "common.enable": "Enable",
    "common.disable": "Disable",
    "common.retry": "Retry",
    "common.undo": "Undo",
    "common.to_top": "Back to top",
    "common.refresh": "Refresh",
    "error.http": "Error {status}",

    "day.today": "Today, {date}",
    "day.yesterday": "Yesterday, {date}",
    "plural.times": { one: "{n} time", other: "{n} times" },
    "plural.news": { one: "{n} item", other: "{n} items" },
    "plural.errors": { one: "{n} error", other: "{n} errors" },

    "pill.tg_ok": "Telegram: {name}",
    "pill.tg_connected": "connected",
    "pill.tg_off": "Telegram is not connected",
    "pill.llm_ok": "LM Studio: {model}",
    "pill.llm_off": "LM Studio is unavailable",

    "theme.system": "Theme: system",
    "theme.light": "Theme: light",
    "theme.dark": "Theme: dark",

    "period.first": "First digest: news from {date} until now",
    "period.since": "News since the last fetch ({date}) until now",
    "period.new_channels": " · new channels — since yesterday",

    "meta.collected": "{n} collected",
    "meta.shown": "{n} shown",
    "meta.hidden": "{n} hidden",
    "meta.duplicates": { one: "{n} duplicate removed", other: "{n} duplicates removed" },
    "meta.duplicates_title": "The same news from other channels — listed under “Also in” on the card",

    "feed.empty_title": "No news",
    "feed.empty_filtered": "All news for this period was filtered out by your rules.",
    "feed.empty_none": "Nothing was posted in the channels during this period.",
    "feed.hidden_count": "Hidden: {n}",
    "feed.seen_count": "Already seen: {n}",
    "feed.all_seen_title": "All caught up",
    "feed.all_seen": "You have already seen all news of this digest.",

    "hide.default_reason": "Hidden by a filter",
    "hide.review": "This rule has already hidden the wrong news {times} — edit or disable it.",
    "hide.rule_off": "(rule disabled)",
    "hide.restore": "Wrongly hidden",

    "post.summary": "Briefly",
    "post.full": "Full text",
    "post.dislike": "Don't show similar",
    "post.open_tg": "Open in Telegram",
    "post.also_in": "Also in:",
    "post.sources": "Sources ({n}):",
    "sources.title": "Original posts",

    "empty.tg_title": "Connect Telegram",
    "empty.tg_text": "Sign in to Telegram to collect news.",
    "empty.open_settings": "Open settings",
    "empty.ch_title": "Add channels",
    "empty.ch_text": "Choose the Telegram channels to collect news from.",
    "empty.add_channels": "Add channels",
    "empty.welcome_title": "Good morning!",
    "empty.welcome_text": "Press “Get news” — I'll collect everything posted since last time.",

    "dislike.title": "Don't show similar",
    "dislike.topic": "This topic",
    "dislike.type": "This type of news",

    "rule.thinking": "The AI is drafting a rule…",
    "rule.editable": "You can edit the rule. It never hides news that concerns you personally.",
    "rule.empty": "The rule can't be empty",
    "rule.hidden_toast": "Hidden by the rule",
    "rule.undone": "Rule deleted, the news item is back",
    "rule.disabled": "Rule disabled",
    "review.title": "The rule hides the wrong news",
    "review.text": "This rule has already hidden the wrong news {times}. Edit, keep or delete it.",
    "review.keep": "Keep",
    "review.deleted": "Rule deleted, the news it hid are back",
    "restore.done": "The news item is back in the feed",

    "reset.confirm": "Delete all collected digests and news?\n\nThe next “Get news” will collect everything again since yesterday. Channels and rules are kept.",
    "reset.done": "News deleted — you can build the digest again",

    "done.toast": "Digest ready: {shown}, {hidden} hidden",
    "refilter.toast": "Filtered again: {hidden} more hidden",
    "refilter.cancelled": "Filtering stopped",
    "failed.toast": "Error: {error}",
    "cancelled.toast": "Stopped — these news will be collected again next time",

    "side.channels": "Channels",
    "side.prefs": "My rules",
    "side.llm": "AI model",
    "side.interface": "Interface",

    "tg.title": "Telegram connection",
    "tg.need_keys": "<b>Telegram API keys are required.</b> Get <code>api_id</code> and <code>api_hash</code> at {link}, put them into <code>.env</code> (<code>TG_API_ID</code>, <code>TG_API_HASH</code>, <code>TG_PHONE</code>) and restart the container: <code>docker compose up -d</code>.",
    "tg.connected": "connected",
    "tg.logout": "Disconnect Telegram",
    "tg.logout_confirm": "Sign out of Telegram? The session will be deleted.",
    "tg.logged_out": "Telegram disconnected",
    "tg.login_hint": "You sign in with your own account, so any channel you're subscribed to can be read. The session is stored locally in <code>data/</code>.",
    "tg.phone": "Phone",
    "tg.from_env": "(from .env)",
    "tg.get_code": "Get code",
    "tg.resend": "Send again",
    "tg.code_label": "Code from Telegram",
    "tg.sign_in": "Sign in",
    "tg.password_label": "Two-factor authentication password",
    "tg.confirm": "Confirm",
    "tg.password_hint": "You can set <code>TG_PASSWORD</code> in <code>.env</code> so you don't have to type it.",
    "tg.code_sent": "Code sent to Telegram",
    "tg.connected_toast": "Telegram connected",

    "channels.title": "Source channels",
    "channels.hint": "Enter a @username, a t.me link or pick one of your subscriptions.",
    "channels.placeholder": "@channel or https://t.me/channel",
    "channels.from_subs": "From my subscriptions",
    "channels.empty": "No channels yet",
    "channels.private": "private channel",
    "channels.delete_confirm": "Remove the channel from sources?",
    "channels.added": "Channel “{title}” added",

    "dialogs.title": "My subscriptions",
    "dialogs.channel": "channel",
    "dialogs.group": "group",
    "dialogs.added": "added",
    "dialogs.not_found": "Nothing found",

    "prefs.title": "My rules",
    "prefs.hint": "Describe in your own words what you <b>don't want</b> to see. The AI will turn it into a filter rule. You can add exceptions, e.g.: <i>“don't show water outages unless it's my district or my street”</i>.",
    "prefs.placeholder": "E.g.: I don't want ads, giveaways and horoscopes",
    "profile.title": "About me",
    "profile.hint": "Address, district, city, work. News that concerns you personally is never hidden by rules.",
    "profile.placeholder": "E.g.: I live in Kyiv, Obolon district, Heroiv Dnipra St.; I work at an IT company in Podil",
    "profile.saved": "Saved",

    "filters.empty": "No filters — all news will get into the feed",
    "merge.button": "Merge similar rules",
    "merge.button_title": "The AI finds overlapping rules and merges them: fewer rules — faster and more accurate filtering",
    "merge.title": "Merge similar rules",
    "merge.thinking": "The AI is looking for overlapping rules… it may take a minute",
    "merge.none": "No overlapping rules found",
    "merge.summary": "Active rules: {before} → {after}. Check the merged rules: you can edit them or leave a group out.",
    "merge.group": "Merge {n} rules into one",
    "merge.apply": "Merge",
    "merge.done": "Rules merged: {n} new",
    "filters.hits_title": "How many news items the rule has hidden",
    "filters.hits": "hidden {n}",
    "filters.false_title": "How many times you pressed “Wrongly hidden”",
    "filters.false": "wrongly hidden {n}",
    "filters.off": "disabled",
    "filters.review": "The rule has hidden needed news several times — refine its text or disable it.",
    "filters.delete_confirm": "Delete the rule?",
    "filters.saved": "Rule saved",
    "filters.thinking": "The AI is thinking…",
    "filters.added": "Rule added: {rule}",

    "llm.checking": "Checking LM Studio…",
    "llm.loaded": " — loaded",
    "llm.online": "LM Studio is available",
    "llm.offline": "LM Studio is unavailable",
    "llm.model_used": "Model in use: <b>{model}</b> · parallel requests: {n}",
    "llm.start_hint": "Start the server in LM Studio (Developer → Start Server) and load a model. On Linux enable “Serve on Local Network”.",
    "llm.model": "Model",
    "llm.auto": "Auto",
    "llm.auto_env": " (from .env: {model})",
    "llm.auto_first": " (first loaded)",
    "llm.check_again": "Check again",
    "llm.saved": "Model saved",
    "llm.fast": "Fast filtering",
    "llm.fast_hint": "Short instruction for the AI, answer without an explanation, only the first {n} characters of a post are checked. Filtering is noticeably faster; long posts may be judged a bit less accurately.",
    "llm.fast_on": "Fast filtering is on",
    "llm.fast_off": "Fast filtering is off",

    "iface.title": "Interface",
    "iface.language": "Language",
    "iface.language_hint": "New AI rules are written in this language too. Existing rules stay as they are.",
  },

  ru: {
    "nav.feed": "Лента",
    "nav.settings": "Настройки",

    "hero.title": "Утренняя сводка",
    "hero.reset": "Сбросить новости",
    "hero.reset_title": "Удалить собранные новости и собрать их заново",
    "hero.build": "Получить новости",
    "hero.refilter": "Перефильтровать",
    "hero.refilter_title": "Заново проверить показанные в ленте новости по текущим правилам",

    "progress.collecting_init": "Сбор новостей…",
    "progress.stop": "Остановить",
    "progress.channel": "Сбор новостей: канал {n} из {total}",
    "progress.reading": "Читаю «{channel}»…",
    "progress.filtering": "Нейросеть фильтрует новости…",
    "progress.loading": "Загрузка новостей…",
    "progress.dedup": "Убираю дубли…",
    "progress.of": "{n} из {total}",

    "stat.collected": "собрано",
    "stat.processed": "обработано",
    "stat.shown": "показано",
    "stat.hidden": "скрыто",
    "stat.duplicates": "дублей",
    "stat.elapsed": "прошло",
    "stat.eta": "осталось",
    "stat.estimate": "всего займёт",

    "status.done": "Готово",
    "status.failed": "Ошибка",
    "status.cancelled": "Остановлено",
    "status.running": "Формируется",

    "kind.video": "Видео",
    "kind.document": "Файл",
    "kind.preview": "Превью ссылки",

    "rulekind.manual": "Вручную",
    "rulekind.topic": "Тема",
    "rulekind.source": "Источник",
    "rulekind.type": "Тип новостей",

    "common.add": "Добавить",
    "common.save": "Сохранить",
    "common.cancel": "Отмена",
    "common.search": "Поиск…",
    "common.edit": "Изменить",
    "common.edit_title": "Редактировать",
    "common.delete": "Удалить",
    "common.enable": "Включить",
    "common.disable": "Выключить",
    "common.retry": "Повторить",
    "common.undo": "Отменить",
    "common.to_top": "Наверх",
    "common.refresh": "Обновить",
    "error.http": "Ошибка {status}",

    "day.today": "Сегодня, {date}",
    "day.yesterday": "Вчера, {date}",
    "plural.times": { one: "{n} раз", few: "{n} раза", many: "{n} раз", other: "{n} раза" },
    "plural.news": { one: "{n} новость", few: "{n} новости", many: "{n} новостей", other: "{n} новости" },
    "plural.errors": { one: "{n} ошибка", few: "{n} ошибки", many: "{n} ошибок", other: "{n} ошибки" },

    "pill.tg_ok": "Telegram: {name}",
    "pill.tg_connected": "подключён",
    "pill.tg_off": "Telegram не подключён",
    "pill.llm_ok": "LM Studio: {model}",
    "pill.llm_off": "LM Studio недоступна",

    "theme.system": "Тема: как в системе",
    "theme.light": "Тема: светлая",
    "theme.dark": "Тема: тёмная",

    "period.first": "Первая сводка: новости с {date} по текущий момент",
    "period.since": "Новости с прошлого получения ({date}) по текущий момент",
    "period.new_channels": " · новые каналы — со вчерашнего дня",

    "meta.collected": "{n} собрано",
    "meta.shown": "{n} показано",
    "meta.hidden": "{n} скрыто",
    "meta.duplicates": { one: "{n} дубль убран", few: "{n} дубля убрано", many: "{n} дублей убрано", other: "{n} дубля убрано" },
    "meta.duplicates_title": "Та же новость из других каналов — они перечислены в «Также в» на карточке",

    "feed.empty_title": "Новостей нет",
    "feed.empty_filtered": "Все новости за период отфильтрованы вашими правилами.",
    "feed.empty_none": "За выбранный период в каналах ничего не публиковалось.",
    "feed.hidden_count": "Скрыто: {n}",
    "feed.seen_count": "Просмотрено ранее: {n}",
    "feed.all_seen_title": "Всё прочитано",
    "feed.all_seen": "Все новости этого дайджеста вы уже видели.",

    "hide.default_reason": "Скрыто фильтром",
    "hide.review": "Это правило уже {times} скрыло лишнее — измените или выключите его.",
    "hide.rule_off": "(правило выключено)",
    "hide.restore": "Зря скрыто",

    "post.summary": "Кратко",
    "post.full": "Полностью",
    "post.dislike": "Не показывать похожее",
    "post.open_tg": "Открыть в Telegram",
    "post.also_in": "Также в:",
    "post.sources": "Источники ({n}):",
    "sources.title": "Оригинальные новости",

    "empty.tg_title": "Подключите Telegram",
    "empty.tg_text": "Чтобы собирать новости, авторизуйтесь в Telegram.",
    "empty.open_settings": "Открыть настройки",
    "empty.ch_title": "Добавьте каналы",
    "empty.ch_text": "Укажите Telegram-каналы, из которых собирать новости.",
    "empty.add_channels": "Добавить каналы",
    "empty.welcome_title": "Доброе утро!",
    "empty.welcome_text": "Нажмите «Получить новости» — соберу всё, что вышло с прошлого раза.",

    "dislike.title": "Не показывать похожее",
    "dislike.topic": "Эту тему",
    "dislike.type": "Такой тип новостей",

    "rule.thinking": "Нейросеть формулирует правило…",
    "rule.editable": "Правило можно отредактировать. Новости, которые касаются вас лично, оно не скроет.",
    "rule.empty": "Правило не может быть пустым",
    "rule.hidden_toast": "Скрыто по правилу",
    "rule.undone": "Правило удалено, новость возвращена",
    "rule.disabled": "Правило выключено",
    "review.title": "Правило скрывает лишнее",
    "review.text": "Это правило уже {times} скрыло лишнее. Измените, оставьте или удалите его.",
    "review.keep": "Оставить",
    "review.deleted": "Правило удалено, скрытые им новости возвращены",
    "restore.done": "Новость возвращена в ленту",

    "reset.confirm": "Удалить все собранные сводки и новости?\n\nСледующее «Получить новости» соберёт всё заново со вчерашнего дня. Каналы и правила останутся.",
    "reset.done": "Новости удалены — можно собрать сводку заново",

    "done.toast": "Сводка готова: {shown}, скрыто {hidden}",
    "refilter.toast": "Перефильтровано: скрыто ещё {hidden}",
    "refilter.cancelled": "Перефильтрация остановлена",
    "failed.toast": "Ошибка: {error}",
    "cancelled.toast": "Остановлено — при следующем запуске эти новости соберутся снова",

    "side.channels": "Каналы",
    "side.prefs": "Мои правила",
    "side.llm": "Нейросеть",
    "side.interface": "Интерфейс",

    "tg.title": "Подключение Telegram",
    "tg.need_keys": "<b>Нужны ключи Telegram API.</b> Получите <code>api_id</code> и <code>api_hash</code> на {link}, впишите их в файл <code>.env</code> (<code>TG_API_ID</code>, <code>TG_API_HASH</code>, <code>TG_PHONE</code>) и перезапустите контейнер: <code>docker compose up -d</code>.",
    "tg.connected": "подключено",
    "tg.logout": "Отключить Telegram",
    "tg.logout_confirm": "Выйти из Telegram? Сессия будет удалена.",
    "tg.logged_out": "Telegram отключён",
    "tg.login_hint": "Вход выполняется под вашим аккаунтом — так можно читать любые каналы, на которые вы подписаны. Сессия хранится локально в <code>data/</code>.",
    "tg.phone": "Телефон",
    "tg.from_env": "(из .env)",
    "tg.get_code": "Получить код",
    "tg.resend": "Отправить снова",
    "tg.code_label": "Код из Telegram",
    "tg.sign_in": "Войти",
    "tg.password_label": "Пароль двухфакторной аутентификации",
    "tg.confirm": "Подтвердить",
    "tg.password_hint": "Можно задать <code>TG_PASSWORD</code> в <code>.env</code>, чтобы не вводить вручную.",
    "tg.code_sent": "Код отправлен в Telegram",
    "tg.connected_toast": "Telegram подключён",

    "channels.title": "Каналы-источники",
    "channels.hint": "Укажите @username, ссылку t.me или выберите из своих подписок.",
    "channels.placeholder": "@channel или https://t.me/channel",
    "channels.from_subs": "Из моих подписок",
    "channels.empty": "Каналов пока нет",
    "channels.private": "приватный канал",
    "channels.delete_confirm": "Удалить канал из источников?",
    "channels.added": "Канал «{title}» добавлен",

    "dialogs.title": "Мои подписки",
    "dialogs.channel": "канал",
    "dialogs.group": "группа",
    "dialogs.added": "добавлен",
    "dialogs.not_found": "Ничего не найдено",

    "prefs.title": "Мои правила",
    "prefs.hint": "Опишите своими словами, что вы <b>не хотите</b> видеть. Нейросеть превратит это в правило фильтра. Можно указывать исключения — например: <i>«не показывай отключения воды, если это не мой район Оболонь или улица Героев Днепра»</i>.",
    "prefs.placeholder": "Например: не хочу видеть рекламу, розыгрыши и гороскопы",
    "profile.title": "Обо мне",
    "profile.hint": "Адрес, район, город, работа. Новости, которые касаются вас лично, правила не скрывают никогда.",
    "profile.placeholder": "Например: живу в Киеве на Оболони, ул. Героев Днепра; работаю в IT-компании на Подоле",
    "profile.saved": "Сохранено",

    "filters.empty": "Фильтров нет — в ленту попадут все новости",
    "merge.button": "Объединить похожие правила",
    "merge.button_title": "Нейросеть найдёт пересекающиеся правила и объединит их: меньше правил — быстрее и точнее фильтрация",
    "merge.title": "Объединение похожих правил",
    "merge.thinking": "Нейросеть ищет пересекающиеся правила… это может занять минуту",
    "merge.none": "Пересекающихся правил не нашлось",
    "merge.summary": "Активных правил: {before} → {after}. Проверьте объединённые правила: их можно отредактировать или исключить группу.",
    "merge.group": "Объединить {n} правил в одно",
    "merge.apply": "Объединить",
    "merge.done": "Правила объединены: новых — {n}",
    "filters.hits_title": "Сколько новостей скрыло правило",
    "filters.hits": "скрыто {n}",
    "filters.false_title": "Сколько раз вы нажали «Зря скрыто»",
    "filters.false": "зря скрыто {n}",
    "filters.off": "выключено",
    "filters.review": "Правило несколько раз скрыло нужное — уточните его текст или выключите.",
    "filters.delete_confirm": "Удалить правило?",
    "filters.saved": "Правило сохранено",
    "filters.thinking": "Нейросеть думает…",
    "filters.added": "Правило добавлено: {rule}",

    "llm.checking": "Проверяю LM Studio…",
    "llm.loaded": " — загружена",
    "llm.online": "LM Studio доступна",
    "llm.offline": "LM Studio недоступна",
    "llm.model_used": "Используется модель: <b>{model}</b> · параллельных запросов: {n}",
    "llm.start_hint": "Запустите сервер в LM Studio (Developer → Start Server) и загрузите модель. На Linux включите «Serve on Local Network».",
    "llm.model": "Модель",
    "llm.auto": "Авто",
    "llm.auto_env": " (из .env: {model})",
    "llm.auto_first": " (первая загруженная)",
    "llm.check_again": "Проверить снова",
    "llm.saved": "Модель сохранена",
    "llm.fast": "Быстрая фильтрация",
    "llm.fast_hint": "Короткая инструкция для нейросети, ответ без пояснения, проверяются только первые {n} символов новости. Фильтрация заметно быстрее; длинные новости могут оцениваться чуть менее точно.",
    "llm.fast_on": "Быстрая фильтрация включена",
    "llm.fast_off": "Быстрая фильтрация выключена",

    "iface.title": "Интерфейс",
    "iface.language": "Язык",
    "iface.language_hint": "На этом языке нейросеть будет писать и новые правила. Уже созданные правила не меняются.",
  },
};

function readLang() {
  let lang = null;
  try { lang = localStorage.getItem("lang"); } catch { /* storage unavailable */ }
  return LANGS[lang] ? lang : DEFAULT_LANG;
}

const LANG = readLang();
const LOCALE = LANGS[LANG].locale;
const PLURALS = new Intl.PluralRules(LOCALE);
document.documentElement.lang = LANG;

/* t("key", {param: value}) — params are inserted as is: escape them for HTML yourself. */
function t(key, params = {}) {
  let text = I18N[LANG][key] ?? I18N[DEFAULT_LANG][key] ?? key;
  if (typeof text === "object") text = text[PLURALS.select(params.n)] ?? text.other;
  return text.replace(/\{(\w+)\}/g, (m, name) => (name in params ? String(params[name]) : m));
}

/* Static markup: data-i18n (text), data-i18n-html, data-i18n-title, data-i18n-placeholder. */
function applyStaticI18n(root = document) {
  root.querySelectorAll("[data-i18n]").forEach(el => { el.textContent = t(el.dataset.i18n); });
  root.querySelectorAll("[data-i18n-html]").forEach(el => { el.innerHTML = t(el.dataset.i18nHtml); });
  root.querySelectorAll("[data-i18n-title]").forEach(el => { el.title = t(el.dataset.i18nTitle); });
  root.querySelectorAll("[data-i18n-placeholder]").forEach(el => { el.placeholder = t(el.dataset.i18nPlaceholder); });
}

function setLang(lang) {
  if (!LANGS[lang] || lang === LANG) return;
  try { localStorage.setItem("lang", lang); } catch { /* storage unavailable */ }
  location.reload();
}
