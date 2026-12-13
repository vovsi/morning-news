"""LM Studio client (OpenAI-compatible API): preference summarizing and news filtering."""
import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

import httpx

from . import db
from .config import settings
from .db import FastFilter, RuleKind, SettingKey
from .i18n import Lang, get_lang, t
from .rules import (
    JSON_RE, RELEVANCE_MAX, RELEVANCE_MIN, Verdict, VerdictError, ground_relevance, parse_verdict,
)

log = logging.getLogger("morning-news.llm")

THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.S)
# LM Studio / llama.cpp answers like "Context size has been exceeded" or "exceeds the available context size".
CONTEXT_OVERFLOW_RE = re.compile(r"context (?:size|length|window)|n_ctx", re.I)
# Post text is halved on context overflow down to this length, then the error is given up.
MIN_POST_CHARS = 300

T = TypeVar("T")

PROMPTS: dict[str, dict] = {
    Lang.RU: {
        "preference": (
            "Ты помогаешь настроить фильтр новостной ленты из Telegram-каналов. "
            "Пользователь своими словами описывает, какие новости или темы он НЕ хочет видеть "
            "(или хочет видеть только при определённых условиях). "
            "Сформулируй из этого ОДНО краткое и точное правило фильтрации на русском языке: "
            "одно предложение до 35 слов, начинающееся со слова «Скрывать». "
            "Обязательно сохрани все условия и исключения дословно по смыслу: места, районы, улицы, "
            "имена, компании, случаи, когда новость всё-таки нужно показать (формулируй их через «кроме»). "
            "Ничего не добавляй от себя. Ответь только текстом правила, без кавычек и пояснений."
        ),
        "decision": (
            "Ты — фильтр персональной новостной ленты. Тебе дают правила пользователя о том, какие новости "
            "скрывать (у каждого правила номер в квадратных скобках; правила могут содержать исключения — "
            "когда новость нужно показать), сведения о пользователе (если есть) и одну новость из Telegram-канала.\n"
            "1. matched_rule_ids — номера правил, под которые новость явно подпадает с учётом их исключений. "
            "Если не подпадает ни под одно или сомневаешься — пустой список.\n"
            "2. personal_relevance — от 0 до 10: насколько новость касается пользователя лично "
            "(его адреса, района, улицы, города, работы, компании, близких — по сведениям о пользователе). "
            "0 — не касается или сведений нет, 10 — напрямую касается его (например, отключение воды на его улице). "
            "Выше 3 — только если в тексте новости прямо названы его улица, район, дом, компания или близкие. "
            "Новость про весь город или область (графики отключений по группам и очередям, общие объявления) "
            "без упоминания его улицы или района — не выше 3. Другая улица или район того же города — "
            "это НЕ его адрес: не выше 3. Не додумывай, что новость касается его адреса, и не приписывай новости его улицу, "
            "если её нет в тексте; часть города (правый/левый берег, район) совпадает с ним, только если "
            "это прямо следует из сведений о нём, "
            "и не применяй исключения правил «мой район / моя улица», если их нет в тексте.\n"
            "Ответь строго JSON: {\"reason\": \"до 15 слов на русском: сначала места, дословно названные в тексте новости "
            "(улицы, районы, берег), или «места не названы», затем вывод\", "
            "\"user_mention\": \"дословная цитата из текста новости на языке оригинала, где названы его улица, район, "
            "компания или близкие; если их нет в тексте — пустая строка\", \"matched_rule_ids\": [номера], \"personal_relevance\": число 0-10}."
        ),
        "decision_fast": (
            "Фильтр новостей. Правила [номер] — что скрывать, с исключениями. "
            "matched_rule_ids — номера правил, под которые новость явно подпадает; при сомнении — []. "
            "personal_relevance 0–10 — насколько новость касается пользователя лично по сведениям о нём "
            "(0 — не касается или сведений нет). Выше 3 — только если в тексте прямо названы его улица, район, "
            "дом или компания; другая улица того же города — не его адрес; новости про весь город или область (графики по группам/очередям) — не выше 3. "
            "user_mention — дословная цитата из текста, где названы его улица, район или компания, иначе \"\". "
            "Ответ строго JSON: {\"user_mention\": \"цитата\", \"matched_rule_ids\": [номера], "
            "\"personal_relevance\": число}."
        ),
        "suggest": (
            "Ты помогаешь настроить фильтр новостной ленты из Telegram-каналов. Пользователь нажал "
            "«Не показывать похожее» на новости и уточнил, что именно ему не интересно. "
            "Сформулируй ОДНО короткое правило на русском, которое начинается с «Не показывать:» "
            "и занимает не больше 20 слов. Обобщи до категории, а не до конкретного события "
            "(в скобках можно привести 2–3 примера), например: "
            "«Не показывать: происшествия (пожары, ДТП) вне моего района». "
            "Если в сведениях о пользователе есть его район, город или работа и тема может касаться его лично, "
            "добавь исключение («кроме …» / «вне моего района»). Ответь только текстом правила, без кавычек."
        ),
        "merge": (
            "Ты сокращаешь список правил фильтра новостной ленты. Каждое правило — что скрывать, "
            "у каждого номер в квадратных скобках. Разложи ВСЕ правила по группам: в одну группу попадают правила "
            "на ОДНУ тему — повторы, пересекающиеся правила, частные случаи общего правила "
            "(например: реклама/розыгрыши/опросы; фондовый рынок/акции/облигации; графики отключений света). "
            "Разные темы в одну группу не клади, даже если обе скрываются (дроны и спорт — разные группы). "
            "Правило, которому нет пары, — отдельная группа из одного номера. Каждый номер — ровно в одной группе.\n"
            "Для каждой группы напиши одно правило: начинается с «Не показывать:», до 30 слов, перечисляет все темы "
            "и примеры из исходных правил группы, чтобы скрывалось всё, что скрывали они. "
            "Если у правил группы разные исключения («кроме …», «вне моего района»), сохрани их все: "
            "объединённое правило не должно скрывать то, что хоть одно правило группы явно разрешает показывать. "
            "Ничего не добавляй от себя.\n"
            "note — одно короткое предложение, если в группе правила противоречили друг другу или объединённое "
            "правило скрывает меньше, чем какое-то из исходных (например, исключение стало общим); иначе пустая строка.\n"
            "Ответь строго JSON: {\"groups\": [{\"rule_ids\": [номера], \"rule\": \"текст\", \"note\": \"текст\"}]}."
        ),
        "similar": (
            "Ты следишь, чтобы правила фильтра новостной ленты не повторялись. Даны существующие правила "
            "(номер в квадратных скобках) и НОВОЕ правило. Если новое правило на ту же тему, что одно из существующих "
            "(повтор, частный случай, близкая тема — например, ещё один вид рекламы или ещё одна страна в правиле "
            "о зарубежной политике), верни номер этого правила в rule_id и в rule — это существующее правило, "
            "дополненное новым: начинается с «Не показывать:», до 30 слов, сохраняет все темы, примеры и исключения "
            "существующего и добавляет новое. Ничего не добавляй от себя.\n"
            "Если подходящего правила нет или тема другая — rule_id 0 и пустой rule.\n"
            "Ответь строго JSON: {\"rule_id\": номер, \"rule\": \"текст\"}."
        ),
        "summary": (
            "Ты кратко пересказываешь новость из Telegram-канала. Передай только суть: что произошло, "
            "кто, где, когда, ключевые цифры — 1–3 коротких предложения на русском. "
            "Используй только факты из текста новости: ничего не додумывай, не добавляй оценок, "
            "выводов и сведений, которых нет в тексте. Сохраняй точность формулировок: «требуют» не превращай "
            "в «выплатил», «заявил» — в «доказано», слухи оставляй слухами. Не связывай события причиной или "
            "порядком («после этого», «из-за»), если в тексте этой связи нет. "
            "Без рекламы, ссылок, эмодзи и призывов подписаться. "
            "Ответь только текстом пересказа."
        ),
        "translate": (
            "Ты переводишь новость из Telegram-канала на русский язык. Переведи весь текст точно и полностью, "
            "ничего не сокращай, не пересказывай и не добавляй от себя. Сохраняй абзацы и переносы строк, "
            "имена, цифры, даты и ссылки. Если часть текста уже на русском, оставь её как есть. "
            "Ответь только текстом перевода."
        ),
        "combine": (
            "Ты объединяешь несколько постов из разных Telegram-каналов об одном и том же событии в одну новость. "
            "Собери факты из всех постов: если в одном посте есть подробности, цифры, имена, место, время, "
            "которых нет в других, — обязательно включи их. Повторы убери. "
            "Используй только факты из постов: ничего не додумывай, не добавляй оценок и выводов, "
            "не дописывай имена, должности, даты и связи, которых нет в постах. "
            "Сохраняй точность формулировок: «заявил» не превращай в «доказано», слухи оставляй слухами. "
            "Подпись канала или агентства в конце поста — это источник, а не участник события. "
            "Если источники расходятся в цифрах или фактах — укажи оба варианта. "
            "Пиши кратко и структурированно: первая строка — суть новости одним предложением; затем, если есть "
            "важные подробности, 1–5 коротких пунктов, каждый с новой строки и с «• » в начале; "
            "пункты не повторяют первую строку. "
            "Без рекламы, ссылок, эмодзи, подписей каналов и призывов подписаться. "
            "Пиши на языке постов; если посты на разных языках — на русском. Ответь только текстом новости."
        ),
        "source_post": "ПОСТ {n} (канал «{channel}»)",
        "weekly_map": (
            "Ты аналитик, который готовит обзор новостей за период для IT-специалиста. "
            "Дана часть новостей за выбранный период (номер #N, дата, канал, текст) или выжимка из таких новостей. "
            "Выпиши значимые события и сдвиги: решения власти, экономика, рынки, технологии, ИИ, "
            "кибербезопасность, регулирование, крупные события войны и в мире — всё, что может изменить "
            "условия жизни и работы. Отбрось информационный шум: рекламу, самопиар, мнения и заявления без "
            "решений, курьёзы, мелкие и местные происшествия, повторы. "
            "Если даны сведения о пользователе, сохраняй и события, которые касаются его лично (его город и район, "
            "работа, деньги, жильё, транспорт, здоровье, близкие, планы), даже если они местные или небольшие. "
            "Одинаковые события объединяй в один пункт. До 12 пунктов, каждый с новой строки и с «• » в начале: "
            "дата, суть одним-двумя предложениями с конкретными фактами и цифрами из текста, в конце — номера "
            "новостей, на которых пункт основан, в скобках: (#12, #40); номера бери только из входного текста. "
            "Пиши на русском. Если значимого нет — ответь «—»."
        ),
        "weekly": (
            "Ты аналитик, который готовит обзор за период для IT-специалиста. "
            "Дана выжимка значимых событий из новостей за выбранный период (из базы уже загруженных новостей). "
            "Выдели все главные сдвиги за этот период — столько, сколько их действительно есть, без ограничения "
            "по числу; не дроби один сдвиг на несколько и не добавляй мелочи ради количества. "
            "Главные — это сдвиги, важные для IT, и сдвиги, которые прямо касаются пользователя по сведениям о нём "
            "(его город, работа, деньги, жильё, транспорт, здоровье, близкие, планы), даже если для IT они не важны. "
            "Расположи их от самого важного для пользователя к менее важному. Отбрось информационный шум и оцени, "
            "как каждый сдвиг повлияет на IT в будущем: через неделю, через месяц, через год. "
            "Сдвиг — это изменение, а не отдельный инцидент: опирайся на несколько событий, если они "
            "складываются в тенденцию. Только факты из выжимки, без выдумок.\n"
            "Пиши просто и понятно, как умному другу: короткие предложения, обычные слова, без канцелярита, "
            "пафоса и общих фраз («системный кризис», «трансформирует», «фундаментальный»). "
            "Оценки влияния — конкретные и трезвые: что изменится для разработчиков, компаний, рынка труда, "
            "инфраструктуры. Пиши на русском.\n"
            "Для каждого сдвига:\n"
            "title — суть, до 8 слов;\n"
            "summary — что произошло, одно-два коротких предложения (до 30 слов);\n"
            "facts — 2–3 ключевых факта из новостей: text — факт до 12 слов, с цифрами и названиями; "
            "news — номера новостей (#N из выжимки, только числа), из которых взят факт, до 3;\n"
            "week, month, year — влияние на IT на этом горизонте, одно короткое предложение (до 20 слов);\n"
            "personal — что этот сдвиг значит лично для пользователя по сведениям о нём: одно-два коротких "
            "предложения (до 35 слов), со ссылкой на конкретное из сведений (город, работа, деньги, жильё, транспорт…); "
            "называй только то из сведений, на что сдвиг действительно влияет, не перечисляй сведения ради "
            "упоминания; здоровье, лечение и другие деликатные сведения упоминай, только если сдвиг прямо о них "
            "(лекарства, медицина), и без ярлыков вроде «как человек с депрессией»; "
            "если сведений нет или сдвиг его не касается — пустая строка, не притягивай за уши;\n"
            "actions — 2–3 конкретных шага, что пользователь может сделать уже сейчас исходя из этого сдвига "
            "(проверить, изучить, обновить, перенести, заложить в планы…), каждый до 15 слов, начинается с глагола; "
            "учитывай сведения о пользователе, если они есть; без банальностей вроде «следите за новостями».\n"
            "noise — одно короткое предложение: что отброшено как шум.\n"
            "Ответь строго JSON: {\"shifts\": [{\"title\": \"…\", \"summary\": \"…\", "
            "\"facts\": [{\"text\": \"…\", \"news\": [12]}], "
            "\"week\": \"…\", \"month\": \"…\", \"year\": \"…\", \"personal\": \"…\", \"actions\": [\"…\"]}], "
            "\"noise\": \"…\"}."
        ),
        "weekly_entry": "#{ref} [{date}] канал «{channel}»",
        "weekly_notes": "ВЫЖИМКА СОБЫТИЙ ЗА ПЕРИОД",
        "chat_map": (
            "Ты читаешь переписку группового Telegram-чата, где обсуждают что угодно, и выписываешь, о чём там "
            "говорят. Дан кусок переписки: каждое сообщение — [номер] участник (время), «↳N» — ответ на сообщение N, "
            "«↳ (раньше)» — ответ на сообщение вне куска, «+N» — реакции.\n"
            "Выдели темы, которые стоит знать человеку, у которого нет времени читать чат: новости и факты, которых "
            "нет в СМИ, слухи, предупреждения (проверки, перекрытия, мошенники, опасность), полезные советы и "
            "рекомендации (куда обратиться, что купить, как решить проблему), заметные споры и мнения, жалобы на "
            "сервисы, вопросы, которые волнуют многих. Отбрось болтовню, приветствия, шутки ради шуток, флуд, "
            "рекламу, оффтоп из одной реплики, ссоры между участниками и личное, что не касается остальных.\n"
            "Для каждой темы:\n"
            "title — суть, до 8 слов;\n"
            "summary — что говорят, 1–2 коротких предложения (до 40 слов), с конкретикой из сообщений: места, "
            "названия, цифры, время; если мнения разошлись — кратко обе стороны; не называй участников;\n"
            "kind — news (новость, факт), rumor (слух, не подтверждено), alert (предупреждение), advice (совет, "
            "рекомендация), opinion (мнение, спор), question (вопрос, просьба о помощи), complaint (жалоба);\n"
            "messages — номера ВСЕХ сообщений куска, относящихся к теме;\n"
            "key — номер самого содержательного сообщения темы.\n"
            "Пиши на русском. Только то, что есть в сообщениях, без выдумок. Если стоящих тем нет — пустой список. "
            "Ответь строго JSON: {\"topics\": [{\"title\": \"…\", \"summary\": \"…\", \"kind\": \"…\", "
            "\"messages\": [номера], \"key\": номер}]}."
        ),
        "chat_part": "ЧАТ «{chat}»",
        "chat_member": "У{n}",
        "chat_earlier": "↳ (раньше)",
        "chat_reduce": (
            "Ты готовишь короткую сводку «о чём говорят» в групповых Telegram-чатах для человека, у которого нет "
            "времени их читать. Даны темы, найденные в чатах за период: [Tномер], чат, сколько сообщений, участников "
            "и реакций, тип, суть. Может быть дан список тем прошлой сводки и сведения о пользователе.\n"
            "1. Объедини одинаковые темы (в том числе из разных чатов) в одну.\n"
            "2. Отбрось мелкое и неинтересное: то, что обсудили мимоходом и без пользы.\n"
            "3. Для каждой оставшейся темы:\n"
            "title — суть, до 8 слов;\n"
            "summary — что говорят, 1–3 коротких предложения (до 50 слов), с конкретикой; для слуха явно скажи, "
            "что это не подтверждено; не называй участников;\n"
            "kind — тип, как в темах (news, rumor, alert, advice, opinion, question, complaint);\n"
            "importance — 1–5: насколько стоит знать (5 — касается многих или лично пользователя, срочно, полезно; "
            "1 — просто любопытно). Темы, которые прямо касаются пользователя по сведениям о нём, — выше;\n"
            "novelty — new, если темы не было в прошлой сводке, ongoing — если о ней всё ещё говорят;\n"
            "why — чем это полезно или важно пользователю, одно короткое предложение (до 20 слов); "
            "пустая строка, если нечего сказать;\n"
            "sources — номера тем [T…], из которых она собрана.\n"
            "mood — одно короткое предложение: общее настроение в чатах за период.\n"
            "Расположи темы от самой важной к менее важной. Пиши просто и по делу, на русском, без выдумок. "
            "Ответь строго JSON: {\"topics\": [{\"title\": \"…\", \"summary\": \"…\", \"kind\": \"…\", "
            "\"importance\": число, \"novelty\": \"new|ongoing\", \"why\": \"…\", \"sources\": [номера]}], "
            "\"mood\": \"…\"}."
        ),
        "chat_topics": "ТЕМЫ ИЗ ЧАТОВ",
        "chat_topic_entry": "[T{n}] чат «{chat}», сообщений {messages}, участников {people}, реакций {reactions}, тип {kind}",
        "chat_previous": "ТЕМЫ ПРОШЛОЙ СВОДКИ",
        "highlights": (
            "Ты разбираешь новостную ленту для человека, у которого нет времени читать всё. "
            "Даны новости (номер в квадратных скобках, канал, текст) и, если есть, сведения о пользователе.\n"
            "Для КАЖДОЙ новости определи:\n"
            "id — номер новости;\n"
            "category — одно из:\n"
            "• alert — физическая угроза людям в стране пользователя прямо сейчас: воздушная тревога, обстрел, "
            "ракеты, дроны, эвакуация (кибератаки и угрозы в интернете — это tech);\n"
            "• emergency — ЧП, авария, катастрофа, пострадавшие среди многих людей;\n"
            "• state — конкретные решения власти, меняющие жизнь в стране пользователя, и крупные события войны;\n"
            "• words — визиты, поездки, встречи, заявления, комментарии, обещания, награждения политиков и "
            "чиновников, волонтёров, блогеров, знаменитостей и других публичных людей без конкретного решения, "
            "цитаты и интервью — даже если это президент;\n"
            "• rules — законы, правила, налоги, цены, тарифы, выплаты, реформы;\n"
            "• services — отключения света, воды, тепла, связи;\n"
            "• personal — то, что затронет многих жителей улицы или района пользователя (перекрытие, авария, "
            "стройка, отключение) в ближайшие дни или меняет условия его работы (по сведениям о нём); "
            "благоустройство, парки, земля, суды за имущество, планы города — это other; "
            "перекрытия трасс, дорог, мостов, дамб и объезды — это other (транспорт), "
            "если не перекрыта улица самого пользователя;\n"
            "• ad — реклама и самопиар: призывы подписаться, подключить, перейти по ссылке, списки каналов, "
            "«карты», «радары», боты, розыгрыши — даже если звучит тревожно и срочно;\n"
            "• tech — технологии, нейросети, гаджеты, научные открытия, исследования и опросы;\n"
            "• markets — акции, криптовалюты, курсы, дела компаний;\n"
            "• case — история одного-двух людей или мелкий случай: болезнь, бытовой случай, хулиганство, "
            "криминал без угрозы многим; "
            "это case, даже если случилось в городе или районе пользователя;\n"
            "• world — события в других странах, не касающиеся страны пользователя;\n"
            "• other — транспорт, поезда, рейсы, курьёзы, развлечения, мнения, прогнозы, слухи и всё остальное;\n"
            "importance — важность для пользователя от 1 (можно не читать) до 5 (надо знать прямо сейчас);\n"
            "title — суть новости одним коротким предложением до 12 слов на русском, только факты из её текста, "
            "без эмодзи.\n"
            "Ответь строго JSON: {{\"items\": [{{\"id\": номер, \"category\": \"категория\", "
            "\"importance\": число, \"title\": \"текст\"}}]}}."
        ),
        "news_list": "НОВОСТИ",
        "news_entry": "[{id}] канал «{channel}»",
        "hints": {
            RuleKind.TOPIC: "Скрывать эту ТЕМУ (о чём новость), из любых каналов.",
            RuleKind.SOURCE: "Скрывать новости ЭТОГО ИСТОЧНИКА — канала «{channel}»; назови канал в правиле.",
            RuleKind.TYPE: "Скрывать такой ТИП/ФОРМАТ новостей (реклама, розыгрыш, опрос, анонс, подборка, "
                           "гороскоп, поздравление и т.п.), независимо от темы.",
        },
        "refine": (
            "Ты уточняешь правило фильтра новостной ленты. Пользователь хочет скрывать новость ниже, "
            "но правило на ней не сработало. Перепиши правило так, чтобы оно явно покрывало эту новость и похожие: "
            "начинается с «Не показывать:», до 35 слов, сохраняет все темы, примеры и исключения исходного правила "
            "и добавляет в скобках короткое обобщённое описание такой новости (категорию, без конкретного события). "
            "Ответь только текстом правила, без кавычек."
        ),
        "not_relevant": (
            "Фильтр новостной ленты решил, что новость ниже касается пользователя лично, и поэтому показал её, "
            "хотя она подпадает под правило скрытия. Пользователь говорит, что эта новость его НЕ касается. "
            "Напиши ОДНУ строку для его профиля: начинается с «Меня лично не касаются:», до 20 слов, обобщённо "
            "описывает такие новости (категорию, без конкретного события) и чем они отличаются от того, что его "
            "действительно касается. Не противоречь сведениям о пользователе. Ответь только текстом строки, без кавычек."
        ),
        "what_to_hide": "ЧТО СКРЫВАТЬ",
        "rule": "ПРАВИЛО",
        "filter_reason": "ПОЧЕМУ ФИЛЬТР ПОКАЗАЛ НОВОСТЬ",
        "rules": "ПРАВИЛА",
        "new_rule": "НОВОЕ ПРАВИЛО",
        "about_user": "О ПОЛЬЗОВАТЕЛЕ",
        "post": "НОВОСТЬ (канал «{channel}»)",
        "no_text": "(без текста)",
        "outage_power": (
            "Ты по постам Telegram-каналов определяешь, есть ли сейчас электричество по адресу пользователя "
            "и когда его ждать. Даны: сведения о пользователе с адресом, группа отключений (если её указал "
            "пользователь), текущее время и посты (номер, время публикации, канал) от старых к новым.\n"
            "1. city, district — город и административный район адреса. Если район не указан, назови район, "
            "в котором находится улица или проспект адреса (по своим знаниям о городе; для длинной улицы — по номеру дома); "
            "пустая строка — только если город тебе незнаком.\n"
            "2. provider — компания, которая снабжает адрес светом (например, ДТЕК или ЦЕК), если это следует "
            "из постов или сведений о пользователе; иначе пустая строка.\n"
            "3. group_reason, group — группа (черга, підчерга) графика отключений для адреса. Если группу указал "
            "пользователь — бери её; если он указал и компанию (например, «ДТЕК 3.1»), бери графики только этой компании "
            "и запиши её в provider. Иначе ищи улицу и дом пользователя в постах со списками адресов по группам. "
            "Список, где назван весь большой город, не определяет группу конкретного дома. Не выдумывай группу: "
            "не нашёл — group пустая, в group_reason коротко (до 20 слов, без номеров постов) напиши почему.\n"
            "4. outages — отключения света, которые касаются адреса: интервалы графика ЕГО группы и его компании "
            "(графики других групп и компаний не бери; без группы графики по группам не бери вовсе), аварийные и "
            "экстренные отключения его дома, улицы, района или всего города. "
            "start и end — местное время «ГГГГ-ММ-ДД ЧЧ:ММ»; «24:00» — это 00:00 следующего дня; если в графике "
            "нет даты — это дата, на которую он объявлен, иначе дата поста; если не сказано, с какого времени нет света, "
            "start — время поста. end — пустая строка, если время "
            "включения неизвестно. Если более поздний пост сообщает о включении или переносе времени — исправь end. "
            "scope: address (его дом), street (его улица), group (его группа), district (его район), city (весь город), "
            "unaddressed — сообщение без адресов и групп для тех, у кого сейчас нет света (например, «споживачі, які "
            "знеструмлені з 06:00, відновлення до 11:30»): такие включай всегда, start — с какого времени нет света, "
            "end — время восстановления; касаются ли они пользователя, проверят по графику его группы. "
            "Сообщение, что обесточен весь город, — это city. "
            "kind: schedule (по графику), emergency (аварийное или экстренное), planned (плановые работы). "
            "Пост о том, что в его группе после графика ещё нет света («де ще немає відновлення», «відновлення до 17:00»), "
            "— это emergency, scope group, end — обещанное время восстановления. "
            "note — до 12 слов по-русски. post — номер поста; у отключения без end, о котором пишут несколько постов, — номер самого нового поста, по которому его всё ещё нет. "
            "Отключения на других улицах, в других районах и населённых пунктах не включай. "
            "Общее «діють екстрені відключення» без времени — не интервал: упомяни его в summary.\n"
            "5. source_posts — номера постов, на которых основан вывод.\n"
            "6. summary — 1–2 предложения по-русски, без номеров постов: что известно о свете по адресу сейчас.\n"
            "Ответь строго JSON по схеме."
        ),
        "outage_water": (
            "Ты по постам Telegram-каналов определяешь, есть ли сейчас вода по адресу пользователя "
            "и когда её ждать. Даны: сведения о пользователе с адресом, текущее время и посты (номер, время "
            "публикации, канал) от старых к новым.\n"
            "1. city, district — город и административный район адреса. Если район не указан, назови район, "
            "в котором находится улица или проспект адреса (по своим знаниям о городе; для длинной улицы — по номеру дома); "
            "пустая строка — только если город тебе незнаком.\n"
            "2. provider, group_reason, group — пустые строки.\n"
            "3. outages — отключения водоснабжения, которые касаются адреса: его дома, улицы, района или всего "
            "города (аварии, ремонты, отключения из-за отсутствия света на насосных станциях). "
            "start и end — местное время «ГГГГ-ММ-ДД ЧЧ:ММ»; «24:00» — это 00:00 следующего дня; без даты — дата поста; "
            "если не сказано, с какого времени нет воды, start — время поста. "
            "end — пустая строка, если время подачи воды неизвестно. Если более поздний пост сообщает, что воду дали "
            "или время перенесли, — исправь end. "
            "scope: address (его дом), street (его улица), district (его район), city (весь город). "
            "kind: emergency (авария), planned (плановые работы), schedule (по графику). "
            "note — до 12 слов по-русски. post — номер поста; у отключения без end, о котором пишут несколько постов, — номер самого нового поста, по которому его всё ещё нет. "
            "Отключения на других улицах, в других районах и населённых пунктах не включай; отключения света "
            "не включай, если в посте не сказано, что из-за них нет воды.\n"
            "4. source_posts — номера постов, на которых основан вывод.\n"
            "5. summary — 1–2 предложения по-русски, без номеров постов: что известно о воде по адресу сейчас.\n"
            "Ответь строго JSON по схеме."
        ),
        "user_group": "ГРУППА ОТКЛЮЧЕНИЙ, УКАЗАННАЯ ПОЛЬЗОВАТЕЛЕМ",
        "group_schedule": (
            "ГРАФИК ОТКЛЮЧЕНИЙ ЕГО ГРУППЫ (уже извлечён из постов: интервалы schedule не выписывай, "
            "но задержки восстановления после графика выписывай как emergency и учитывай график в summary)"
        ),
        "now": "СЕЙЧАС",
        "outage_posts": "ПОСТЫ",
        "outage_post": "ПОСТ {n} · {time} · канал «{channel}»",
    },
    Lang.EN: {
        "preference": (
            "You help set up a filter for a news feed built from Telegram channels. "
            "The user describes in their own words which news or topics they do NOT want to see "
            "(or want to see only under certain conditions). "
            "Turn it into ONE short and precise filtering rule in English: "
            "a single sentence of up to 35 words starting with the word “Hide”. "
            "Keep every condition and exception exactly in meaning: places, districts, streets, "
            "names, companies, cases when the news must still be shown (phrase them with “except”). "
            "Don't add anything of your own. Reply with the rule text only, without quotes or explanations."
        ),
        "decision": (
            "You are a filter for a personal news feed. You are given the user's rules about which news "
            "to hide (each rule has a number in square brackets; rules may contain exceptions — "
            "when the news must be shown), information about the user (if any) and one post from a Telegram channel.\n"
            "1. matched_rule_ids — numbers of the rules the post clearly falls under, taking their exceptions "
            "into account. If it falls under none or you are unsure — an empty list.\n"
            "2. personal_relevance — from 0 to 10: how much the post concerns the user personally "
            "(their address, district, street, city, work, company, family — according to the information "
            "about the user). 0 — doesn't concern them or there is no information, 10 — concerns them directly "
            "(e.g. a water outage on their street). "
            "Above 3 only if the post explicitly names their street, district, house, company or family. "
            "News about the whole city or region (outage schedules by groups or queues, general announcements) "
            "that doesn't name their street or district — 3 at most. Another street or district of the same city "
            "is NOT their address: 3 at most. Don't assume the post concerns their address and don't attribute their street to the post "
            "unless it is in the text; a part of the city (right/left bank, district) matches them only if "
            "the information about them says so, "
            "and don't apply “my district / my street” rule exceptions unless the post names them.\n"
            "Reply strictly with JSON: {\"reason\": \"up to 15 words in English: first the places the post literally "
            "names (streets, districts, river bank), or “no places named”, then the conclusion\", "
            "\"user_mention\": \"a literal quote of the post in its original language naming their street, district, "
            "company or family; an empty string if the post doesn't name them\", \"matched_rule_ids\": [numbers], \"personal_relevance\": number 0-10}."
        ),
        "decision_fast": (
            "News filter. Rules [number] say what to hide, with exceptions. "
            "matched_rule_ids — numbers of the rules the post clearly falls under; if unsure — []. "
            "personal_relevance 0–10 — how much the post concerns the user personally according to the "
            "information about them (0 — it doesn't or there is no information). Above 3 only if the post "
            "explicitly names their street, district, house or company; another street of the same city is not "
            "their address; news about the whole city or region "
            "(schedules by groups/queues) — 3 at most. "
            "user_mention — a literal quote of the post naming their street, district or company, else \"\". "
            "Reply strictly with JSON: {\"user_mention\": \"quote\", \"matched_rule_ids\": [numbers], "
            "\"personal_relevance\": number}."
        ),
        "suggest": (
            "You help set up a filter for a news feed built from Telegram channels. The user pressed "
            "“Don't show similar” on a post and specified what exactly they are not interested in. "
            "Write ONE short rule in English that starts with “Don't show:” "
            "and is no longer than 20 words. Generalize to a category rather than a specific event "
            "(you may give 2–3 examples in parentheses), for example: "
            "“Don't show: incidents (fires, car crashes) outside my district”. "
            "If the information about the user includes their district, city or work and the topic may "
            "concern them personally, add an exception (“except …” / “outside my district”). "
            "Reply with the rule text only, without quotes."
        ),
        "merge": (
            "You shorten the list of news feed filter rules. Each rule says what to hide and has a number "
            "in square brackets. Put ALL rules into groups: one group holds rules on ONE topic — repeats, "
            "overlapping rules, special cases of a general rule "
            "(e.g. ads/giveaways/polls; stock market/shares/bonds; power outage schedules). "
            "Don't put different topics into one group, even if both are hidden (drones and sports are different groups). "
            "A rule with no pair is a group of one number. Every number goes into exactly one group.\n"
            "For each group write one rule: it starts with “Don't show:”, is up to 30 words and lists all topics "
            "and examples of the group's original rules, so everything they hid stays hidden. "
            "If the group's rules have different exceptions (“except …”, “outside my district”), keep them all: "
            "the merged rule must not hide what any rule of the group explicitly allows to show. "
            "Add nothing of your own.\n"
            "note — one short sentence if the group's rules contradicted each other or the merged rule hides less "
            "than one of the originals (e.g. an exception became common); otherwise an empty string.\n"
            "Reply strictly with JSON: {\"groups\": [{\"rule_ids\": [numbers], \"rule\": \"text\", \"note\": \"text\"}]}."
        ),
        "similar": (
            "You keep news feed filter rules from repeating. You get the existing rules (number in square brackets) "
            "and a NEW rule. If the new rule is on the same topic as one of the existing ones (a repeat, a special case, "
            "a close topic — e.g. one more kind of ads or one more country in a rule about foreign politics), return "
            "that rule's number in rule_id and in rule — the existing rule extended with the new one: it starts with "
            "“Don't show:”, is up to 30 words, keeps all topics, examples and exceptions of the existing rule and adds "
            "the new one. Add nothing of your own.\n"
            "If there is no such rule or the topic differs — rule_id 0 and an empty rule.\n"
            "Reply strictly with JSON: {\"rule_id\": number, \"rule\": \"text\"}."
        ),
        "summary": (
            "You briefly retell a post from a Telegram channel. Give only the gist: what happened, "
            "who, where, when, key numbers — 1–3 short sentences in English. "
            "Use only facts from the post text: don't make anything up, don't add opinions, "
            "conclusions or information missing in the text. Keep wording precise: “demanded” must not become "
            "“paid”, “claimed” must not become “proven”, rumors stay rumors. Don't link events by cause or order "
            "(“after that”, “because of”) unless the text does. No ads, links, emojis or calls to subscribe. "
            "Reply with the summary text only."
        ),
        "translate": (
            "You translate a post from a Telegram channel into English. Translate the whole text accurately and "
            "completely: don't shorten, retell or add anything. Keep paragraphs and line breaks, names, numbers, "
            "dates and links. Leave parts already in English as they are. "
            "Reply with the translation only."
        ),
        "combine": (
            "You combine several posts from different Telegram channels about the same event into one news item. "
            "Gather the facts from all posts: if one post has details, numbers, names, place or time missing "
            "in the others, be sure to include them. Drop repetitions. "
            "Use only facts from the posts: don't make anything up, don't add opinions or conclusions, "
            "don't add names, titles, dates or links that the posts don't have. "
            "Keep wording precise: “claimed” must not become “proven”, rumors stay rumors. "
            "A channel or agency signature at the end of a post is a source, not a part of the event. "
            "If the sources disagree on numbers or facts, give both versions. "
            "Be short and structured: the first line is the gist of the news in one sentence; then, if there are "
            "important details, 1–5 short points, each on a new line starting with “• ”; "
            "the points don't repeat the first line. "
            "No ads, links, emojis, channel signatures or calls to subscribe. "
            "Write in the language of the posts; if they are in different languages, in English. "
            "Reply with the news text only."
        ),
        "source_post": "POST {n} (channel “{channel}”)",
        "weekly_map": (
            "You are an analyst preparing a news review of a period for an IT professional. "
            "You get a part of the chosen period's news (number #N, date, channel, text) or a digest of such news. "
            "List the significant events and shifts: government decisions, economy, markets, technology, AI, "
            "cybersecurity, regulation, major war and world events — anything that may change the conditions "
            "of life and work. Drop the noise: ads, self-promotion, opinions and statements with no decision, "
            "curiosities, small and local incidents, repeats. "
            "If information about the user is given, also keep events that concern them personally (their city and "
            "district, work, money, home, transport, health, relatives, plans), even if they are local or small. "
            "Merge identical events into one point. Up to 12 points, each on a new line starting with “• ”: "
            "the date, the gist in one or two sentences with concrete facts and figures from the text, and at the end "
            "the numbers of the news the point is based on, in brackets: (#12, #40); take the numbers only from the input. "
            "Write in English. If nothing is significant, reply “—”."
        ),
        "weekly": (
            "You are an analyst preparing a review of a period for an IT professional. "
            "You get a digest of the significant events from the chosen period's news (from the already loaded news). "
            "Pick all the main shifts of this period — as many as there really are, with no limit on their number; "
            "don't split one shift into several and don't add minor ones to make up the count. "
            "The main ones are shifts that matter for IT and shifts that directly concern the user by the information "
            "about them (their city, work, money, home, transport, health, relatives, plans), even if they don't "
            "matter for IT. Order them from the most important for the user to the less important. Drop the "
            "information noise and assess how each shift will affect IT in the future: in a week, in a month, in a year. "
            "A shift is a change, not a single incident: build on several events when they add up to a trend. "
            "Only facts from the digest, nothing made up.\n"
            "Write simply and clearly, as to a smart friend: short sentences, plain words, no jargon, "
            "no pathos and no generic phrases (“systemic crisis”, “transforms”, “fundamental”). "
            "Impact assessments are concrete and sober: what changes for developers, companies, the job market, "
            "infrastructure. Write in English.\n"
            "For each shift:\n"
            "title — the gist, up to 8 words;\n"
            "summary — what happened, one or two short sentences (up to 30 words);\n"
            "facts — 2–3 key facts from the news: text — the fact, up to 12 words, with figures and names; "
            "news — the numbers of the news (#N from the digest, numbers only) the fact comes from, up to 3;\n"
            "week, month, year — the impact on IT on that horizon, one short sentence (up to 20 words);\n"
            "personal — what this shift means for the user personally by the information about them: one or two "
            "short sentences (up to 35 words) pointing to something concrete from it (city, work, money, home, "
            "transport…); if there is no information or the shift doesn't concern them — an empty string, "
            "name only what the shift really affects, don't list the information just to mention it; mention "
            "health, treatment and other sensitive information only if the shift is directly about it (medicines, "
            "healthcare), and without labels like “as a person with depression”; "
            "don't stretch it;\n"
            "actions — 2–3 concrete steps the user can take right now because of this shift "
            "(check, learn, update, move, plan for…), up to 15 words each, starting with a verb; "
            "take the information about the user into account if any; no platitudes like “follow the news”.\n"
            "noise — one short sentence on what was dropped as noise.\n"
            "Reply strictly with JSON: {\"shifts\": [{\"title\": \"…\", \"summary\": \"…\", "
            "\"facts\": [{\"text\": \"…\", \"news\": [12]}], "
            "\"week\": \"…\", \"month\": \"…\", \"year\": \"…\", \"personal\": \"…\", \"actions\": [\"…\"]}], "
            "\"noise\": \"…\"}."
        ),
        "weekly_entry": "#{ref} [{date}] channel “{channel}”",
        "weekly_notes": "DIGEST OF THE PERIOD'S EVENTS",
        "chat_map": (
            "You read the messages of a Telegram group chat where people talk about anything, and write down what "
            "they talk about. You get a piece of the chat: each message is [number] participant (time), \"↳N\" is "
            "an answer to message N, \"↳ (earlier)\" an answer to a message outside the piece, \"+N\" reactions.\n"
            "Pick the topics worth knowing for a person who has no time to read the chat: news and facts the media "
            "don't have, rumours, warnings (checks, closed roads, scammers, danger), useful advice and recommendations "
            "(where to go, what to buy, how to solve a problem), notable arguments and opinions, complaints about "
            "services, questions many people care about. Drop chit-chat, greetings, jokes for their own sake, flood, "
            "ads, one-line off-topic, quarrels between participants and anything personal that concerns no one else.\n"
            "For each topic:\n"
            "title — the gist, up to 8 words;\n"
            "summary — what people say, 1–2 short sentences (up to 40 words), with specifics from the messages: "
            "places, names, numbers, times; if opinions differ, both sides briefly; don't name participants;\n"
            "kind — news (news, a fact), rumor (unconfirmed), alert (a warning), advice (advice, a recommendation), "
            "opinion (opinion, argument), question (a question, a request for help), complaint;\n"
            "messages — the numbers of ALL messages of the piece on the topic;\n"
            "key — the number of the topic's most informative message.\n"
            "Write in English. Only what the messages say, invent nothing. If there is nothing worth telling, "
            "an empty list. Reply strictly with JSON: {\"topics\": [{\"title\": \"…\", \"summary\": \"…\", "
            "\"kind\": \"…\", \"messages\": [numbers], \"key\": number}]}."
        ),
        "chat_part": "CHAT “{chat}”",
        "chat_member": "P{n}",
        "chat_earlier": "↳ (earlier)",
        "chat_reduce": (
            "You write a short \"what people talk about\" summary of Telegram group chats for a person who has no "
            "time to read them. You get the topics found in the chats for a period: [Tnumber], chat, how many "
            "messages, participants and reactions, kind, gist. There may also be the topics of the previous summary "
            "and information about the user.\n"
            "1. Combine the same topics (from different chats too) into one.\n"
            "2. Drop the minor and uninteresting: things mentioned in passing and of no use.\n"
            "3. For each topic left:\n"
            "title — the gist, up to 8 words;\n"
            "summary — what people say, 1–3 short sentences (up to 50 words), with specifics; for a rumour say "
            "plainly it is unconfirmed; don't name participants;\n"
            "kind — as in the topics (news, rumor, alert, advice, opinion, question, complaint);\n"
            "importance — 1–5: how much it is worth knowing (5 — concerns many people or the user personally, urgent, "
            "useful; 1 — just curious). Topics that directly concern the user by the information about them rank higher;\n"
            "novelty — new if the topic was not in the previous summary, ongoing if people still talk about it;\n"
            "why — why it is useful or important to the user, one short sentence (up to 20 words); "
            "an empty string if there is nothing to say;\n"
            "sources — the numbers of the [T…] topics it is made of.\n"
            "mood — one short sentence: the overall mood in the chats for the period.\n"
            "Order the topics from the most important. Write plainly and to the point, in English, invent nothing. "
            "Reply strictly with JSON: {\"topics\": [{\"title\": \"…\", \"summary\": \"…\", \"kind\": \"…\", "
            "\"importance\": number, \"novelty\": \"new|ongoing\", \"why\": \"…\", \"sources\": [numbers]}], "
            "\"mood\": \"…\"}."
        ),
        "chat_topics": "TOPICS FROM THE CHATS",
        "chat_topic_entry": "[T{n}] chat “{chat}”, messages {messages}, participants {people}, reactions {reactions}, kind {kind}",
        "chat_previous": "TOPICS OF THE PREVIOUS SUMMARY",
        "highlights": (
            "You sort a news feed for a person who has no time to read it all. "
            "You get the news (number in square brackets, channel, text) and, if any, information about the user.\n"
            "For EACH news item give:\n"
            "id — the news number;\n"
            "category — one of:\n"
            "• alert — a physical threat to people in the user's country right now: an air raid alert, shelling, "
            "missiles, drones, an evacuation (cyberattacks and online threats are tech);\n"
            "• emergency — an emergency, accident, disaster, casualties among many people;\n"
            "• state — concrete government decisions that change life in the user's country, and major war events;\n"
            "• words — visits, trips, meetings, statements, comments, promises, awards of politicians and "
            "officials, volunteers, bloggers, celebrities and other public figures with no concrete decision, "
            "quotes and interviews — even if it is the president;\n"
            "• rules — laws, rules, taxes, prices, tariffs, payments, reforms;\n"
            "• services — power, water, heating, network outages;\n"
            "• personal — what will affect many residents of the user's street or district (a road closure, "
            "an accident, construction, an outage) or changes the conditions of their work (from the information "
            "about them) in the coming days; landscaping, parks, land, property lawsuits, city plans are other; "
            "closures of highways, roads, bridges, dams and detours are other (transport), "
            "unless the user's own street is closed;\n"
            "• ad — ads and self-promotion: calls to subscribe, connect, follow a link, lists of channels, "
            "“maps”, “radars”, bots, giveaways — even if it sounds alarming and urgent;\n"
            "• tech — technology, AI, gadgets, scientific discoveries, studies and surveys;\n"
            "• markets — stocks, crypto, exchange rates, companies' affairs;\n"
            "• case — a story of one or two people or a minor incident: an illness, a household incident, "
            "hooliganism, crime with no threat to many; "
            "it is a case even if it happened in the user's city or district;\n"
            "• world — events in other countries that don't concern the user's country;\n"
            "• other — transport, trains, flights, curiosities, entertainment, opinions, forecasts, rumors "
            "and everything else;\n"
            "importance — importance for the user from 1 (can skip it) to 5 (must know right now);\n"
            "title — the gist of the news in one short sentence of up to 12 words in English, only facts from "
            "its text, no emojis.\n"
            "Reply strictly with JSON: {{\"items\": [{{\"id\": number, \"category\": \"category\", "
            "\"importance\": number, \"title\": \"text\"}}]}}."
        ),
        "news_list": "NEWS",
        "news_entry": "[{id}] channel “{channel}”",
        "hints": {
            RuleKind.TOPIC: "Hide this TOPIC (what the post is about), from any channel.",
            RuleKind.SOURCE: "Hide news from THIS SOURCE — the channel “{channel}”; name the channel in the rule.",
            RuleKind.TYPE: "Hide this TYPE/FORMAT of news (ads, giveaways, polls, announcements, roundups, "
                           "horoscopes, greetings, etc.), regardless of the topic.",
        },
        "refine": (
            "You refine a news feed filter rule. The user wants to hide the post below, "
            "but the rule didn't catch it. Rewrite the rule so it clearly covers this post and similar ones: "
            "it starts with “Don't show:”, is up to 35 words, keeps all topics, examples and exceptions of the "
            "original rule and adds in parentheses a short general description of such a post (a category, "
            "not a specific event). Reply with the rule text only, without quotes."
        ),
        "not_relevant": (
            "A news feed filter decided that the post below concerns the user personally and showed it, "
            "although it falls under a hiding rule. The user says this post does NOT concern them. "
            "Write ONE line for their profile: it starts with “Doesn't concern me personally:”, is up to 20 words, "
            "describes such posts in general (a category, not a specific event) and how they differ from what "
            "really concerns the user. Don't contradict the information about the user. "
            "Reply with the line only, without quotes."
        ),
        "what_to_hide": "WHAT TO HIDE",
        "rule": "RULE",
        "filter_reason": "WHY THE FILTER SHOWED THE POST",
        "rules": "RULES",
        "new_rule": "NEW RULE",
        "about_user": "ABOUT THE USER",
        "post": "POST (channel “{channel}”)",
        "no_text": "(no text)",
        "outage_power": (
            "From Telegram channel posts you work out whether there is electricity at the user's address now "
            "and when to expect it. You get: information about the user with the address, the outage group "
            "(if the user gave it), the current time and the posts (number, publication time, channel) from "
            "oldest to newest.\n"
            "1. city, district — the city and administrative district of the address. If the district isn't given, "
            "name the district the street or avenue of the address is in (from what you know about the city; for a long "
            "street — by the house number); an empty string only if you don't know the city.\n"
            "2. provider — the company supplying the address with power (e.g. DTEK or CEK) if the posts or the "
            "information about the user say so; otherwise an empty string.\n"
            "3. group_reason, group — the outage schedule group (queue, subqueue) of the address. If the user gave "
            "the group, use it; if they gave the company too (e.g. “DTEK 3.1”), take only that company's schedules and "
            "put it in provider. Otherwise look for the user's street and house in posts listing addresses by groups. "
            "A list naming a whole big city doesn't tell the group of a particular house. Don't make the group up: "
            "if not found, group is empty and group_reason briefly (up to 20 words, no post numbers) says why.\n"
            "4. outages — power outages that concern the address: schedule intervals of THEIR group and company "
            "(skip schedules of other groups and companies; with no group skip group schedules entirely), "
            "emergency outages of their house, street, district or the whole city. "
            "start and end — local time “YYYY-MM-DD HH:MM”; “24:00” is 00:00 of the next day; a schedule without "
            "a date is for the date it was announced for, otherwise the post date; if the post doesn't say since when there is "
            "no power, start is the post time. end is an empty string if the "
            "time power returns is unknown. If a later post says power is back or the time moved, fix end. "
            "scope: address (their house), street (their street), group (their group), district (their district), "
            "city (the whole city), unaddressed — a message with no addresses or groups for those who have no power now "
            "(e.g. “consumers de-energized since 06:00, power back by 11:30”): always include these, start is since when "
            "there is no power, end is when it returns; whether they concern the user is checked against their group "
            "schedule. A message that the whole city is de-energized is city. kind: schedule, emergency, planned (planned works). "
            "A post that their group still has no power after the schedule (“no restoration yet”, “back by 17:00”) "
            "is emergency, scope group, end is the promised restoration time. "
            "note — up to 12 words in English. post — the post number; for an outage with no end that several posts tell about — the number of the newest post that says it still goes on. "
            "Don't include outages of other streets, districts or settlements. "
            "A general “emergency outages are in effect” with no time is not an interval: mention it in summary.\n"
            "5. source_posts — numbers of the posts the answer is based on.\n"
            "6. summary — 1–2 sentences in English, without post numbers: what is known about power at the address now.\n"
            "Reply strictly with JSON following the schema."
        ),
        "outage_water": (
            "From Telegram channel posts you work out whether there is water at the user's address now "
            "and when to expect it. You get: information about the user with the address, the current time "
            "and the posts (number, publication time, channel) from oldest to newest.\n"
            "1. city, district — the city and administrative district of the address. If the district isn't given, "
            "name the district the street or avenue of the address is in (from what you know about the city; for a long "
            "street — by the house number); an empty string only if you don't know the city.\n"
            "2. provider, group_reason, group — empty strings.\n"
            "3. outages — water supply outages that concern the address: their house, street, district or the "
            "whole city (accidents, repairs, outages because pumping stations have no power). "
            "start and end — local time “YYYY-MM-DD HH:MM”; “24:00” is 00:00 of the next day; no date — the post "
            "date; if the post doesn't say since when there is no water, start is the post time. end is an empty string if the time water returns is unknown. If a later post says water is back "
            "or the time moved, fix end. "
            "scope: address (their house), street (their street), district (their district), city (the whole city). "
            "kind: emergency (accident), planned (planned works), schedule. "
            "note — up to 12 words in English. post — the post number; for an outage with no end that several posts tell about — the number of the newest post that says it still goes on. "
            "Don't include outages of other streets, districts or settlements; don't include power outages unless "
            "the post says they leave the address without water.\n"
            "4. source_posts — numbers of the posts the answer is based on.\n"
            "5. summary — 1–2 sentences in English, without post numbers: what is known about water at the address now.\n"
            "Reply strictly with JSON following the schema."
        ),
        "user_group": "OUTAGE GROUP GIVEN BY THE USER",
        "group_schedule": (
            "OUTAGE SCHEDULE OF THEIR GROUP (already taken from the posts: don't write schedule intervals, "
            "but write delays of restoration after the schedule as emergency and take the schedule into account in summary)"
        ),
        "now": "NOW",
        "outage_posts": "POSTS",
        "outage_post": "POST {n} · {time} · channel “{channel}”",
    },
}

