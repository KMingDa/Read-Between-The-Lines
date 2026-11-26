"""The four measured chat facts (app.domain.chat_facts), method version 1."""

from datetime import datetime, timedelta
from fractions import Fraction

import pytest

from app.domain import chat_facts
from app.domain.chat_facts import measure, statement
from app.domain.entities import Message

START = datetime(2026, 10, 10, 9, 0)


def at(minutes: float = 0, seconds: int = 0) -> datetime:
    return START + timedelta(minutes=minutes, seconds=seconds)


def m(time: datetime, sender: str | None, content: str = "hi") -> Message:
    return Message(timestamp=time, sender=sender, content=content)


def turns(count: int, senders=("Alex", "Sam"), step_minutes: float = 1, content: str = "hi") -> list[Message]:
    """count messages, the senders taking turns, one every step_minutes."""
    return [m(at(i * step_minutes), senders[i % len(senders)], content) for i in range(count)]


def replies_to_sam(gaps_seconds: list[int]) -> list[Message]:
    """Alex writes, Sam answers after each gap; the next exchange starts a day later."""
    messages = []
    for day, gap in enumerate(gaps_seconds):
        asked = START + timedelta(days=day)
        messages += [m(asked, "Alex"), m(asked + timedelta(seconds=gap), "Sam")]
    return messages


def fact(messages, sender, metric):
    return measure(messages)[sender].get(metric)


# ---------- message share ----------

def test_message_share_is_each_senders_whole_percent_of_peoples_messages():
    messages = [m(at(i), "Alex") for i in range(7)] + [m(at(10 + i), "Sam") for i in range(3)]
    messages.insert(4, m(at(5), None, "Alex changed the group name"))  # not counted

    result = measure(messages)

    assert result["Alex"]["message_share"].value == 70
    assert result["Alex"]["message_share"].sample == {"participant_messages": 7, "total_messages": 10}
    assert result["Sam"]["message_share"].statement == "Sent 30% of the messages."


def test_message_share_needs_ten_messages_from_people():
    nine = turns(9) + [m(at(30 + i), None, "system") for i in range(5)]

    assert fact(nine, "Alex", "message_share") is None
    assert fact(turns(10), "Alex", "message_share").value == 50


def test_message_share_rounds_half_up_and_says_less_than_one_percent_when_it_rounds_to_zero():
    half = [m(at(0), "Alex")] + [m(at(1 + i), "Sam") for i in range(199)]  # 1 of 200: 0.5% -> 1%
    under_half = half + [m(at(300), "Sam")]  # 1 of 201: 0.497% -> 0%

    assert fact(half, "Alex", "message_share").value == 1
    assert fact(under_half, "Alex", "message_share").value == 0
    assert fact(under_half, "Alex", "message_share").statement == "Sent less than 1% of the messages."


def test_group_chats_measure_every_sender():
    messages = turns(30, senders=("Alex", "Sam", "Kim"))

    assert {sender: facts["message_share"].value for sender, facts in measure(messages).items()} == {
        "Alex": 33, "Sam": 33, "Kim": 33,
    }


# ---------- typical length ----------

def test_typical_length_is_the_median_number_of_characters():
    lengths = [1, 2, 3, 4, 5, 18, 30, 40, 50, 60, 70]  # 11 messages: the middle one is 18
    messages = [m(at(i), "Alex", "x" * n) for i, n in enumerate(lengths)]

    measured = fact(messages, "Alex", "typical_length")

    assert (measured.value, measured.sample) == (18, {"messages": 11, "median_characters": 18})
    assert measured.statement == "Typical message length: 18 characters (median)."


def test_an_even_count_averages_the_middle_pair_and_rounds_half_up():
    messages = [m(at(i), "Alex", "x" * n) for i, n in enumerate(range(1, 11))]  # middle pair 5 and 6

    measured = fact(messages, "Alex", "typical_length")

    assert (measured.value, measured.sample["median_characters"]) == (6, 5.5)


