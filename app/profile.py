"""What the AI knows about the user: the answers of the "About me" questionnaire.

The questionnaire asks about life circumstances that make news relevant (home, family, work, transport,
money…). Answers are kept as option ids plus free text, so they read right in any UI language.
"""
import json
from typing import Any

from . import db
from .db import SettingKey
from .i18n import Lang, get_lang

# Free text of one answer is cut to this many characters.
ANSWER_MAX_CHARS = 2000
# "Doesn't concern me" notes from the feed are added to the answer of this question.
NOTES_QUESTION = "dislikes"
# The question whose answer is the user's address (outages).
ADDRESS_QUESTION = "city"

# Answers that tell what is interesting before the user has marked any news (learning filter systems).
INTEREST_QUESTIONS = ("interests", "tech", "work", "city")

# id, texts per language: (label for the AI, question, hint), options: (id, {lang: label}).
QUESTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "city",
        "text": {
            Lang.RU: ("Город и район", "В каком городе и районе вы живёте?", "Например: Киев, Оболонь, рядом с метро «Минская»"),
            Lang.EN: ("City and district", "Which city and district do you live in?", "E.g.: Kyiv, Obolon, near Minska metro"),
        },
        "options": (),
    },
    {
        "id": "home",
        "text": {
            Lang.RU: ("Жильё", "Где и с кем вы живёте?", "Например: снимаю квартиру на 16-м этаже вместе с женой"),
            Lang.EN: ("Home", "Where and with whom do you live?", "E.g.: I rent a flat on the 16th floor with my wife"),
        },
        "options": (
            ("flat", {Lang.RU: "В квартире", Lang.EN: "In a flat"}),
            ("house", {Lang.RU: "В частном доме", Lang.EN: "In a house"}),
            ("rent", {Lang.RU: "Снимаю жильё", Lang.EN: "Renting"}),
            ("own", {Lang.RU: "Своё жильё", Lang.EN: "Own home"}),
            ("alone", {Lang.RU: "Один / одна", Lang.EN: "Alone"}),
            ("partner", {Lang.RU: "С партнёром", Lang.EN: "With a partner"}),
            ("kids", {Lang.RU: "С детьми", Lang.EN: "With children"}),
            ("parents", {Lang.RU: "С родителями", Lang.EN: "With parents"}),
        ),
    },
    {
        "id": "family",
        "text": {
            Lang.RU: ("Близкие", "Есть ли у вас дети, пожилые родители или другие близкие, о которых вы заботитесь?",
                      "Например: сын 8 лет учится в школе; мама живёт в Житомире"),
            Lang.EN: ("Family", "Do you have children, elderly parents or other relatives you take care of?",
                      "E.g.: my son is 8 and goes to school; my mother lives in Zhytomyr"),
        },
        "options": (
            ("toddlers", {Lang.RU: "Дети до школы", Lang.EN: "Pre-school children"}),
            ("pupils", {Lang.RU: "Школьники", Lang.EN: "School children"}),
            ("students", {Lang.RU: "Студенты", Lang.EN: "Students"}),
            ("elderly", {Lang.RU: "Пожилые родители", Lang.EN: "Elderly parents"}),
            ("none", {Lang.RU: "Нет", Lang.EN: "No"}),
        ),
    },
    {
        "id": "work",
        "text": {
            Lang.RU: ("Работа", "Чем вы занимаетесь и как работаете?", "Например: бэкенд-разработчик в продуктовой компании"),
            Lang.EN: ("Work", "What do you do and how do you work?", "E.g.: a backend developer at a product company"),
        },
        "options": (
            ("employee", {Lang.RU: "Наёмный сотрудник", Lang.EN: "Employee"}),
            ("self", {Lang.RU: "ФЛП / ИП, фриланс", Lang.EN: "Self-employed, freelance"}),
            ("business", {Lang.RU: "Свой бизнес", Lang.EN: "Own business"}),
            ("office", {Lang.RU: "В офисе", Lang.EN: "In the office"}),
            ("remote", {Lang.RU: "Удалённо", Lang.EN: "Remote"}),
            ("foreign", {Lang.RU: "На иностранную компанию", Lang.EN: "For a foreign company"}),
            ("study", {Lang.RU: "Учусь", Lang.EN: "Studying"}),
            ("retired", {Lang.RU: "На пенсии", Lang.EN: "Retired"}),
        ),
    },
    {
        "id": "tech",
        "text": {
            Lang.RU: ("Технологии", "С какими технологиями и инструментами вы работаете?",
                      "Например: PHP, Python, MySQL, Docker, AWS, локальные LLM"),
            Lang.EN: ("Technologies", "Which technologies and tools do you work with?",
                      "E.g.: PHP, Python, MySQL, Docker, AWS, local LLMs"),
        },
        "options": (),
    },
    {
        "id": "transport",
        "text": {
            Lang.RU: ("Транспорт", "У вас есть транспортное средство? Если да, то какое?", "Например: Toyota RAV4, бензин"),
            Lang.EN: ("Vehicle", "Do you have a vehicle? If so, which one?", "E.g.: Toyota RAV4, petrol"),
        },
        "options": (
            ("none", {Lang.RU: "Нет", Lang.EN: "No"}),
            ("car", {Lang.RU: "Автомобиль", Lang.EN: "Car"}),
            ("ev", {Lang.RU: "Электромобиль", Lang.EN: "Electric car"}),
            ("moto", {Lang.RU: "Мотоцикл", Lang.EN: "Motorbike"}),
            ("bike", {Lang.RU: "Велосипед / самокат", Lang.EN: "Bike / scooter"}),
        ),
    },
    {
        "id": "commute",
        "text": {
            Lang.RU: ("Передвижение", "Как вы обычно передвигаетесь по городу?", "Например: на работу на метро, по выходным на машине"),
            Lang.EN: ("Getting around", "How do you usually get around the city?", "E.g.: metro to work, car at weekends"),
        },
        "options": (
            ("metro", {Lang.RU: "Метро", Lang.EN: "Metro"}),
            ("bus", {Lang.RU: "Наземный транспорт", Lang.EN: "Buses, trams"}),
            ("car", {Lang.RU: "Своя машина", Lang.EN: "Own car"}),
            ("taxi", {Lang.RU: "Такси", Lang.EN: "Taxi"}),
            ("walk", {Lang.RU: "Пешком", Lang.EN: "On foot"}),
            ("bike", {Lang.RU: "Велосипед / самокат", Lang.EN: "Bike / scooter"}),
        ),
    },
    {
        "id": "utilities",
        "text": {
            Lang.RU: ("Свет, вода, тепло", "Как у вас устроены свет, вода и отопление и чем вы спасаетесь при отключениях?",
                      "Например: электроплита, без газа; есть зарядная станция на 1 кВт·ч"),
            Lang.EN: ("Power, water, heating", "How are your power, water and heating set up, and what helps you during outages?",
                      "E.g.: electric stove, no gas; a 1 kWh power station"),
        },
        "options": (
            ("central", {Lang.RU: "Центральное отопление", Lang.EN: "Central heating"}),
            ("own_heating", {Lang.RU: "Свой котёл", Lang.EN: "Own boiler"}),
            ("gas", {Lang.RU: "Газовая плита", Lang.EN: "Gas stove"}),
            ("electric", {Lang.RU: "Электроплита", Lang.EN: "Electric stove"}),
            ("station", {Lang.RU: "Зарядная станция", Lang.EN: "Power station"}),
            ("generator", {Lang.RU: "Генератор", Lang.EN: "Generator"}),
            ("solar", {Lang.RU: "Солнечные панели", Lang.EN: "Solar panels"}),
        ),
    },
    {
        "id": "money",
        "text": {
            Lang.RU: ("Деньги", "Как вы получаете, храните и тратите деньги?",
                      "Например: зарплата в долларах, плачу ипотеку, коплю на депозите"),
            Lang.EN: ("Money", "How do you earn, keep and spend money?",
                      "E.g.: paid in dollars, paying a mortgage, saving on a deposit"),
        },
        "options": (
            ("fx_salary", {Lang.RU: "Доход в валюте", Lang.EN: "Income in foreign currency"}),
            ("deposit", {Lang.RU: "Депозиты", Lang.EN: "Deposits"}),
            ("fx", {Lang.RU: "Сбережения в валюте", Lang.EN: "Savings in foreign currency"}),
            ("stocks", {Lang.RU: "Акции, облигации", Lang.EN: "Stocks, bonds"}),
            ("crypto", {Lang.RU: "Криптовалюта", Lang.EN: "Crypto"}),
            ("loan", {Lang.RU: "Кредит / ипотека", Lang.EN: "Loan / mortgage"}),
            ("abroad", {Lang.RU: "Счета за границей", Lang.EN: "Accounts abroad"}),
        ),
    },
    {
        "id": "pets",
        "text": {
            Lang.RU: ("Животные", "Есть ли у вас домашние животные?", "Например: собака, гуляем в парке у дома"),
            Lang.EN: ("Pets", "Do you have pets?", "E.g.: a dog, we walk in the park nearby"),
        },
        "options": (
            ("none", {Lang.RU: "Нет", Lang.EN: "No"}),
            ("dog", {Lang.RU: "Собака", Lang.EN: "Dog"}),
            ("cat", {Lang.RU: "Кошка", Lang.EN: "Cat"}),
            ("other", {Lang.RU: "Другие", Lang.EN: "Other"}),
        ),
    },
    {
        "id": "health",
        "text": {
            Lang.RU: ("Здоровье", "Нужны ли вам или близким постоянные лекарства, лечение или особый уход?",
                      "Можно пропустить. Например: мама принимает инсулин"),
            Lang.EN: ("Health", "Do you or your relatives need regular medicines, treatment or special care?",
                      "You can skip it. E.g.: my mother takes insulin"),
        },
        "options": (
            ("none", {Lang.RU: "Нет", Lang.EN: "No"}),
            ("meds", {Lang.RU: "Постоянные лекарства", Lang.EN: "Regular medicines"}),
            ("treatment", {Lang.RU: "Лечение, врачи", Lang.EN: "Treatment, doctors"}),
            ("care", {Lang.RU: "Особый уход", Lang.EN: "Special care"}),
        ),
    },
    {
        "id": "military",
        "text": {
            Lang.RU: ("Воинский учёт", "Касаются ли вас или близких мобилизация и воинский учёт?",
                      "Можно пропустить. Например: брат служит"),
            Lang.EN: ("Military service", "Do mobilisation and military registration concern you or your relatives?",
                      "You can skip it. E.g.: my brother serves"),
        },
        "options": (
            ("me", {Lang.RU: "Касается меня", Lang.EN: "Concerns me"}),
            ("relatives", {Lang.RU: "Касается близких", Lang.EN: "Concerns my relatives"}),
            ("serving", {Lang.RU: "Близкие служат", Lang.EN: "Relatives serve"}),
            ("no", {Lang.RU: "Не касается", Lang.EN: "Doesn't concern"}),
        ),
    },
    {
        "id": "travel",
        "text": {
            Lang.RU: ("Поездки", "Планируете ли вы поездки или переезд? Есть ли близкие в других городах и странах?",
                      "Например: летом еду в Польшу, сестра живёт в Германии"),
            Lang.EN: ("Travel", "Do you plan trips or a move? Do you have relatives in other cities or countries?",
                      "E.g.: going to Poland in summer, my sister lives in Germany"),
        },
        "options": (
            ("abroad", {Lang.RU: "Езжу за границу", Lang.EN: "Travel abroad"}),
            ("domestic", {Lang.RU: "Езжу по стране", Lang.EN: "Travel in the country"}),
            ("move", {Lang.RU: "Думаю о переезде", Lang.EN: "Thinking of moving"}),
            ("relatives", {Lang.RU: "Близкие в другом месте", Lang.EN: "Relatives elsewhere"}),
        ),
    },
    {
        "id": "interests",
        "text": {
            Lang.RU: ("Интересы", "Какие темы вам интересны помимо работы?", "Например: футбол, космос, электромобили"),
            Lang.EN: ("Interests", "Which topics interest you besides work?", "E.g.: football, space, electric cars"),
        },
        "options": (
            ("science", {Lang.RU: "Наука", Lang.EN: "Science"}),
            ("ai", {Lang.RU: "ИИ", Lang.EN: "AI"}),
            ("economy", {Lang.RU: "Экономика", Lang.EN: "Economy"}),
            ("politics", {Lang.RU: "Политика", Lang.EN: "Politics"}),
            ("sport", {Lang.RU: "Спорт", Lang.EN: "Sport"}),
            ("games", {Lang.RU: "Игры", Lang.EN: "Games"}),
            ("culture", {Lang.RU: "Кино, музыка", Lang.EN: "Films, music"}),
            ("auto", {Lang.RU: "Авто", Lang.EN: "Cars"}),
        ),
    },
    {
        "id": "dislikes",
        "text": {
            Lang.RU: ("Неинтересно", "Какие темы вам точно неинтересны?", "Например: шоу-бизнес, гороскопы, курьёзы"),
            Lang.EN: ("Not interested in", "Which topics don't interest you at all?", "E.g.: show business, horoscopes, curiosities"),
        },
        "options": (
            ("celebs", {Lang.RU: "Шоу-бизнес", Lang.EN: "Show business"}),
            ("crime", {Lang.RU: "Криминал", Lang.EN: "Crime"}),
            ("sport", {Lang.RU: "Спорт", Lang.EN: "Sport"}),
            ("politics", {Lang.RU: "Политика", Lang.EN: "Politics"}),
            ("religion", {Lang.RU: "Религия", Lang.EN: "Religion"}),
        ),
    },
)
_BY_ID = {q["id"]: q for q in QUESTIONS}