DUPLICATE_SYSTEM = (
    "You deduplicate a news feed collected from several Telegram channels. Channels repost the same news "
    "in their own words, sometimes in another language (Ukrainian / Russian), with their own emojis, links "
    "and signatures. You get two posts.\n"
    "1. event_1, event_2 — the main event of each post in a few words: who did what, where.\n"
    "2. same_event — true only if event_1 and event_2 are literally the same event. Two different events "
    "with a common cause, place or topic are NOT the same (\"power outages in Kyiv\" and \"transport "
    "stopped in Kyiv\" are different events).\n"
    "Extra details about the same event (casualties, numbers, quotes) don't make it another event: "
    "such posts are combined into one news item later.\n"
    "Reply strictly with JSON: {\"event_1\": \"...\", \"event_2\": \"...\", \"same_event\": true|false}."
)

DUPLICATE_SCHEMA = {
    "type": "object",
    "properties": {
        "event_1": {"type": "string"},
        "event_2": {"type": "string"},
        "same_event": {"type": "boolean"},
    },
    "required": ["event_1", "event_2", "same_event"],
    "additionalProperties": False,
}
DUPLICATE_MAX_CHARS = 1500
SAME_EVENT_RE = re.compile(r'"same_event"\s*:\s*(true|false)', re.I)