def test_typical_length_needs_ten_of_the_participants_messages():
    messages = [m(at(i), "Alex") for i in range(9)] + [m(at(20 + i), "Sam") for i in range(10)]

    assert fact(messages, "Alex", "typical_length") is None
    assert fact(messages, "Sam", "typical_length").value == 2
    assert statement("typical_length", 1) == "Typical message length: 1 character (median)."


# Built from code points, so this file holds no invisible characters.
TEXTS_AND_CODE_POINTS = [
    (chr(0x1F44D) + chr(0x1F3FF), 2),  # thumbs up with a skin-tone modifier
    (chr(0x1F1E9) + chr(0x1F1EA), 2),  # a flag: two regional indicators
    (chr(0x1F468) + chr(0x200D) + chr(0x1F469) + chr(0x200D) + chr(0x1F467), 5),  # family, joined with ZWJ
    ("e" + chr(0x301), 2),  # e plus a combining acute accent
    (chr(0xE9), 1),  # é stored as one character
    (chr(0x4F60) + chr(0x597D), 2),  # 你好
    ("a\nb", 3),  # a newline inside a message counts
    ("<Media omitted>", 15),  # media placeholders count as text
]


@pytest.mark.parametrize("text, code_points", TEXTS_AND_CODE_POINTS)
def test_characters_are_unicode_code_points_as_stored(text, code_points):
    messages = [m(at(i), "Alex", text) for i in range(10)]

    assert fact(messages, "Alex", "typical_length").sample["median_characters"] == code_points


# ---------- interaction sessions started ----------

SIX_HOURS = 360


def session_starts(*minutes_and_senders):
    return [m(at(minute), sender) for minute, sender in minutes_and_senders]


def test_a_session_starts_at_the_first_message_and_after_six_hours_without_messages():
    messages = session_starts(
        (0, "Alex"), (1, "Sam"), (SIX_HOURS + 1, "Sam"), (2 * SIX_HOURS + 1, "Alex"),
        (3 * SIX_HOURS + 1, "Alex"), (4 * SIX_HOURS + 1, "Sam"),
    )

    result = measure(messages)

    assert result["Alex"]["sessions_started"].sample == {"sessions_started": 3, "total_sessions": 5, "gap_minutes": 360}
    assert (result["Alex"]["sessions_started"].value, result["Sam"]["sessions_started"].value) == (60, 40)
    assert result["Sam"]["sessions_started"].statement == "Started 40% of interaction sessions."


def test_exactly_six_hours_starts_a_session_and_one_minute_less_does_not():
    five_sessions = session_starts(*((i * SIX_HOURS, "Alex") for i in range(5)))
    one_short = five_sessions[:-1] + [m(at(4 * SIX_HOURS - 1), "Alex")]  # the last gap is 5 h 59 min

    assert fact(five_sessions, "Alex", "sessions_started").sample["total_sessions"] == 5
    assert fact(one_short, "Alex", "sessions_started") is None  # 4 sessions are not enough


def test_system_messages_neither_count_nor_break_a_gap_and_the_starter_is_a_person():
    messages = session_starts(*((i * SIX_HOURS, "Alex") for i in range(4)))
    messages += [m(at(4 * SIX_HOURS - 60), None, "Alex added Sam"), m(at(4 * SIX_HOURS), "Sam")]

    result = measure(messages)

    assert result["Sam"]["sessions_started"].sample["sessions_started"] == 1  # the gap ran from Alex, not the system message
    assert result["Alex"]["sessions_started"].sample["total_sessions"] == 5


def test_a_negative_gap_never_starts_a_session():
    messages = session_starts(*((i * SIX_HOURS, "Alex") for i in range(5)))
    messages.append(m(at(-10 * SIX_HOURS), "Sam"))  # the clock went back: invalid, skipped

    assert fact(messages, "Sam", "sessions_started").sample == {"sessions_started": 0, "total_sessions": 5, "gap_minutes": 360}
    assert fact(messages, "Sam", "sessions_started").statement == "Started 0% of interaction sessions."


