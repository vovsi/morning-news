"""Outages page: outage intervals from the AI answer and the current state worked out from them."""
import json
from datetime import datetime, timedelta

from app import outages
from app.config import settings
from app.db import Utility
from app.outages import (
    OPEN_OUTAGE_MAX, IntervalWhen, OutageState, current_state, group_notices, group_number, merge_schedule, parse_intervals,
    parse_local, parse_schedules, provider_of, resolve_unaddressed, schedule_ranges, strip_footers, utility_view,
)

TZ = settings.timezone


def at(hour: int, minute: int = 0, day: int = 4) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def outage(start: str, end: str = "", scope: str = "group", kind: str = "schedule", post: int = 1) -> dict:
    return {"start": start, "end": end, "scope": scope, "kind": kind, "note": "", "post": post}


def test_midnight_24_is_next_day():
    assert parse_local("2026-12-04 24:00") == at(0, day=5)


def test_bad_time_is_skipped():
    assert parse_intervals([outage("завтра утром"), outage("2026-12-04 13:00", "2026-12-04 19:30")]) == \
        parse_intervals([outage("2026-12-04 13:00", "2026-12-04 19:30")])


def test_end_before_start_moves_to_next_day():
    [interval] = parse_intervals([outage("2026-12-04 22:00", "2026-12-04 00:00")])
    assert interval.end == at(0, day=5)


def test_same_outage_from_several_posts_comes_once():
    intervals = parse_intervals([outage("2026-12-04 08:00", post=1), outage("2026-12-04 08:00", post=2)])
    assert [i.post for i in intervals] == [1]


def test_ongoing_outage_confirmed_again_is_kept_once():
    intervals = parse_intervals([
        outage("2026-12-04 01:00", scope="city", kind="emergency"),
        outage("2026-12-04 09:35", scope="city", kind="emergency", post=2),
    ])
    assert [(i.start, i.post) for i in intervals] == [(at(9, 35), 2)]


def test_same_outage_for_house_and_group_comes_once_as_house():
    intervals = parse_intervals([
        outage("2026-12-04 09:34", scope="address", kind="emergency", post=8),
        outage("2026-12-04 09:34", scope="group", kind="emergency", post=17),
    ])
    assert [(i.scope, i.post) for i in intervals] == [("address", 8)]


def test_off_now_with_expected_on():
    intervals = parse_intervals([outage("2026-12-04 06:00", "2026-12-04 10:30")])
    state = current_state(intervals, at(8))
    assert state["state"] == OutageState.OFF
    assert state["expected_on"] == at(10, 30).isoformat()


def test_back_to_back_outages_are_one():
    intervals = parse_intervals([
        outage("2026-12-04 06:00", "2026-12-04 10:30"),
        outage("2026-12-04 10:30", "2026-12-04 13:00", scope="city", kind="emergency", post=2),
    ])
    assert current_state(intervals, at(8))["expected_on"] == at(13).isoformat()


def test_most_specific_scope_is_the_cause():
    intervals = parse_intervals([
        outage("2026-12-04 06:00", "2026-12-04 11:00", scope="city", kind="emergency"),
        outage("2026-12-04 07:00", "2026-12-04 09:00", scope="address", kind="emergency", post=2),
    ])
    assert current_state(intervals, at(8))["scope"] == "address"


def test_on_now_with_next_outage():
    intervals = parse_intervals([
        outage("2026-12-04 06:00", "2026-12-04 10:30"),
        outage("2026-12-04 13:00", "2026-12-04 16:30"),
    ])
    state = current_state(intervals, at(11))
    assert state["state"] == OutageState.ON
    assert state["next_off"] == at(13).isoformat()
    assert state["next_on"] == at(16, 30).isoformat()


def test_open_outage_has_unknown_end_and_expires():
    intervals = parse_intervals([outage("2026-12-04 06:00", scope="district", kind="emergency")])
    state = current_state(intervals, at(8))
    assert state["state"] == OutageState.OFF
    assert state["expected_on"] is None
    assert current_state(intervals, at(6) + OPEN_OUTAGE_MAX[Utility.POWER] + timedelta(minutes=1))["state"] == OutageState.ON


def test_open_outage_goes_on_while_posts_confirm_it():
    confirmed = {**outage("2026-12-04 06:00", scope="city", kind="emergency"), "confirmed": "2026-12-04 16:00"}
    intervals = parse_intervals([confirmed])
    assert current_state(intervals, at(6) + OPEN_OUTAGE_MAX[Utility.POWER] + timedelta(hours=1))["state"] == OutageState.OFF
    assert current_state(intervals, at(16) + OPEN_OUTAGE_MAX[Utility.POWER] + timedelta(minutes=1))["state"] == OutageState.ON