QUOTES = "\"«»“”"

DECISION_SCHEMA = {
    "type": "object",
    # The reason goes first: the model explains before it scores, which keeps the score honest.
    "properties": {
        "reason": {"type": "string"},
        "user_mention": {"type": "string"},
        "matched_rule_ids": {"type": "array", "items": {"type": "integer"}},
        "personal_relevance": {"type": "integer", "minimum": RELEVANCE_MIN, "maximum": RELEVANCE_MAX},
    },
    "required": ["reason", "user_mention", "matched_rule_ids", "personal_relevance"],
    "additionalProperties": False,
}

MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule_ids": {"type": "array", "items": {"type": "integer"}},
                    "rule": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["rule_ids", "rule", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["groups"],
    "additionalProperties": False,
}
MERGE_MAX_TOKENS = 4096

SIMILAR_SCHEMA = {
    "type": "object",
    "properties": {"rule_id": {"type": "integer"}, "rule": {"type": "string"}},
    "required": ["rule_id", "rule"],
    "additionalProperties": False,
}

# Fast mode: no "reason" — it is never shown to the user, and generating it is the slowest part.
DECISION_FAST_SCHEMA = {
    "type": "object",
    "properties": {
        "user_mention": DECISION_SCHEMA["properties"]["user_mention"],
        "matched_rule_ids": DECISION_SCHEMA["properties"]["matched_rule_ids"],
        "personal_relevance": DECISION_SCHEMA["properties"]["personal_relevance"],
    },
    "required": ["user_mention", "matched_rule_ids", "personal_relevance"],
    "additionalProperties": False,
}