def test_a_gap_across_a_clock_change_is_the_plain_difference_of_the_clock_times():
    # Europe moved its clocks from 02:00 to 03:00 on 29 March 2026: only 5 real hours lie between
    # 01:00 and 07:00 that night, but the clock times differ by 6, and that is what counts.
    night = datetime(2026, 3, 29)
    messages = [m(night - timedelta(days=days), "Alex") for days in (3, 2, 1)]
    messages += [m(night + timedelta(hours=1), "Alex"), m(night + timedelta(hours=7), "Sam")]

    assert fact(messages, "Sam", "sessions_started").sample["total_sessions"] == 5


# ---------- median reply time ----------

def test_a_reply_runs_from_the_last_message_of_a_turn_to_the_first_of_the_next():
    messages = []
    for day in range(10):  # Alex, Alex 4 minutes later, Sam 5 minutes after that, Sam again
        asked = START + timedelta(days=day)
        messages += [
            m(asked, "Alex"), m(asked + timedelta(minutes=4), "Alex"),
            m(asked + timedelta(minutes=9), "Sam"), m(asked + timedelta(minutes=30), "Sam"),
        ]

    measured = fact(messages, "Sam", "reply_time")

    assert measured.sample["valid_replies"] == 10  # one per Alex turn; Sam's second message adds nothing
    assert measured.sample["median_seconds"] == 300  # from the second Alex message, not the first


def test_a_run_from_one_sender_is_never_a_reply():
    messages = [m(at(i), "Alex") for i in range(30)]

    assert fact(messages, "Alex", "reply_time") is None


def test_twelve_hours_is_still_a_reply_and_one_second_more_is_not():
    measured = fact(replies_to_sam([43_200] * 10 + [43_201]), "Sam", "reply_time")

    assert measured.sample["valid_replies"] == 10
    assert measured.sample["excluded_over_limit"] == 1
    assert measured.value == 720
    assert measured.statement == "Median reply time: 12 hours."


def test_negative_gaps_are_skipped_and_counted():
    measured = fact(replies_to_sam([60] * 10 + [-120, -1]), "Sam", "reply_time")

    assert measured.sample == {
        "valid_replies": 10, "median_seconds": 60, "excluded_over_limit": 0, "excluded_negative": 2,
        "limit_seconds": 43_200,
    }


def test_reply_time_needs_ten_valid_replies_and_is_measured_per_participant():
    nine = replies_to_sam([60] * 9)
    ten = replies_to_sam([600] * 10)

    assert fact(nine, "Sam", "reply_time") is None
    assert fact(ten, "Sam", "reply_time").value == 10
    assert fact(ten, "Alex", "reply_time") is None  # Alex's answers came days later: over the limit


def test_the_median_reply_rounds_half_up_to_whole_minutes():
    assert fact(replies_to_sam([90] * 10), "Sam", "reply_time").value == 2  # 1.5 minutes
    assert fact(replies_to_sam([89] * 10), "Sam", "reply_time").value == 1
    even = fact(replies_to_sam([60] * 5 + [121] * 5), "Sam", "reply_time")
    assert even.sample["median_seconds"] == 90.5


def test_a_reply_across_a_clock_change_is_the_plain_difference_of_the_clock_times():
    # 01:50 to 03:10 on 29 March 2026 is 20 real minutes in Berlin; the clock times differ by 80.
    gaps = [60] * 5 + [7_200] * 5
    messages = replies_to_sam(gaps)
    messages += [m(datetime(2026, 3, 29, 1, 50), "Alex"), m(datetime(2026, 3, 29, 3, 10), "Sam")]

    assert fact(messages, "Sam", "reply_time").sample["median_seconds"] == 4_800  # the middle of 11 replies