def questions() -> list[dict[str, Any]]:
    """The questionnaire in the UI language."""
    lang = get_lang()
    result = []
    for q in QUESTIONS:
        _, question, hint = q["text"][lang]
        result.append({
            "id": q["id"], "question": question, "hint": hint,
            "options": [{"id": oid, "label": labels[lang]} for oid, labels in q["options"]],
        })
    return result


def answers() -> dict[str, dict[str, Any]]:
    """{question id: {"options": [option ids], "text": str}}, only answered questions."""
    try:
        data = json.loads(db.get_setting(SettingKey.QUESTIONNAIRE) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def clean_answers(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Known questions and options only; empty answers dropped."""
    result = {}
    for qid, answer in raw.items():
        question = _BY_ID.get(qid)
        if not question or not isinstance(answer, dict):
            continue
        known = [oid for oid, _ in question["options"]]
        picked = answer.get("options") if isinstance(answer.get("options"), list) else []
        options = [oid for oid in known if oid in picked]
        text = str(answer.get("text") or "").strip()[:ANSWER_MAX_CHARS]
        if options or text:
            result[qid] = {"options": options, "text": text}
    return result


def save_answers(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cleaned = clean_answers(raw)
    db.set_setting(SettingKey.QUESTIONNAIRE, json.dumps(cleaned, ensure_ascii=False) if cleaned else None)
    return cleaned


def answers_text(data: dict[str, dict[str, Any]] | None = None) -> str:
    """Answers as "Label: options; text" lines in the UI language."""
    data = answers() if data is None else data
    lang = get_lang()
    lines = []
    for q in QUESTIONS:
        answer = data.get(q["id"])
        if not answer:
            continue
        labels = dict(q["options"])
        parts = [", ".join(labels[oid][lang] for oid in answer.get("options", []) if oid in labels),
                 answer.get("text", "")]
        value = "; ".join(part for part in parts if part)
        if value:
            lines.append(f"{q['text'][lang][0]}: {value}")
    return "\n".join(lines)


def user_profile() -> str | None:
    """Everything the AI is told about the user: the questionnaire answers."""
    return answers_text() or None


def taste_hints() -> tuple[list[str], list[str]]:
    """(interesting, not interesting) topics from the answers, one short text per topic."""
    data = answers()
    lang = get_lang()

    def topics(qid: str) -> list[str]:
        answer = data.get(qid, {})
        labels = dict(_BY_ID[qid]["options"])
        # Options of "work" ("Remote", "Employee") are not topics.
        options = [labels[oid][lang] for oid in answer.get("options", []) if oid in labels and qid != "work"]
        return options + [line.strip() for line in answer.get("text", "").splitlines() if line.strip()]

    return [topic for qid in INTEREST_QUESTIONS for topic in topics(qid)], topics(NOTES_QUESTION)


def address() -> str:
    return answers().get(ADDRESS_QUESTION, {}).get("text", "")


def _set_notes(text: str) -> None:
    data = answers()
    data[NOTES_QUESTION] = {"options": data.get(NOTES_QUESTION, {}).get("options", []), "text": text}
    save_answers(data)


def add_note(note: str) -> str:
    """Add a "doesn't concern me" line to the answers; returns the answer's text before it (for undo)."""
    previous = answers().get(NOTES_QUESTION, {}).get("text", "")
    _set_notes(f"{previous.rstrip()}\n{note}".strip())
    return previous


def restore_notes(previous: str) -> None:
    _set_notes(previous.strip())