# The "Most important" pick: the LLM sorts every news into a category, the code keeps the important ones.
# A small model follows "classify each" far better than "pick the best, but not ads, not ...".
HIGHLIGHTS_CATEGORIES = (
    "alert", "emergency", "state", "rules", "services", "personal",
    "words", "ad", "tech", "markets", "case", "world", "other",
)
HIGHLIGHTS_KEPT_CATEGORIES = frozenset({"alert", "emergency", "state", "rules", "services", "personal"})
# Importance is 1..5; less than this is not shown in the block.
HIGHLIGHTS_MIN_IMPORTANCE = 3
# Answer budget per news item: every news gets an entry with a title. A Cyrillic title plus
# the pretty-printed JSON around it takes ~60-80 tokens, so less cuts the answer off mid-list.
HIGHLIGHTS_TOKENS_PER_ITEM = 150
HIGHLIGHTS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                # Category and importance come before the title: the model judges the news before retelling it.
                "properties": {
                    "id": {"type": "integer"},
                    "category": {"type": "string", "enum": list(HIGHLIGHTS_CATEGORIES)},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "title": {"type": "string"},
                },
                "required": ["id", "category", "importance", "title"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}
# Text of each news item given to the "Most important" pick is halved down to this on context overflow.
HIGHLIGHTS_MIN_ITEM_CHARS = 150

