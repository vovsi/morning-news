"""Server-side translations follow the request language and fall back to English."""
from app.i18n import Lang, MESSAGES, get_lang, set_lang, t


def test_unknown_language_falls_back_to_default():
    assert set_lang("de") == Lang.DEFAULT
    assert set_lang(None) == Lang.DEFAULT
    assert get_lang() == Lang.EN


def test_translates_with_params():
    set_lang(Lang.RU)
    assert t("api.channel_exists", title="X") == "Канал «X» уже добавлен"
    set_lang(Lang.EN)
    assert t("api.channel_exists", title="X") == "Channel “X” is already added"


def test_every_message_has_all_languages():
    missing = [key for key, texts in MESSAGES.items() if set(texts) != set(Lang.ALL)]
    assert missing == []
