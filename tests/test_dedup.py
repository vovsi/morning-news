"""Duplicate detection: reworded, translated and forwarded copies across channels; no false merges."""
import asyncio
from datetime import datetime, timedelta, timezone

from app import dedup

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)

TRUHA_FOOTER = "\n\nТРУХА⚡️Україна | Надіслати новину"
UA247_FOOTER = "\n\nУкраина 24/7"


def fp(text, source, minutes=0, origin="", ignore=frozenset()):
    return dedup.fingerprint(text, source, origin, T0 + timedelta(minutes=minutes), ignore)


def groups(prints, answers=None):
    async def confirm(kept, candidate):
        return (answers or {}).get((kept, candidate), False)
    return asyncio.run(dedup.group_duplicates(prints, confirm))


def test_same_news_reworded_in_other_channel_is_duplicate():
    a = fp("💔 Київ після атаки БпЛА, – місцеві канали. Кличко повідомив, що у Святошинському районі "
           "влучання уламків в 9-поверховий житловий будинок. На рівні 3-4 поверхів загоряння балконів."
           + TRUHA_FOOTER, "truha")
    b = fp("❗️ В Святошинському районі Києва влучання уламків в 9-поверховий житловий будинок, - Кличко. "
           "На рівні 3-4 поверхів сталося загоряння балконів. https://t.me/x" + UA247_FOOTER, "ua247", 5)
    assert dedup.is_duplicate(a, b)
    assert groups([a, b]) == {0: [1]}


def test_footer_words_do_not_merge_posts_of_one_channel():
    texts = [
        "💔 Київ. Центр міста." + TRUHA_FOOTER,
        "Київ. Реалії сьогодення..." + TRUHA_FOOTER,
        "У Києві зупинено рух наземного електротранспорту, – КМДА." + TRUHA_FOOTER,
        "Харків: удар по автовокзалу, є загиблі." + TRUHA_FOOTER,
    ]
    ignore = dedup.boilerplate(texts)
    assert {"труха", "надис"} <= ignore
    prints = [fp(text, "truha", i, ignore=ignore) for i, text in enumerate(texts)]
    assert groups(prints) == {0: [], 1: [], 2: [], 3: []}


def test_long_roundup_is_not_a_duplicate_of_short_news():
    short = fp("Біля посольства Німеччини в Києві впав російський дрон, пошкоджені автівки.", "a")
    roundup = fp("Біля посольства Німеччини в Києві впав російський дрон, пошкоджені автівки. "
                 + "Інші новини дня: " + " ".join(f"подія{i} сталася в місті{i} вранці" for i in range(20)), "b", 10)
    assert not dedup.is_duplicate(short, roundup)


def test_forward_of_the_same_message_is_duplicate_whatever_the_text():
    original = fp("Оригінальний текст новини про відключення світла", "a", origin="100/5")
    forward = fp("Зовсім інший підпис до пересланого посту", "b", 3, origin="100/5")
    assert groups([original, forward]) == {0: [1]}


def test_translated_copy_is_confirmed_by_llm():
    ua = fp("👀 Білорусь готова здійснювати транзит українського зерна через свою територію, "
            "– речник білоруського МЗС Варанков. Раніше Reuters писали про переговори.", "truha")
    ru = fp("❗️ Беларусь готова осуществлять транзит украинского зерна через свою территорию, "
            "- спикер беларусского МИД Варанков." + UA247_FOOTER, "ua247", 20)
    assert not dedup.is_duplicate(ua, ru)
    assert dedup.is_candidate(ua, ru)
    assert groups([ua, ru], answers={(0, 1): True}) == {0: [1]}
    assert groups([ua, ru], answers={(0, 1): False}) == {0: [], 1: []}


def test_candidates_need_same_time_and_other_channel():
    a = fp("Удар по автовокзалу у Харкові, шість загиблих, – мер Терехов.", "a")
    later = fp("Удар по автовокзалу у Харкові, шість загиблих, – мер Терехов.", "b", 60 * 13)
    same_channel = fp("Харків: удар по автовокзалу, кількість загиблих зросла, – мер Терехов.", "a", 5)
    assert not dedup.is_candidate(a, same_channel)
    assert dedup.is_duplicate(a, later)  # identical text is a copy whenever it was posted
    assert not dedup.is_candidate(a, fp("Удар по автовокзалу у Харкові, мер Терехов про наслідки.", "b", 60 * 13))


def test_unrelated_posts_are_never_asked():
    asked = []

    async def confirm(kept, candidate):
        asked.append((kept, candidate))
        return True

    prints = [
        fp("У Києві та області запровадили екстрені відключення електроенергії, - Укренерго.", "a"),
        fp("Легендарний костюм Зеленського виставили в лондонському музеї Черчилля.", "b", 5),
    ]
    assert asyncio.run(dedup.group_duplicates(prints, confirm)) == {0: [], 1: []}
    assert asked == []


def test_ukrainian_and_russian_letters_are_folded():
    assert dedup.stems("Київ, Білорусь, їжак") == dedup.stems("Киив, Билорусь, ижак")


def test_fullest_copy_is_kept():
    short = fp("Біля посольства Німеччини в Києві впав російський дрон.", "a")
    full = fp("Біля посольства Німеччини в Києві впав російський дрон: пошкоджені автівки з дипломатичними "
              "номерами, постраждалих немає.", "b", 5)
    assert dedup.is_duplicate(short, full)
    assert groups([short, full]) == {1: [0]}