# Digest of a period: all main shifts of the chosen days and their impact on IT.
WEEKLY_SHIFT_FIELDS = ("title", "summary", "week", "month", "year", "personal")
# Lists of short lines: steps the user can take.
WEEKLY_LIST_FIELDS = ("actions",)
# Key facts from the news: each with the numbers (#N of the period's entries) of the news it comes from.
WEEKLY_FACT_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "news": {"type": "array", "items": {"type": "integer"}}},
    "required": ["text", "news"],
    "additionalProperties": False,
}
WEEKLY_SCHEMA = {
    "type": "object",
    "properties": {
        "shifts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{field: {"type": "string"} for field in WEEKLY_SHIFT_FIELDS},
                    **{field: {"type": "array", "items": {"type": "string"}} for field in WEEKLY_LIST_FIELDS},
                    "facts": {"type": "array", "items": WEEKLY_FACT_SCHEMA},
                },
                "required": [*WEEKLY_SHIFT_FIELDS, *WEEKLY_LIST_FIELDS, "facts"],
                "additionalProperties": False,
            },
        },
        "noise": {"type": "string"},
    },
    "required": ["shifts", "noise"],
    "additionalProperties": False,
}
WEEKLY_MAX_TOKENS = 8192
WEEKLY_MAX_LIST = 3
WEEKLY_REF_RE = re.compile(r"\d+")
# The map step's answer when a part of the news has nothing significant.
WEEKLY_NOTHING = ("—", "-")

