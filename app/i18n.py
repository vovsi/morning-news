"""Server-side translations. The UI language comes with every API request in the X-Lang header.

The language is kept in a context variable, so background tasks started from a request
(the digest job) inherit the language of that request.
"""
from contextvars import ContextVar


class Lang:
    EN = "en"
    RU = "ru"
    ALL = (EN, RU)
    DEFAULT = EN


HEADER = "X-Lang"

_current: ContextVar[str] = ContextVar("lang", default=Lang.DEFAULT)


def set_lang(value: str | None) -> str:
    lang = value if value in Lang.ALL else Lang.DEFAULT
    _current.set(lang)
    return lang


def get_lang() -> str:
    return _current.get()


def t(key: str, **params) -> str:
    texts = MESSAGES[key]
    text = texts.get(get_lang()) or texts[Lang.DEFAULT]
    return text.format(**params) if params else text


MESSAGES: dict[str, dict[str, str]] = {
    # digest
    "digest.running": {
        Lang.EN: "A digest is already being built",
        Lang.RU: "Сводка уже формируется",
    },
    "digest.no_channels": {
        Lang.EN: "No active channels — add them in settings",
        Lang.RU: "Нет активных каналов — добавьте их в настройках",
    },
    "digest.no_rules": {
        Lang.EN: "No active rules — add them in settings",
        Lang.RU: "Нет активных правил — добавьте их в настройках",
    },
    "digest.bad_period": {
        Lang.EN: "The start of the period is after its end",
        Lang.RU: "Начало периода позже его конца",
    },
    "digest.future_period": {
        Lang.EN: "The period hasn't started yet",
        Lang.RU: "Период ещё не наступил",
    },
    "digest.nothing_to_refilter": {
        Lang.EN: "No news in the feed to filter again",
        Lang.RU: "В ленте нет новостей для перефильтрации",
    },
    "digest.cancelled": {
        Lang.EN: "Cancelled by user",
        Lang.RU: "Отменено пользователем",
    },
    "digest.llm_error": {
        Lang.EN: "AI error, shown by default: {error}",
        Lang.RU: "Ошибка нейросети, показано по умолчанию: {error}",
    },
    "digest.empty_post": {
        Lang.EN: "A post with no text",
        Lang.RU: "Пост без текста",
    },
    "digest.interrupted": {
        Lang.EN: "Interrupted by an app restart",
        Lang.RU: "Прервано перезапуском приложения",
    },
    # outages
    "outage.no_address": {
        Lang.EN: "Add your city and address in Settings → About me",
        Lang.RU: "Укажите город и адрес в Настройки → Обо мне",
    },
    "outage.no_channels": {
        Lang.EN: "Add power or water channels in the Outages settings",
        Lang.RU: "Добавьте каналы света или воды в настройках отключений",
    },
    "outage.running": {
        Lang.EN: "The analysis is already running",
        Lang.RU: "Анализ уже идёт",
    },
    "outage.notice_note": {
        Lang.EN: "Group {group}: power back by {time}",
        Lang.RU: "Группа {group}: свет вернут к {time}",
    },
    "outage.schedule_note": {
        Lang.EN: "{company} schedule, group {group}",
        Lang.RU: "График {company}, группа {group}",
    },
    "outage.utility_unknown": {
        Lang.EN: "Unknown outage type",
        Lang.RU: "Неизвестный тип отключений",
    },
    # watch
    "watch.running": {
        Lang.EN: "The check is already running",
        Lang.RU: "Проверка уже идёт",
    },
    "watch.empty": {
        Lang.EN: "Nothing to check: add something to watch",
        Lang.RU: "Проверять нечего: добавьте, за чем следить",
    },
    "watch.all_finished": {
        Lang.EN: "Everything has already happened, there is nothing to check",
        Lang.RU: "Всё уже случилось, проверять нечего",
    },
    "watch.checked_today": {
        Lang.EN: "Everything has already been checked today",
        Lang.RU: "Сегодня всё уже проверено",
    },
    "watch.text_required": {
        Lang.EN: "Describe what to watch",
        Lang.RU: "Опишите, за чем следить",
    },
    "watch.text_too_long": {
        Lang.EN: "Too long: at most {n} characters",
        Lang.RU: "Слишком длинно: не больше {n} символов",
    },
    "watch.exists": {
        Lang.EN: "This is already being watched",
        Lang.RU: "За этим вы уже следите",
    },
    "watch.web_bad_key": {
        Lang.EN: "Tavily rejected the key: check TAVILY_API_KEY in .env",
        Lang.RU: "Tavily не принял ключ: проверьте TAVILY_API_KEY в .env",
    },
    "watch.web_limit": {
        Lang.EN: "The Tavily limit is used up",
        Lang.RU: "Лимит запросов Tavily исчерпан",
    },
    "watch.web_failed": {
        Lang.EN: "Tavily didn't answer: {error}",
        Lang.RU: "Tavily не ответил: {error}",
    },
    "watch.search_failed": {
        Lang.EN: "Google search failed: {error}",
        Lang.RU: "Поиск Google не сработал: {error}",
    },
    # API
    "api.channel_required": {
        Lang.EN: "Specify a channel",
        Lang.RU: "Укажите канал",
    },
    "api.channel_exists": {
        Lang.EN: "Channel “{title}” is already added",
        Lang.RU: "Канал «{title}» уже добавлен",
    },
    "api.merge_too_few": {
        Lang.EN: "At least two active rules are needed to merge",
        Lang.RU: "Для объединения нужно хотя бы два активных правила",
    },
    "api.merge_nothing": {
        Lang.EN: "Nothing to merge",
        Lang.RU: "Нечего объединять",
    },
    "api.rule_not_found": {
        Lang.EN: "Rule not found",
        Lang.RU: "Правило не найдено",
    },
    "api.preference_required": {
        Lang.EN: "Describe what you don't want to see",
        Lang.RU: "Опишите, что вы не хотите видеть",
    },
    "api.rule_empty": {
        Lang.EN: "The rule can't be empty",
        Lang.RU: "Правило не может быть пустым",
    },
    "api.item_not_found": {
        Lang.EN: "News item not found",
        Lang.RU: "Новость не найдена",
    },
    "api.item_no_text": {
        Lang.EN: "This news item has no text",
        Lang.RU: "В новости нет текста",
    },
    "api.rule_kind_unknown": {
        Lang.EN: "Unknown rule option",
        Lang.RU: "Неизвестный вариант правила",
    },
    "api.rule_source": {
        Lang.EN: "“Don't show similar” on a post from “{channel}”: {snippet}",
        Lang.RU: "«Не показывать похожее» на новость «{channel}»: {snippet}",
    },
    "api.item_not_hidden": {
        Lang.EN: "The news item isn't hidden",
        Lang.RU: "Новость не скрыта",
    },
    "api.digest_busy": {
        Lang.EN: "A digest is being built — wait until it finishes or stop it",
        Lang.RU: "Сводка формируется — дождитесь окончания или остановите её",
    },
    "api.digest_not_found": {
        Lang.EN: "Digest not found",
        Lang.RU: "Сводка не найдена",
    },
    # digest of a period
    "weekly.running": {
        Lang.EN: "A digest is already being built",
        Lang.RU: "Дайджест уже собирается",
    },
    "weekly.no_news": {
        Lang.EN: "The channels have no news for these days",
        Lang.RU: "В каналах нет новостей за эти дни",
    },
    "weekly.no_events": {
        Lang.EN: "The AI found nothing significant in the news of these days",
        Lang.RU: "Нейросеть не нашла в новостях за эти дни ничего значимого",
    },
    "weekly.future": {
        Lang.EN: "The period starts in the future",
        Lang.RU: "Период начинается в будущем",
    },
    # talks (group chats)
    "chats.running": {
        Lang.EN: "The talks are already being collected",
        Lang.RU: "Разговоры уже собираются",
    },
    "chats.no_sources": {
        Lang.EN: "Add group chats first",
        Lang.RU: "Сначала добавьте чаты",
    },
    "chats.no_messages": {
        Lang.EN: "The chats have no messages worth reading for this period",
        Lang.RU: "В чатах за этот период нет сообщений, которые стоит читать",
    },
    "chats.no_topics": {
        Lang.EN: "The AI found nothing worth telling in the chats",
        Lang.RU: "ИИ не нашёл в чатах ничего стоящего",
    },
    "chats.all_failed": {
        Lang.EN: "No chat could be read: {errors}",
        Lang.RU: "Не удалось прочитать ни один чат: {errors}",
    },
    "chats.exists": {
        Lang.EN: "“{title}” is already added",
        Lang.RU: "«{title}» уже добавлен",
    },
    "chats.not_found": {
        Lang.EN: "Report not found",
        Lang.RU: "Отчёт не найден",
    },
    # Learning filter systems
    "taste.unknown_system": {
        Lang.EN: "Unknown filter system",
        Lang.RU: "Неизвестная система фильтра",
    },
    "taste.bad_per_day": {
        Lang.EN: "News a day: from {low} to {high}",
        Lang.RU: "Новостей в сутки: от {low} до {high}",
    },
    "taste.no_marks_in_rules": {
        Lang.EN: "This feed was built by system 1.0, which doesn't learn from marks",
        Lang.RU: "Эту ленту собрала система 1.0, она не учится на отметках",
    },
    "taste.unknown_mark": {
        Lang.EN: "Unknown mark",
        Lang.RU: "Неизвестная отметка",
    },
    "taste.disliked": {
        Lang.EN: "You marked it as not interesting",
        Lang.RU: "Вы отметили: не интересно",
    },
    "taste.score": {
        Lang.EN: "Interest {percent}%",
        Lang.RU: "Интерес {percent} %",
    },
    "taste.like_disliked": {
        Lang.EN: "like the uninteresting “{text}”",
        Lang.RU: "похоже на неинтересное: «{text}»",
    },
    "taste.like_liked": {
        Lang.EN: "like the interesting “{text}”",
        Lang.RU: "похоже на интересное: «{text}»",
    },
    "taste.not_rated": {
        Lang.EN: "the AI didn't rate it",
        Lang.RU: "нейросеть не дала оценку",
    },
    # LM Studio
    "llm.no_embedding": {
        Lang.EN: "LM Studio has no embedding model {model}: download it or set EMBEDDING_MODEL in .env ({body})",
        Lang.RU: "В LM Studio нет embedding-модели {model}: скачайте её или укажите EMBEDDING_MODEL в .env ({body})",
    },
    "llm.unavailable_url": {
        Lang.EN: "LM Studio is unavailable ({url}): {error}",
        Lang.RU: "LM Studio недоступна ({url}): {error}",
    },
    "llm.unavailable": {
        Lang.EN: "LM Studio is unavailable: {error}",
        Lang.RU: "LM Studio недоступна: {error}",
    },
    "llm.no_models": {
        Lang.EN: "LM Studio has no models — load a model",
        Lang.RU: "В LM Studio нет ни одной модели — загрузите модель",
    },
    "llm.http_error": {
        Lang.EN: "LM Studio returned {status}: {body}",
        Lang.RU: "LM Studio вернула {status}: {body}",
    },
    "llm.bad_response": {
        Lang.EN: "Unexpected LM Studio response: {body}",
        Lang.RU: "Неожиданный ответ LM Studio: {body}",
    },
    "llm.empty": {
        Lang.EN: "The AI returned an empty response",
        Lang.RU: "Нейросеть вернула пустой ответ",
    },
    "llm.parse_failed": {
        Lang.EN: "Couldn't parse the AI response: {error}",
        Lang.RU: "Не удалось разобрать ответ нейросети: {error}",
    },
    # Telegram
    "tg.no_keys": {
        Lang.EN: "TG_API_ID and TG_API_HASH are not set in .env",
        Lang.RU: "TG_API_ID и TG_API_HASH не заданы в .env",
    },
    "tg.not_connected": {
        Lang.EN: "Telegram is not connected — sign in in settings",
        Lang.RU: "Telegram не подключён — авторизуйтесь в настройках",
    },
    "tg.no_video": {
        Lang.EN: "The video is not found in Telegram",
        Lang.RU: "Видео не найдено в Telegram",
    },
    "tg.phone_required": {
        Lang.EN: "Enter a phone number (or TG_PHONE in .env)",
        Lang.RU: "Укажите номер телефона (или TG_PHONE в .env)",
    },
    "tg.bad_phone": {
        Lang.EN: "Invalid phone number",
        Lang.RU: "Неверный номер телефона",
    },
    "tg.flood": {
        Lang.EN: "Too many attempts, wait {seconds} s",
        Lang.RU: "Слишком много попыток, подождите {seconds} сек.",
    },
    "tg.code_first": {
        Lang.EN: "Request a code first",
        Lang.RU: "Сначала запросите код",
    },
    "tg.bad_code": {
        Lang.EN: "Invalid code",
        Lang.RU: "Неверный код",
    },
    "tg.code_expired": {
        Lang.EN: "The code has expired, request a new one",
        Lang.RU: "Код устарел, запросите новый",
    },
    "tg.bad_password": {
        Lang.EN: "Invalid two-factor authentication password",
        Lang.RU: "Неверный пароль двухфакторной аутентификации",
    },
    "tg.channel_not_found": {
        Lang.EN: "Channel not found: {error}",
        Lang.RU: "Канал не найден: {error}",
    },
    "tg.not_channel": {
        Lang.EN: "This is not a channel or a group",
        Lang.RU: "Это не канал и не группа",
    },
    "tg.not_group": {
        Lang.EN: "This is not a group chat (a channel goes to the news sources)",
        Lang.RU: "Это не групповой чат (каналы добавляются в источники новостей)",
    },
    "tg.timeout": {
        Lang.EN: "Telegram didn't answer in time (channel “{title}”), try again",
        Lang.RU: "Telegram не ответил вовремя (канал «{title}»), попробуйте ещё раз",
    },
    "tg.ref_required": {
        Lang.EN: "Enter a @username or a channel link",
        Lang.RU: "Укажите @username или ссылку на канал",
    },
    "morning.bad_time": {
        Lang.EN: "Enter the time as HH:MM",
        Lang.RU: "Укажите время в формате ЧЧ:ММ",
    },
    "morning.no_steps": {
        Lang.EN: "Choose at least one step",
        Lang.RU: "Выберите хотя бы один шаг",
    },
    "morning.bad_step": {
        Lang.EN: "Unknown step: {name}",
        Lang.RU: "Неизвестный шаг: {name}",
    },
    "morning.bad_period": {
        Lang.EN: "Unknown digest period: {name}",
        Lang.RU: "Неизвестный период дайджеста: {name}",
    },
}