def test_water_outage_with_no_end_goes_on_until_a_post_says_it_is_back():
    intervals = parse_intervals([outage("2026-12-04 06:00", scope="city", kind="emergency")])
    assert current_state(intervals, at(6, day=5), Utility.WATER)["state"] == OutageState.OFF
    assert current_state(intervals, at(6, day=5))["state"] == OutageState.ON


def test_open_outage_told_twice_keeps_the_newest_confirmation():
    intervals = parse_intervals([
        {**outage("2026-12-04 06:00", scope="city", kind="emergency"), "confirmed": "2026-12-04 16:00"},
        outage("2026-12-04 07:00", scope="city", kind="emergency", post=2),
    ])
    [interval] = intervals
    assert interval.confirmed == at(16)


def test_view_marks_intervals_and_unknown_without_posts():
    part = {"configured": True, "posts": 3, "outages": [
        outage("2026-12-04 06:00", "2026-12-04 10:30"),
        outage("2026-12-04 13:00", "2026-12-04 16:30"),
    ]}
    view = utility_view(part, at(8))
    assert [o["when"] for o in view["outages"]] == [IntervalWhen.NOW, IntervalWhen.FUTURE]
    assert utility_view({"configured": True, "posts": 0}, at(8))["state"] == OutageState.UNKNOWN
    assert utility_view(None, at(8)) == {"configured": False, "state": OutageState.UNKNOWN}


def test_channel_footer_is_dropped():
    footer = "Єдина диспетчерська служба"
    texts = [f"Новина {n}\n{footer}" for n in range(3)]
    assert strip_footers(texts) == ["Новина 0", "Новина 1", "Новина 2"]


DTEK = """Графік ДТЕК на 05.12

Група 1.1
06:00 — 10:30; 13:00 — 16:30; 22:00 — 24:00

Група 3.1
06:00 — 07:30; 13:00 — 19:30; 22:00 — 24:00
"""
CEK = """Графік для ЦЕК
05 ГРУДНЯ з 00:00 до 24:00 застосовуватимуться відключення наступних черг:
🔹 Черга 3.1
00:00-06:00
09:30-16:30

🔹 Черга 3.2
20:00-00:00
"""


def post(text: str, posted_at: str = "2026-12-04T20:20:00+02:00", link: str = "https://t.me/c/1") -> dict:
    return {"full": text, "posted_at": posted_at, "link": link}


def test_schedule_of_the_group_and_company():
    found = parse_schedules([post(DTEK), post(CEK, link="https://t.me/c/2")], "3.1", "ДТЕК")
    assert [(i["start"], i["end"]) for i in found] == [
        ("2026-12-05 06:00", "2026-12-05 07:30"),
        ("2026-12-05 13:00", "2026-12-05 19:30"),
        ("2026-12-05 22:00", "2026-12-05 24:00"),
    ]
    cek = parse_schedules([post(DTEK), post(CEK)], "3.1", "ЦЕК")
    assert [(i["start"], i["end"]) for i in cek] == [("2026-12-05 00:00", "2026-12-05 06:00"), ("2026-12-05 09:30", "2026-12-05 16:30")]


def test_two_companies_without_company_is_ambiguous():
    assert parse_schedules([post(DTEK), post(CEK)], "3.1", "") == []
    assert len(parse_schedules([post(DTEK)], "3.1", "")) == 3


def test_newest_schedule_of_a_day_wins():
    updated = DTEK.replace("06:00 — 07:30; 13:00 — 19:30; 22:00 — 24:00", "08:00 — 09:00")
    found = parse_schedules([post(DTEK), post(updated, "2026-12-04T22:00:00+02:00")], "3.1", "")
    assert [(i["start"], i["end"]) for i in found] == [("2026-12-05 08:00", "2026-12-05 09:00")]


def test_schedule_without_date_is_for_the_day_posted():
    changes = DTEK.replace("Графік ДТЕК на 05.12", "Зміни Графіку ДТЕК")
    found = parse_schedules([post(changes, "2026-12-04T10:39:00+02:00")], "3.1", "")
    assert [i["start"] for i in found] == ["2026-12-04 06:00", "2026-12-04 13:00", "2026-12-04 22:00"]


def test_single_group_notice_is_not_a_schedule():
    notice = "По групі 13.1 споживачі де зараз відключення\nВідновлення планується до 13:00"
    assert schedule_ranges(notice) == {}
    assert group_number("ДТЕК 3.1") == "3.1"
    assert provider_of("ДТЕК 3.1") == "ДТЕК"


def test_bare_group_number_schedule():
    text = ("Графік на 05.12\n15.1 — Світла немає: 00:00–01:30, 04:00–10:30\n"
            "16.1 — Світла немає: 00:00–01:30, 04:00–10:30, 13:00–16:30, 22:00–24:00\n")
    assert schedule_ranges(text)["16.1"] == [("00:00", "01:30"), ("04:00", "10:30"), ("13:00", "16:30"), ("22:00", "24:00")]
    assert "05.1" not in schedule_ranges(text)