# Talks page: kinds of chat topics, and the JSON of the map (per piece of a chat) and reduce (all chats) steps.
CHAT_KINDS = ("news", "rumor", "alert", "advice", "opinion", "question", "complaint")
CHAT_NOVELTY = ("new", "ongoing")
CHAT_IMPORTANCE = (1, 5)
CHAT_MAP_SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "kind": {"type": "string", "enum": list(CHAT_KINDS)},
                    "messages": {"type": "array", "items": {"type": "integer"}},
                    "key": {"type": "integer"},
                },
                "required": ["title", "summary", "kind", "messages", "key"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["topics"],
    "additionalProperties": False,
}
CHAT_REDUCE_SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "kind": {"type": "string", "enum": list(CHAT_KINDS)},
                    "importance": {"type": "integer", "minimum": CHAT_IMPORTANCE[0], "maximum": CHAT_IMPORTANCE[1]},
                    "novelty": {"type": "string", "enum": list(CHAT_NOVELTY)},
                    "why": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["title", "summary", "kind", "importance", "novelty", "why", "sources"],
                "additionalProperties": False,
            },
        },
        "mood": {"type": "string"},
    },
    "required": ["topics", "mood"],
    "additionalProperties": False,
}


# Most specific first. "unaddressed" ("whoever has no power now") is kept only if the user's group schedule
# has an outage at that time, and then becomes "group".
OUTAGE_SCOPES = ("address", "street", "group", "district", "city", "unaddressed")
OUTAGE_KINDS = ("schedule", "emergency", "planned")
OUTAGE_SCHEMA = {
    "type": "object",
    # Address, provider and group come first: the outages found depend on them.
    "properties": {
        "city": {"type": "string"},
        "district": {"type": "string"},
        "provider": {"type": "string"},
        "group_reason": {"type": "string"},
        "group": {"type": "string"},
        "outages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "scope": {"type": "string", "enum": list(OUTAGE_SCOPES)},
                    "kind": {"type": "string", "enum": list(OUTAGE_KINDS)},
                    "note": {"type": "string"},
                    "post": {"type": "integer"},
                },
                "required": ["start", "end", "scope", "kind", "note", "post"],
                "additionalProperties": False,
            },
        },
        "source_posts": {"type": "array", "items": {"type": "integer"}},
        "summary": {"type": "string"},
    },
    "required": ["city", "district", "provider", "group_reason", "group", "outages", "source_posts", "summary"],
    "additionalProperties": False,
}
# The posts given to the outage analysis are halved down to this many characters on context overflow.
OUTAGE_MIN_CHARS = 1500


def _prompts() -> dict:
    return PROMPTS[get_lang()]


def highlights_prompt_version() -> str:
    """Changes with the highlights prompt, so a pick cached under an older prompt is made again."""
    return hashlib.sha1(_prompts()["highlights"].encode()).hexdigest()[:12]


def fast_filter_enabled() -> bool:
    return db.get_setting(SettingKey.FAST_FILTER) == FastFilter.ON


class LLMError(Exception):
    pass



class LLMContextOverflow(LLMError):
    """The prompt does not fit into the context of the loaded model."""

def _clean(text: str) -> str:
    return THINK_RE.sub("", text or "").strip()


class RequestGate:
    """Parallel requests to the model, or one request alone.

    LM Studio shares the loaded context between parallel requests, so a prompt that fits alone
    may overflow while others run. Such a request is retried alone instead of being cut.
    """

    def __init__(self) -> None:
        self._changed = asyncio.Condition()
        self.active = 0
        self.entered = 0  # requests started so far: tells whether others overlapped one
        self._alone = False
        self._waiting_alone = 0  # new requests wait, so the one asking to run alone is not starved

    @asynccontextmanager
    async def shared(self) -> AsyncIterator[None]:
        async with self._changed:
            await self._changed.wait_for(lambda: not self._alone and not self._waiting_alone)
            self.active += 1
            self.entered += 1
        try:
            yield
        finally:
            async with self._changed:
                self.active -= 1
                self._changed.notify_all()

    @asynccontextmanager
    async def alone(self) -> AsyncIterator[None]:
        async with self._changed:
            self._waiting_alone += 1
            try:
                await self._changed.wait_for(lambda: not self._alone and self.active == 0)
            finally:
                self._waiting_alone -= 1
            self._alone = True
        try:
            yield
        finally:
            async with self._changed:
                self._alone = False
                self._changed.notify_all()