def test_in_group_chats_the_next_sender_is_credited_with_the_reply():
    messages = []
    for day in range(10):
        asked = START + timedelta(days=day)
        messages += [m(asked, "Alex"), m(asked + timedelta(minutes=2), "Sam"), m(asked + timedelta(minutes=5), "Kim")]

    result = measure(messages)

    assert result["Sam"]["reply_time"].sample["median_seconds"] == 120
    assert result["Kim"]["reply_time"].sample["median_seconds"] == 180
    assert "reply_time" not in result["Alex"]  # Kim to Alex is a day later every time


def test_a_reply_six_to_twelve_hours_later_also_starts_a_session():
    messages = replies_to_sam([7 * 3600] * 10)

    result = measure(messages)

    assert result["Sam"]["reply_time"].sample["valid_replies"] == 10
    assert result["Sam"]["sessions_started"].sample["sessions_started"] == 10


@pytest.mark.parametrize("minutes, text", [
    (0, "less than 1 minute"), (1, "1 minute"), (11, "11 minutes"), (59, "59 minutes"), (60, "1 hour"),
    (61, "1 hour 1 minute"), (125, "2 hours 5 minutes"),
])
def test_reply_times_read_as_minutes_then_hours_and_minutes(minutes, text):
    assert statement("reply_time", minutes) == f"Median reply time: {text}."


# ---------- samples and wording ----------

def rich_chat() -> list[Message]:
    """Enough of everything for all four metrics, for both people."""
    messages = []
    for day in range(12):
        asked = START + timedelta(days=day)
        first, second = ("Alex", "Sam") if day % 3 else ("Sam", "Alex")
        messages += [
            m(asked, first, "x" * (5 + day)), m(asked + timedelta(minutes=3), second, "y" * (10 + day)),
            m(asked + timedelta(minutes=7), first, "z" * 3),
        ]
    return messages


SAMPLE_FIELDS = {
    "message_share": {"participant_messages", "total_messages"},
    "typical_length": {"messages", "median_characters"},
    "sessions_started": {"sessions_started", "total_sessions", "gap_minutes"},
    "reply_time": {"valid_replies", "median_seconds", "excluded_over_limit", "excluded_negative", "limit_seconds"},
}


def test_each_sample_has_exactly_its_documented_fields_and_holds_only_numbers():
    result = measure(rich_chat())

    for facts in result.values():
        assert set(facts) == set(chat_facts.METRICS)
        for metric, measured in facts.items():
            assert set(measured.sample) == SAMPLE_FIELDS[metric]
            assert all(type(value) in (int, float) for value in measured.sample.values())  # no text, no ids


RECOMPUTE = {
    "message_share": lambda s: Fraction(100 * s["participant_messages"], s["total_messages"]),
    "typical_length": lambda s: Fraction(s["median_characters"]),
    "sessions_started": lambda s: Fraction(100 * s["sessions_started"], s["total_sessions"]),
    "reply_time": lambda s: Fraction(s["median_seconds"]) / 60,
}


def test_the_value_can_be_recomputed_from_the_sample():
    for facts in measure(rich_chat()).values():
        for metric, measured in facts.items():
            exact = RECOMPUTE[metric](measured.sample)
            assert measured.value == int(exact + Fraction(1, 2)), metric


def test_no_statement_judges_interest_or_effort():
    judging = ("interest", "effort", "keen", "eager", "initiat", "invest", "care", "proactive", "engaged")
    statements = [statement(metric, value) for metric in chat_facts.METRICS for value in (0, 1, 9, 50, 100)]

    assert all(word not in text.lower() for text in statements for word in judging)


def test_every_sender_is_listed_in_order_of_their_first_message_even_without_metrics():
    messages = [m(at(0), None, "created"), m(at(1), "Sam"), m(at(2), "Alex"), m(at(3), "Sam")]

    assert list(measure(messages).items()) == [("Sam", {}), ("Alex", {})]
    assert measure([m(at(0), None, "only system messages")]) == {}


def test_thresholds_are_read_on_each_call(monkeypatch):
    monkeypatch.setattr(chat_facts, "SHARE_MIN_MESSAGES", 11)

    assert fact(turns(10), "Alex", "message_share") is None