def test_unaddressed_message_concerns_the_user_only_during_their_group_outage():
    schedule = outage("2026-12-04 06:00", "2026-12-04 10:30")
    mine = outage("2026-12-04 06:10", "2026-12-04 11:30", scope="unaddressed", kind="emergency", post=2)
    others = outage("2026-12-04 12:00", "2026-12-04 15:00", scope="unaddressed", kind="emergency", post=3)
    resolved = resolve_unaddressed([schedule, mine, others])
    assert [(o["post"], o["scope"]) for o in resolved] == [(1, "group"), (2, "group")]
    # Back to back with the schedule: power is expected back when the emergency outage ends.
    assert current_state(parse_intervals(resolved), at(10, 45))["expected_on"] == at(11, 30).isoformat()


def test_unaddressed_message_without_schedule_is_dropped():
    assert resolve_unaddressed([outage("2026-12-04 06:00", "2026-12-04 11:30", scope="unaddressed")]) == []


def test_view_skips_outages_that_ended_before_today():
    part = {"configured": True, "posts": 1, "outages": [
        outage("2026-12-03 22:00", "2026-12-04 00:00"),
        outage("2026-12-04 07:00", "2026-12-04 13:30"),
    ]}
    assert [o["start"] for o in utility_view(part, at(8))["outages"]] == [at(7).isoformat()]


def test_delay_after_schedule_keeps_power_off():
    schedule_post = {"full": "Графік ДТЕК\nГрупа 15.1\n07:00 — 13:30\nГрупа 16.1\n10:00 — 13:30; 16:00 — 22:30"}
    delay_post = {"full": "Група 16.1 де ще немає відновлення\nВідновлення планується до 17:00"}
    schedule = [outage("2026-12-04 10:00", "2026-12-04 13:30"), outage("2026-12-04 16:00", "2026-12-04 22:30")]
    answer = [
        outage("2026-12-04 10:00", "2026-12-04 19:30", post=1),  # misread schedule: replaced
        outage("2026-12-04 14:28", "2026-12-04 17:00", post=2),  # delay of the schedule: kept
    ]
    merged = merge_schedule(answer, schedule, {1: schedule_post, 2: delay_post})
    assert [(o["start"], o["kind"]) for o in merged] == [
        ("2026-12-04 10:00", "schedule"), ("2026-12-04 16:00", "schedule"), ("2026-12-04 14:28", "emergency"),
    ]
    state = current_state(parse_intervals(merged), at(14, 34))
    assert state["state"] == OutageState.OFF
    assert state["expected_on"] == at(22, 30).isoformat()


def notice(text: str, hour: int, minute: int = 0, link: str = "n") -> dict:
    return {"full": text, "posted_at": at(hour, minute).isoformat(), "link": link}


def test_group_notice_after_schedule_keeps_power_off():
    schedule = [outage("2026-12-04 10:00", "2026-12-04 13:30"), outage("2026-12-04 16:00", "2026-12-04 22:30")]
    posts = [
        notice("Група 16.1 де ще немає відновлення\nАварійні роботи\nВідновлення планується до 17:00", 14, 28),
        notice("Група 15.1 де ще немає відновлення\nВідновлення планується до 18:00", 14, 30),
        notice("Графік ДТЕК\nГрупа 15.1\n07:00 — 13:30\nГрупа 16.1\n10:00 — 13:30", 8),
    ]
    found = group_notices(posts, "16.1", "ДТЕК", schedule)
    assert [(o["start"], o["end"], o["kind"]) for o in found] == [("2026-12-04 10:00", "2026-12-04 17:00", "emergency")]
    state = current_state(parse_intervals(schedule + found), at(14, 34))
    assert state["state"] == OutageState.OFF
    assert state["since"] == at(10).isoformat()
    assert state["expected_on"] == at(22, 30).isoformat()


def test_group_notice_without_schedule_starts_when_posted():
    [found] = group_notices([notice("По групі 16.1 відновлення очікувати до 12:30", 10, 33)], "16.1", "", [])
    assert (found["start"], found["end"]) == ("2026-12-04 10:33", "2026-12-04 12:30")


def test_off_now_lists_only_what_is_off(monkeypatch):
    now = datetime(2026, 12, 22, 12, 0, tzinfo=settings.timezone)
    part = {"configured": True, "posts": 1}
    outage = {"start": "2026-12-22 08:00", "end": "2026-12-22 15:30", "scope": "group", "kind": "schedule"}
    stored = {Utility.POWER: {**part, "outages": [outage]}, Utility.WATER: {**part, "outages": []}}
    monkeypatch.setattr(outages.db, "get_setting", lambda key: json.dumps(stored))
    assert outages.off_now(now) == [Utility.POWER]
    assert outages.off_now(now + timedelta(hours=5)) == []
    monkeypatch.setattr(outages.db, "get_setting", lambda key: None)
    assert outages.off_now(now) == []