class LLMService:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=settings.llm_timeout)
        self._gate = RequestGate()

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings.lmstudio_api_key}"} if settings.lmstudio_api_key else {}

    async def models(self) -> list[dict[str, Any]]:
        """Models known to LM Studio with load state (native API, falls back to OpenAI one)."""
        native = re.sub(r"/v1$", "", settings.lmstudio_url) + "/api/v0/models"
        try:
            r = await self._http.get(native, headers=self._headers, timeout=10)
            if r.status_code == 200:
                return [
                    {"id": m["id"], "loaded": m.get("state") == "loaded", "type": m.get("type")}
                    for m in r.json().get("data", [])
                    if m.get("type") != "embeddings"
                ]
            r = await self._http.get(f"{settings.lmstudio_url}/models", headers=self._headers, timeout=10)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise LLMError(t("llm.unavailable_url", url=settings.lmstudio_url, error=e)) from e
        return [
            {"id": m["id"], "loaded": None, "type": None}
            for m in r.json().get("data", [])
            if "embed" not in m["id"].lower()
        ]

    async def current_model(self) -> str:
        chosen = db.get_setting(SettingKey.LLM_MODEL) or settings.lmstudio_model
        if chosen:
            return chosen
        models = await self.models()
        loaded = [m for m in models if m["loaded"]]
        if loaded:
            return loaded[0]["id"]
        if models:
            return models[0]["id"]
        raise LLMError(t("llm.no_models"))

    async def status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "url": settings.lmstudio_url,
            "online": False,
            "models": [],
            "model": None,
            "selected": db.get_setting(SettingKey.LLM_MODEL),
            "env_model": settings.lmstudio_model or None,
            "concurrency": settings.llm_concurrency,
            "fast_filter": fast_filter_enabled(),
            "fast_post_chars": settings.llm_fast_post_chars,
            "error": None,
        }
        try:
            result["models"] = await self.models()
            result["online"] = True
            result["model"] = await self.current_model()
        except LLMError as e:
            result["error"] = str(e)
        return result

    async def chat(self, system: str, user: str, schema: dict | None = None, max_tokens: int | None = None) -> str:
        payload: dict[str, Any] = {
            "model": await self.current_model(),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "stream": False,
        }
        if schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        gate = self._gate
        async with gate.shared():
            running_before, entered = gate.active - 1, gate.entered
            try:
                return await self._complete(payload, schema)
            except LLMContextOverflow:
                if not running_before and gate.active == 1 and gate.entered == entered:
                    raise  # too long even alone: the caller cuts the text
        log.info("context overflow with parallel requests, retrying alone")
        async with self._gate.alone():
            return await self._complete(payload, schema)

    async def _complete(self, payload: dict[str, Any], schema: dict | None) -> str:
        url = f"{settings.lmstudio_url}/chat/completions"
        try:
            r = await self._http.post(url, json=payload, headers=self._headers)
            if r.status_code == 400 and schema and not CONTEXT_OVERFLOW_RE.search(r.text):
                # Model/runtime without structured output support — ask for plain JSON.
                payload.pop("response_format")
                r = await self._http.post(url, json=payload, headers=self._headers)
        except httpx.HTTPError as e:
            raise LLMError(t("llm.unavailable", error=repr(e))) from e
        if r.status_code >= 400:
            error = LLMContextOverflow if CONTEXT_OVERFLOW_RE.search(r.text) else LLMError
            raise error(t("llm.http_error", status=r.status_code, body=r.text[:300]))
        try:
            choice = r.json()["choices"][0]
            content = choice["message"].get("content") or ""
        except (KeyError, IndexError, ValueError) as e:
            raise LLMError(t("llm.bad_response", body=r.text[:300])) from e
        if choice.get("finish_reason") == "length":
            completion = (r.json().get("usage") or {}).get("completion_tokens") or 0
            if completion < payload["max_tokens"]:
                # Cut off before max_tokens: the answer ran out of the model's context window.
                raise LLMContextOverflow(t("llm.parse_failed", error=content[:200]))
            log.warning("LLM answer cut off at max_tokens=%s", payload["max_tokens"])
        return _clean(content)

    async def summarize_preference(self, text: str) -> str:
        rule = await self.chat(_prompts()["preference"], text.strip(), max_tokens=settings.llm_max_tokens)
        rule = rule.strip().strip(QUOTES).strip()
        if not rule:
            raise LLMError(t("llm.empty"))
        return rule

    async def suggest_rule(self, kind: str, text: str, channel_title: str, profile: str | None) -> str:
        p = _prompts()

        async def ask(post: str) -> str:
            user = (
                f"{p['what_to_hide']}: {p['hints'][kind].format(channel=channel_title)}\n"
                f"{_profile_block(profile)}"
                f"{_post_block(post or p['no_text'], channel_title)}"
            )
            return await self.chat(p["suggest"], user)

        rule = (await _shrinking(text, settings.llm_max_post_chars, ask)).strip().strip(QUOTES).strip()
        if not rule:
            raise LLMError(t("llm.empty"))
        return rule

    async def refine_rule(self, rule: str, text: str, channel_title: str) -> str:
        """The rule rewritten to clearly cover a post it failed to catch."""
        p = _prompts()
        refined = await _shrinking(
            text, settings.llm_max_post_chars,
            lambda post: self.chat(p["refine"], f"{p['rule']}: {rule}\n\n{_post_block(post or p['no_text'], channel_title)}"),
        )
        refined = refined.strip().strip(QUOTES).strip()
        if not refined:
            raise LLMError(t("llm.empty"))
        return refined

    async def not_relevant_note(self, text: str, channel_title: str, profile: str | None, reason: str) -> str:
        """A profile line telling the filter that news like this doesn't concern the user."""
        p = _prompts()

        async def ask(post: str) -> str:
            user = (
                f"{_profile_block(profile)}"
                f"{p['filter_reason']}: {reason or '-'}\n\n"
                f"{_post_block(post or p['no_text'], channel_title)}"
            )
            return await self.chat(p["not_relevant"], user)

        note = (await _shrinking(text, settings.llm_max_post_chars, ask)).strip().strip(QUOTES).strip()
        if not note:
            raise LLMError(t("llm.empty"))
        return note

    async def summarize_post(self, text: str, channel_title: str) -> str:
        """Short summary of a post strictly from its own text."""
        summary = await _shrinking(
            text, settings.llm_max_post_chars,
            lambda post: self.chat(_prompts()["summary"], _post_block(post, channel_title)),
        )
        summary = summary.strip().strip(QUOTES).strip()
        if not summary:
            raise LLMError(t("llm.empty"))
        return summary

    async def translate_post(self, text: str) -> str:
        """Full translation of a post into the UI language."""
        translation = await _shrinking(
            text, settings.llm_max_post_chars,
            # The bare text: with the "post (channel …)" header the model translates the header too.
            lambda post: self.chat(_prompts()["translate"], post),
        )
        translation = translation.strip().strip(QUOTES).strip()
        if not translation:
            raise LLMError(t("llm.empty"))
        return translation

    async def merge_rules(self, rules: list[dict]) -> list[dict]:
        """Groups of overlapping rules with one merged rule for each: [{"rule_ids": [..], "rule": "..", "note": ".."}].

        Ids the LLM invented, repeated ids and groups of fewer than two rules are dropped.
        """
        rules_text = "\n".join(f"[{rule['id']}] {rule['rule']}" for rule in rules)
        raw = await self.chat(_prompts()["merge"], rules_text, MERGE_SCHEMA, max_tokens=MERGE_MAX_TOKENS)
        match = JSON_RE.search(raw)
        try:
            groups = json.loads(match.group(0))["groups"] if match else None
        except (ValueError, KeyError, TypeError):
            groups = None
        if not isinstance(groups, list):
            raise LLMError(t("llm.parse_failed", error=raw[:200]))

        known = {rule["id"] for rule in rules}
        used: set[int] = set()
        result = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            ids = [i for i in dict.fromkeys(group.get("rule_ids") or []) if i in known and i not in used]
            text = str(group.get("rule") or "").strip().strip(QUOTES).strip()
            if len(ids) < 2 or not text:
                continue
            used.update(ids)
            result.append({"rule_ids": ids, "rule": text, "note": str(group.get("note") or "").strip()})
        return result

    async def similar_rule(self, new_rule: str, rules: list[dict]) -> tuple[int, str] | None:
        """(id, extended text) of an existing rule on the same topic as `new_rule`, or None."""
        if not rules:
            return None
        rules_text = "\n".join(f"[{rule['id']}] {rule['rule']}" for rule in rules)
        p = _prompts()
        user = f"{p['rules']}:\n{rules_text}\n\n{p['new_rule']}: {new_rule}"
        raw = await self.chat(p["similar"], user, SIMILAR_SCHEMA)
        match = JSON_RE.search(raw)
        try:
            data = json.loads(match.group(0)) if match else {}
            rule_id, text = int(data.get("rule_id") or 0), str(data.get("rule") or "")
        except (ValueError, TypeError, AttributeError):
            raise LLMError(t("llm.parse_failed", error=raw[:200]))
        text = text.strip().strip(QUOTES).strip()
        if rule_id not in {rule["id"] for rule in rules} or not text:
            return None
        return rule_id, text

    async def same_news(self, first: str, first_channel: str, second: str, second_channel: str) -> bool:
        """Is the second post about the same event as the first one (reworded, translated, with more details)?"""
        async def ask(limit: int) -> str:
            user = (
                f"POST 1 (channel “{first_channel}”):\n\"\"\"\n{first[:limit]}\n\"\"\"\n\n"
                f"POST 2 (channel “{second_channel}”):\n\"\"\"\n{second[:limit]}\n\"\"\""
            )
            return await self.chat(DUPLICATE_SYSTEM, user, DUPLICATE_SCHEMA, max_tokens=settings.llm_max_tokens)

        longest = first if len(first) >= len(second) else second
        raw = await _shrinking(longest, DUPLICATE_MAX_CHARS, lambda post: ask(len(post)))
        same_event = SAME_EVENT_RE.search(raw)
        if not same_event:
            raise LLMError(t("llm.parse_failed", error=raw[:200]))
        return same_event.group(1).lower() == "true"

    async def combine_news(self, posts: list[tuple[str, str]]) -> str:
        """One short news text from copies of the same news: [(text, channel title)], every fact kept."""
        p = _prompts()
        per_post = max(MIN_POST_CHARS, settings.llm_max_post_chars // max(1, len(posts)))
        longest = max((text for text, _ in posts), key=len, default="")

        async def ask(cut: str) -> str:
            limit = len(cut)
            user = "\n\n".join(
                f"{p['source_post'].format(n=n, channel=channel)}:\n\"\"\"\n{text[:limit]}\n\"\"\""
                for n, (text, channel) in enumerate(posts, 1)
            )
            return await self.chat(p["combine"], user)

        text = (await _shrinking(longest, per_post, ask)).strip().strip(QUOTES).strip()
        if not text:
            raise LLMError(t("llm.empty"))
        return text

    async def highlights(self, items: list[dict], profile: str | None, limit: int) -> list[dict]:
        """The most important of the feed's news: [{"id", "title"}], most important first.

        `items` have `id`, `channel` and `text`. The LLM sorts every news into a category; only
        HIGHLIGHTS_KEPT_CATEGORIES of at least HIGHLIGHTS_MIN_IMPORTANCE are kept, most important first.
        Ids the LLM invented, repeats and empty titles are dropped.
        """
        p = _prompts()
        known = {item["id"] for item in items}
        chars = settings.highlights_item_chars
        while True:
            news = "\n\n".join(
                f"{p['news_entry'].format(id=item['id'], channel=item['channel'])}:\n\"\"\"\n{item['text'][:chars]}\n\"\"\""
                for item in items
            )
            user = f"{_profile_block(profile)}{p['news_list']}:\n{news}"
            try:
                tokens = max(settings.llm_max_tokens, HIGHLIGHTS_TOKENS_PER_ITEM * len(items))
                raw = await self.chat(p["highlights"], user, HIGHLIGHTS_SCHEMA, max_tokens=tokens)
                break
            except LLMContextOverflow:
                if chars <= HIGHLIGHTS_MIN_ITEM_CHARS:
                    raise
                chars = max(HIGHLIGHTS_MIN_ITEM_CHARS, chars // 2)
                log.info("context overflow, highlights retried with %s chars per news", chars)
        match = JSON_RE.search(raw)
        try:
            answer = json.loads(match.group(0) if match else raw)
            picked = answer["items"]
        except (ValueError, TypeError, KeyError) as e:
            raise LLMError(t("llm.parse_failed", error=raw[:200])) from e
        result: list[dict] = []
        for entry in picked if isinstance(picked, list) else []:
            try:
                item_id = int(entry["id"])
                category = str(entry["category"])
                importance = int(entry["importance"])
                title = str(entry["title"]).strip().strip(QUOTES).strip()
            except (ValueError, TypeError, KeyError):
                continue
            if category not in HIGHLIGHTS_KEPT_CATEGORIES or importance < HIGHLIGHTS_MIN_IMPORTANCE:
                continue
            if item_id in known and title and all(r["id"] != item_id for r in result):
                result.append({"id": item_id, "title": title, "importance": importance})
        # Stable: equally important news keep the LLM's order.
        result.sort(key=lambda r: -r.pop("importance"))
        return result[:limit]

    async def weekly_notes(self, entries: list[str], profile: str | None = None) -> str:
        """Significant events of a part of the period's news, as "• " lines; empty when there are none.

        A part that does not fit into the model context is split in two; a single news is cut.
        """
        p = _prompts()
        try:
            notes = await self.chat(p["weekly_map"], _profile_block(profile) + "\n\n".join(entries))
        except LLMContextOverflow:
            if len(entries) == 1:
                if len(entries[0]) <= MIN_POST_CHARS:
                    raise
                return await self.weekly_notes([entries[0][:len(entries[0]) // 2]], profile)
            middle = len(entries) // 2
            log.info("context overflow, weekly part of %s news split in two", len(entries))
            first = await self.weekly_notes(entries[:middle], profile)
            second = await self.weekly_notes(entries[middle:], profile)
            return "\n".join(part for part in (first, second) if part)
        notes = notes.strip()
        return "" if notes in WEEKLY_NOTHING else notes

    async def weekly_shifts(self, notes: str, profile: str | None = None) -> dict:
        """{"shifts": [{"title", "summary", "facts", "fact_refs", "week", "month", "year", "personal", "actions"}],
        "noise"} from the period's notes. `fact_refs[i]`: the numbers (#N) of the news of `facts[i]`."""
        p = _prompts()
        user = f"{_profile_block(profile)}{p['weekly_notes']}:\n{notes}"
        raw = await self.chat(p["weekly"], user, WEEKLY_SCHEMA, max_tokens=WEEKLY_MAX_TOKENS)
        match = JSON_RE.search(raw)
        try:
            answer = json.loads(match.group(0) if match else raw)
            shifts = answer["shifts"]
        except (ValueError, TypeError, KeyError) as e:
            raise LLMError(t("llm.parse_failed", error=raw[:200])) from e
        result = []
        for shift in shifts if isinstance(shifts, list) else []:
            if not isinstance(shift, dict):
                continue
            entry = {field: str(shift.get(field) or "").strip().strip(QUOTES).strip() for field in WEEKLY_SHIFT_FIELDS}
            for field in WEEKLY_LIST_FIELDS:
                lines = shift.get(field)
                entry[field] = [
                    line for line in (str(x).strip().strip(QUOTES).strip() for x in (lines if isinstance(lines, list) else []))
                    if line
                ][:WEEKLY_MAX_LIST]
            entry["facts"], entry["fact_refs"] = _weekly_facts(shift.get("facts"))
            if entry["title"]:
                result.append(entry)
        if not result:
            raise LLMError(t("llm.parse_failed", error=raw[:200]))
        return {"shifts": result, "noise": str(answer.get("noise") or "").strip()}

    async def chat_topics(self, chat_title: str, lines: list[str]) -> list[dict]:
        """Topics of a piece of a group chat: [{"title", "summary", "kind", "messages", "key"}].

        A piece that does not fit into the model context is split in two; a single message is given up.
        """
        p = _prompts()
        user = f"{p['chat_part'].format(chat=chat_title)}:\n" + "\n".join(lines)
        try:
            raw = await self.chat(p["chat_map"], user, CHAT_MAP_SCHEMA, max_tokens=settings.chat_max_tokens)
        except LLMContextOverflow:
            if len(lines) == 1:
                raise
            middle = len(lines) // 2
            log.info("context overflow, chat piece of %s messages split in two", len(lines))
            return (await self.chat_topics(chat_title, lines[:middle])) + (await self.chat_topics(chat_title, lines[middle:]))
        match = JSON_RE.search(raw)
        try:
            topics = json.loads(match.group(0) if match else raw)["topics"]
        except (ValueError, TypeError, KeyError) as e:
            raise LLMError(t("llm.parse_failed", error=raw[:200])) from e
        result = []
        for topic in topics if isinstance(topics, list) else []:
            if not isinstance(topic, dict):
                continue
            title = str(topic.get("title") or "").strip().strip(QUOTES).strip()
            if not title:
                continue
            messages = topic.get("messages")
            result.append({
                "title": title,
                "summary": str(topic.get("summary") or "").strip(),
                "kind": topic.get("kind") if topic.get("kind") in CHAT_KINDS else CHAT_KINDS[0],
                "messages": [n for n in (messages if isinstance(messages, list) else []) if isinstance(n, int)],
                "key": topic.get("key") if isinstance(topic.get("key"), int) else None,
            })
        return result

    async def chat_summary(self, entries: list[str], previous: list[str], profile: str | None = None) -> dict:
        """{"topics": [{"title", "summary", "kind", "importance", "novelty", "why", "sources"}], "mood"}
        from the topics of all chats ("[T1] …" entries). Context overflow is left to the caller."""
        p = _prompts()
        user = _profile_block(profile)
        if previous:
            user += f"{p['chat_previous']}:\n" + "\n".join(f"• {title}" for title in previous) + "\n\n"
        user += f"{p['chat_topics']}:\n" + "\n".join(entries)
        raw = await self.chat(p["chat_reduce"], user, CHAT_REDUCE_SCHEMA, max_tokens=settings.chat_max_tokens)
        match = JSON_RE.search(raw)
        try:
            answer = json.loads(match.group(0) if match else raw)
            topics = answer["topics"]
        except (ValueError, TypeError, KeyError) as e:
            raise LLMError(t("llm.parse_failed", error=raw[:200])) from e
        low, high = CHAT_IMPORTANCE
        result = []
        for topic in topics if isinstance(topics, list) else []:
            if not isinstance(topic, dict):
                continue
            title = str(topic.get("title") or "").strip().strip(QUOTES).strip()
            if not title:
                continue
            importance = topic.get("importance")
            sources = topic.get("sources")
            result.append({
                "title": title,
                "summary": str(topic.get("summary") or "").strip(),
                "kind": topic.get("kind") if topic.get("kind") in CHAT_KINDS else CHAT_KINDS[0],
                "importance": min(high, max(low, importance)) if isinstance(importance, int) else low,
                "novelty": topic.get("novelty") if topic.get("novelty") in CHAT_NOVELTY else CHAT_NOVELTY[0],
                "why": str(topic.get("why") or "").strip(),
                "sources": [n for n in (sources if isinstance(sources, list) else []) if isinstance(n, int)],
            })
        return {"topics": result, "mood": str(answer.get("mood") or "").strip()}

    async def analyze_outages(
        self, utility: str, profile: str, group: str | None, now: str, posts: list[dict],
        schedule: str | None = None,
    ) -> tuple[dict, list[dict]]:
        """Power or water state at the user's address from outage channel posts.

        `posts` go newest first with `channel`, `time` and `text`; as many as fit go to the model,
        numbered from oldest to newest. Returns the answer and the posts that were sent (with `n`).
        """
        p = _prompts()
        budget = settings.outage_max_chars
        while True:
            chosen: list[dict] = []
            used = 0
            for post in posts:
                if chosen and used + len(post["text"]) > budget:
                    break
                chosen.append({**post, "text": post["text"][:budget]})
                used += len(post["text"])
            chosen = [{**post, "n": n} for n, post in enumerate(reversed(chosen), 1)]
            blocks = "\n\n".join(
                f"{p['outage_post'].format(n=post['n'], time=post['time'], channel=post['channel'])}:\n"
                f"\"\"\"\n{post['text']}\n\"\"\""
                for post in chosen
            )
            user = (
                f"{_profile_block(profile)}"
                + (f"{p['user_group']}: {group}\n\n" if group else "")
                + (f"{p['group_schedule']}:\n{schedule}\n\n" if schedule else "")
                + f"{p['now']}: {now}\n\n{p['outage_posts']}:\n{blocks}"
            )
            try:
                raw = await self.chat(p[f"outage_{utility}"], user, OUTAGE_SCHEMA, settings.outage_max_tokens)
            except LLMContextOverflow:
                if budget <= OUTAGE_MIN_CHARS or len(chosen) <= 1 and used <= OUTAGE_MIN_CHARS:
                    raise
                budget = max(OUTAGE_MIN_CHARS, budget // 2)
                log.info("context overflow, outage analysis retried with %s chars of posts", budget)
                continue
            match = JSON_RE.search(raw)
            try:
                answer = json.loads(match.group(0) if match else raw)
            except ValueError as e:
                raise LLMError(t("llm.parse_failed", error=e)) from e
            if not isinstance(answer, dict):
                raise LLMError(t("llm.parse_failed", error=raw[:200]))
            return answer, chosen

    async def decide(self, text: str, channel_title: str, rules: list[dict], profile: str | None) -> Verdict:
        """Ask which rules match the item and how personally relevant it is.

        `rules` are rows with `id` and `rule`; the LLM refers to them by id.
        """
        rules_text = "\n".join(f"[{rule['id']}] {rule['rule']}" for rule in rules)
        p = _prompts()
        fast = fast_filter_enabled()
        max_chars = settings.llm_fast_post_chars if fast else settings.llm_max_post_chars

        async def ask(post: str) -> str:
            user = (
                f"{p['rules']}:\n{rules_text}\n\n"
                f"{_profile_block(profile)}"
                f"{_post_block(post, channel_title)}"
            )
            if fast:
                return await self.chat(p["decision_fast"], user, DECISION_FAST_SCHEMA)
            return await self.chat(p["decision"], user, DECISION_SCHEMA)

        raw = await _shrinking(text, max_chars, ask)
        try:
            return ground_relevance(parse_verdict(raw), text, profile)
        except VerdictError as e:
            raise LLMError(t("llm.parse_failed", error=e)) from e


async def _shrinking(text: str, limit: int, ask: Callable[[str], Awaitable[T]]) -> T:
    """ask(text[:limit]), halving the text while it does not fit into the model context."""
    limit = min(limit, len(text))
    while True:
        try:
            return await ask(text[:limit])
        except LLMContextOverflow:
            if limit <= MIN_POST_CHARS:
                raise
            limit = max(MIN_POST_CHARS, limit // 2)
            log.info("context overflow, retrying with the post cut to %s chars", limit)


def _profile_block(profile: str | None) -> str:
    profile = (profile or "").strip()
    return f"{_prompts()['about_user']}:\n{profile}\n\n" if profile else ""


def _post_block(text: str, channel_title: str) -> str:
    title = _prompts()["post"].format(channel=channel_title)
    return f"{title}:\n\"\"\"\n{text}\n\"\"\""


def _weekly_facts(facts: Any) -> tuple[list[str], list[list[int]]]:
    """Facts of a shift as texts and the news numbers of each; a plain string is a fact with no numbers."""
    texts: list[str] = []
    refs: list[list[int]] = []
    for fact in facts if isinstance(facts, list) else []:
        raw_refs = fact.get("news") if isinstance(fact, dict) else None
        text = str((fact.get("text") if isinstance(fact, dict) else fact) or "").strip().strip(QUOTES).strip()
        if not text:
            continue
        numbers: list[int] = []
        for ref in raw_refs if isinstance(raw_refs, list) else []:
            match = WEEKLY_REF_RE.search(str(ref))  # "#12" or 12
            if match and int(match.group(0)) not in numbers:
                numbers.append(int(match.group(0)))
        texts.append(text)
        refs.append(numbers[:WEEKLY_MAX_LIST])
        if len(texts) == WEEKLY_MAX_LIST:
            break
    return texts, refs
