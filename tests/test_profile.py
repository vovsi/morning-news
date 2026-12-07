""""About me" questionnaire: answers cleaned, saved and added to what the AI is told about the user."""
from app import db, profile
from app.db import SettingKey
from app.i18n import Lang, set_lang


def test_unknown_questions_and_options_dropped():
    cleaned = profile.clean_answers({
        "transport": {"options": ["moto", "spaceship", "car"], "text": "  Toyota  "},
        "nonsense": {"options": [], "text": "x"},
        "pets": {"options": [], "text": " "},
        "home": "flat",
    })
    assert cleaned == {"transport": {"options": ["car", "moto"], "text": "Toyota"}}


def test_profile_joins_free_text_and_answers_in_ui_language():
    db.connect()
    db.set_setting(SettingKey.PROFILE, "Живу на Оболони")
    profile.save_answers({"transport": {"options": ["car"], "text": "Toyota"}, "pets": {"options": ["cat"]}})
    set_lang(Lang.RU)
    assert profile.user_profile() == "Живу на Оболони\nТранспорт: Автомобиль; Toyota\nЖивотные: Кошка"
    set_lang(Lang.EN)
    assert profile.answers_text() == "Vehicle: Car; Toyota\nPets: Cat"
    profile.save_answers({})
    db.set_setting(SettingKey.PROFILE, None)
    assert profile.user_profile() is None
    db.close()


def test_every_question_has_all_languages():
    for q in profile.QUESTIONS:
        assert set(q["text"]) == set(Lang.ALL)
        assert all(set(labels) == set(Lang.ALL) for _, labels in q["options"])
