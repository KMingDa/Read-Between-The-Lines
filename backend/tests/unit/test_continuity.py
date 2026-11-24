"""Matching a newer export to the stored conversations (app.domain.continuity), against an in-memory
store. Rule numbers (5, 6a-6e) are those in the module docstring."""

from dataclasses import dataclass
from datetime import datetime

import pytest

from app.domain import continuity
from app.domain.continuity import Counts
from app.domain.parsing.whatsapp import parse_whatsapp_chat

ALEX_SAM = ("Alex", "Sam")


def line(minute, sender="Alex", text=None, day=10, month=10):
    """One Android export line, `minute` minutes after midnight; the text defaults to "message <minute>"."""
    hour, minute_of_hour = divmod(minute, 60)
    return f"{day:02d}/{month:02d}/2026, {hour:02d}:{minute_of_hour:02d} - {sender}: {text or f'message {minute}'}"


def ios_line(minute, sender, second):
    hour, minute_of_hour = divmod(minute, 60)
    return f"[10/10/2026, {hour:02d}:{minute_of_hour:02d}:{second:02d}] {sender}: message {minute}"


def system(minute):
    hour, minute_of_hour = divmod(minute, 60)
    return f"10/10/2026, {hour:02d}:{minute_of_hour:02d} - Alex changed this group's icon"


def talk(start, stop, senders=ALEX_SAM, **date):
    """One message per minute from `start` to `stop - 1`, the senders taking turns."""
    return [line(i, senders[i % len(senders)], **date) for i in range(start, stop)]


@dataclass
class StoredMessage:  # the attributes the repository's message rows have
    conversation_id: int
    position: int
    sent_at: datetime
    sender: str | None
    content: str


@dataclass
class StoredChat:  # the attributes the repository's conversation rows have
    id: int
    title: str
    date_order: str
    messages: list[StoredMessage]

    @property
    def message_count(self):
        return len(self.messages)


class MemoryStore:
    """continuity.Store over in-memory conversations."""

    def __init__(self, *chats):
        self.chats = {chat.id: chat for chat in chats}

    def conversations(self):
        return list(self.chats.values())

    def tails(self, length):
        return {chat.id: chat.messages[-length:] for chat in self.chats.values()}

    def messages_between(self, start, end, conversation_id=None):
        return [
            message
            for chat in self.chats.values() if conversation_id in (None, chat.id)
            for message in chat.messages if start <= message.sent_at < end
        ]

    def run(self, conversation_id, first_position, length):
        return self.chats[conversation_id].messages[first_position:first_position + length]

    def participants(self, conversation_id):
        return sorted({m.sender for m in self.chats[conversation_id].messages if m.sender is not None})


def stored(conversation_id, lines, title="Alex", date_order="day_first"):
    chat = parse_whatsapp_chat("\n".join(lines), date_order)
    messages = [
        StoredMessage(conversation_id, position, m.timestamp, m.sender, m.content)
        for position, m in enumerate(chat.messages)
    ]
    return StoredChat(conversation_id, title, date_order, messages)


def decide(lines, *chats, title="Alex", date_order=None):
    text = "\n".join(lines) + "\n"
    chat = parse_whatsapp_chat(text, date_order)
    return continuity.decide(chat, MemoryStore(*chats), title=title, text=text, date_order=date_order)


def contents(messages):
    return [message.content for message in messages]


def choices(decision):
    """(action, conversation id, number of messages it would add) per offered choice."""
    return [
        (c.action, c.conversation.id if c.conversation else None, len(c.messages) if c.action != "create_new" else None)
        for c in decision.choices
    ]


def outcome(decision):
    return decision.kind, decision.reason, decision.conversation.id if decision.conversation else None


# ---------- comparison keys ----------

def test_text_is_compared_in_nfc_without_direction_marks_and_with_whitespace_collapsed():
    assert continuity.normalise_text("  cafe\u0301 \u200eis\n\topen\u202c ") == "caf\u00e9 is open"


def test_names_are_compared_case_insensitively_too():
    assert continuity.normalise_name(" \u200eALEX\u00a0Smith ") == continuity.normalise_name("alex smith")


@pytest.mark.parametrize(
    "stored_text, exported_text",
    [
        ("caf\u00e9", "cafe\u0301"),  # composed vs decomposed e-acute
        ("see you", "see\u200f you"),  # a direction mark inside the text
        ("see you", "see    you"),  # extra spaces
    ],
    ids=["nfc", "direction-mark", "whitespace"],
)
def test_texts_that_differ_only_in_normalisation_still_match(stored_text, exported_text):
    history = talk(0, 29) + [line(29, "Sam", stored_text)]

    decision = decide(talk(0, 29) + [line(29, "Sam", exported_text)] + talk(30, 31), stored(1, history))

    assert outcome(decision) == ("append", None, 1)
    assert contents(decision.messages) == ["message 30"]


def test_seconds_are_ignored_so_an_ios_history_matches_a_newer_export():
    history = [ios_line(i, ALEX_SAM[i % 2], second=37) for i in range(25)]

    decision = decide(talk(0, 27), stored(1, history))

    assert outcome(decision) == ("append", None, 1)
    assert contents(decision.messages) == ["message 25", "message 26"]


# ---------- 5: exact tail block ----------

def test_messages_after_the_last_20_stored_ones_are_appended_automatically():
    history = talk(0, 30)

    decision = decide(history + talk(30, 33), stored(1, history))

    assert outcome(decision) == ("append", None, 1)
    assert contents(decision.messages) == ["message 30", "message 31", "message 32"]
    assert decision.counts == Counts(parsed=33, already_imported=30, changed_in_history=0, safe=3, skipped=0)
    assert decision.choices == ()


def test_only_the_last_20_stored_messages_have_to_be_in_the_export():
    decision = decide(talk(10, 32), stored(1, talk(0, 30)))

    assert outcome(decision) == ("append", None, 1)
    assert contents(decision.messages) == ["message 30", "message 31"]
    assert decision.counts.already_imported == 20


def test_a_conversation_shorter_than_20_messages_is_matched_as_a_whole():
    decision = decide(talk(0, 7), stored(1, talk(0, 5)))

    assert outcome(decision) == ("append", None, 1)
    assert contents(decision.messages) == ["message 5", "message 6"]


def test_nothing_after_the_run_means_unchanged():
    decision = decide(talk(0, 30), stored(1, talk(0, 30)))

    assert outcome(decision) == ("unchanged", "no_new_messages", 1)
    assert decision.counts == Counts(parsed=30, already_imported=30, changed_in_history=0, safe=0, skipped=0)


def test_a_run_with_one_human_sender_asks_even_when_it_matches_exactly():
    history = talk(0, 30, senders=("Alex",))  # 30 messages, one sender counted once

    decision = decide(history + talk(30, 32, senders=("Alex",)), stored(1, history))

    assert outcome(decision) == ("confirm", "one_sided", 1)
    assert choices(decision) == [("append", 1, 2), ("create_new", None, None)]


def test_system_messages_are_not_a_second_sender():
    history = [system(i) if i % 2 else line(i, "Alex") for i in range(30)]

    decision = decide(history + [line(30, "Alex")], stored(1, history))

    assert outcome(decision) == ("confirm", "one_sided", 1)


def test_a_tail_found_twice_in_the_export_never_appends():
    history = [line(0, "Alex", "hi"), line(0, "Sam", "hi")]

    decision = decide(history + history + [line(1, "Alex")], stored(1, history))

    assert outcome(decision) == ("confirm", "ambiguous_position", 1)
    assert choices(decision) == [("create_new", None, None)]


def test_a_tail_found_in_several_conversations_lets_the_user_pick_an_eligible_one():
    history = talk(0, 30)
    one_sender = stored(3, [line(29, "Sam")])  # its whole history is in the export too, but has one sender

    decision = decide(history + talk(30, 32), stored(2, history), stored(1, history), one_sender)

    assert outcome(decision) == ("confirm", "multiple_conversations", None)
    assert choices(decision) == [("append", 1, 2), ("append", 2, 2), ("create_new", None, None)]
    assert decision.counts == Counts(parsed=32)


# ---------- identical-looking new messages ----------

def test_identical_looking_new_messages_are_skipped_and_asked_about():
    history = talk(0, 29) + [line(29, "Sam", "ok")]
    export = history + [line(29, "Sam", "ok"), line(30, "Alex")]  # "ok" again in the same minute

    decision = decide(export, stored(1, history))

    assert outcome(decision) == ("confirm", "identical_looking", 1)
    assert decision.counts == Counts(parsed=32, already_imported=30, changed_in_history=0, safe=1, skipped=1)
    assert contents(decision.examples) == ["ok"]
    assert choices(decision) == [
        ("append", 1, 1),
        ("append_including_identical", 1, 2),
        ("create_new", None, None),
    ]
    append, including, _ = decision.choices
    assert contents(append.messages) == ["message 30"]
    assert contents(including.messages) == ["ok", "message 30"]  # export order
    assert (append.counts.safe, append.counts.skipped) == (1, 1)
    assert (including.counts.safe, including.counts.skipped) == (2, 0)  # safe: what the choice adds


def test_at_most_five_identical_looking_examples_are_returned():
    history = talk(0, 29) + [line(29, "Sam", f"ok {i}") for i in range(7)]
    export = history + [line(29, "Sam", f"ok {i}") for i in range(7)] + [line(30, "Alex")]

    decision = decide(export, stored(1, history))

    assert decision.reason == "identical_looking"
    assert contents(decision.examples) == [f"ok {i}" for i in range(5)]
    assert decision.counts.skipped == 7


def test_including_identical_looking_messages_is_offered_only_when_they_are_the_sole_concern():
    history = talk(0, 29, senders=("Alex",)) + [line(29, "Alex", "ok")]

    decision = decide(history + [line(29, "Alex", "ok"), line(30, "Alex")], stored(1, history))

    assert outcome(decision) == ("confirm", "one_sided", 1)
    assert choices(decision) == [("append", 1, 1), ("create_new", None, None)]
    assert contents(decision.examples) == ["ok"]


# ---------- 6a: older export ----------

def test_an_export_that_ends_inside_the_stored_history_is_already_imported():
    decision = decide(talk(0, 25), stored(1, talk(0, 40)))

    assert outcome(decision) == ("unchanged", "older_export", 1)
    assert decision.counts == Counts(parsed=25, already_imported=25, changed_in_history=0, safe=0, skipped=0)


def test_an_older_export_found_in_two_conversations_asks_first():
    decision = decide(talk(0, 25), stored(1, talk(0, 40)), stored(2, talk(0, 40)))

    assert outcome(decision) == ("confirm", "no_safe_boundary", None)
    assert choices(decision) == [("create_new", None, None)]


def test_an_older_export_with_one_sender_asks_first():
    decision = decide(talk(0, 25, senders=("Alex",)), stored(1, talk(0, 40, senders=("Alex",))))

    assert outcome(decision) == ("confirm", "no_safe_boundary", None)


# ---------- 6b: loose match ----------

def edited(lines, *minutes):
    return [line(i, ALEX_SAM[i % 2], f"edited {i}") if i in minutes else text for i, text in enumerate(lines)]


def test_an_edited_message_in_the_run_asks_and_keeps_the_stored_version():
    history = talk(0, 30)

    decision = decide(edited(talk(0, 32), 25), stored(1, history))

    assert outcome(decision) == ("confirm", "history_differs", 1)
    assert decision.counts == Counts(parsed=32, already_imported=30, changed_in_history=1, safe=2, skipped=0)
    assert choices(decision) == [("append", 1, 2), ("create_new", None, None)]
    assert contents(decision.choices[0].messages) == ["message 30", "message 31"]  # never "edited 25"


@pytest.mark.parametrize(
    "changed, reason",
    [((11, 15, 29), "history_differs"), ((11, 15, 20, 29), "no_safe_boundary")],
    ids=["3-of-20", "4-of-20"],
)
def test_a_run_of_20_may_differ_in_at_most_three_texts(changed, reason):
    decision = decide(edited(talk(0, 31), *changed), stored(1, talk(0, 30)))

    assert decision.reason == reason


@pytest.mark.parametrize(
    "length, reason", [(3, "no_safe_boundary"), (4, "history_differs"), (8, "history_differs")]
)
def test_short_runs_allow_a_quarter_of_their_length_and_runs_under_four_must_be_exact(length, reason):
    export = edited(talk(0, length + 1), length - 1)  # the run's last text changed, plus one new message

    assert decide(export, stored(1, talk(0, length))).reason == reason


def test_a_run_with_eight_messages_may_differ_in_two_texts_but_not_three():
    assert decide(edited(talk(0, 9), 2, 6), stored(1, talk(0, 8))).reason == "history_differs"
    assert decide(edited(talk(0, 9), 2, 4, 6), stored(1, talk(0, 8))).reason == "no_safe_boundary"


def test_loose_runs_in_two_conversations_have_no_safe_boundary():
    decision = decide(edited(talk(0, 32), 25), stored(1, talk(0, 30)), stored(2, talk(0, 30)))

    assert outcome(decision) == ("confirm", "no_safe_boundary", None)
    assert choices(decision) == [("create_new", None, None)]


def test_a_loose_run_with_one_sender_has_no_safe_boundary():
    history = talk(0, 30, senders=("Alex",))

    decision = decide([line(i, "Alex", "edited") if i == 25 else text for i, text in enumerate(history)], stored(1, history))

    assert decision.reason == "no_safe_boundary"


# ---------- 6c: date order ----------

AMBIGUOUS = {"day": 1, "month": 2}  # 01/02: 1 February day first, 2 January month first


def test_dates_read_the_other_way_than_the_conversation_ask_before_appending():
    lines = talk(0, 32, **AMBIGUOUS)
    conversation = stored(1, lines[:30], date_order="month_first")

    decision = decide(lines, conversation)  # detected: day first, assumed

    assert outcome(decision) == ("confirm", "date_order_differs", 1)
    assert choices(decision) == [("append", 1, 2), ("create_new", None, None)]
    append = decision.choices[0]
    assert append.date_order == "month_first"
    assert [m.timestamp for m in append.messages] == [datetime(2026, 1, 2, 0, 30), datetime(2026, 1, 2, 0, 31)]


def test_a_conversation_is_never_continued_in_the_other_reading_automatically():
    # The tail's dates (10/10) read the same either way, but the new message (11/10) does not.
    history = talk(0, 30)
    conversation = stored(1, history, date_order="month_first")

    decision = decide(history + [line(0, "Alex", day=11)], conversation)

    assert outcome(decision) == ("confirm", "date_order_differs", 1)
    assert decision.choices[0].date_order == "month_first"
    assert [m.timestamp for m in decision.choices[0].messages] == [datetime(2026, 11, 10, 0, 0)]


def test_a_chosen_date_order_is_not_retried():
    lines = talk(0, 32, **AMBIGUOUS)

    decision = decide(lines, stored(1, lines[:30], date_order="month_first"), date_order="day_first")

    assert decision.reason == "possible_match"  # same title and people, but no run


def test_a_reading_in_which_some_dates_do_not_exist_is_not_used():
    lines = talk(0, 30, **AMBIGUOUS)
    conversation = stored(1, lines, date_order="month_first")

    decision = decide(lines + [line(30, "Alex", day=13, month=2)], conversation)  # 13/02: day first for sure

    assert decision.reason == "possible_match"


# ---------- 6d / 6e: possible match and creation ----------

@pytest.mark.parametrize(
    "export_senders, stored_senders, expected",
    [
        (("Alex",), ("Alex", "Sam"), "possible_match"),  # E=1, M=1
        (("Alex", "Kim"), ("Alex", "Sam"), "possible_match"),  # E=2, M=1
        (("Alex", "Sam", "Kim"), ("Alex", "Sam"), "possible_match"),  # E=3, M=2
        (("Alex", "Kim", "Lou"), ("Alex", "Sam"), None),  # E=3, M=1
        (("Alex", "Sam", "Kim", "Lou"), ("Alex", "Sam"), "possible_match"),  # E=4, M=2
        (("Alex", "Sam", "Kim", "Lou", "Max"), ("Alex", "Sam"), None),  # E=5, M=2
        (("ALEX", " sam"), ("alex", "Sam"), "possible_match"),  # case and spaces do not matter
    ],
)
def test_a_possible_match_needs_at_least_half_of_the_export_senders(export_senders, stored_senders, expected):
    export = talk(100, 106, senders=export_senders)  # no run in common with the stored conversation

    decision = decide(export, stored(1, talk(0, 30, senders=stored_senders), title="Family"), title="Family")

    if expected:
        assert outcome(decision) == ("confirm", expected, 1)
        assert choices(decision) == [("create_new", None, None)]
    else:
        assert outcome(decision) == ("create", None, None)


def test_a_possible_match_also_needs_the_same_title():
    decision = decide(talk(100, 106), stored(1, talk(0, 30), title="Family"), title="Work")

    assert outcome(decision) == ("create", None, None)


def test_titles_are_compared_like_names():
    decision = decide(talk(100, 106), stored(1, talk(0, 30), title=" family "), title="FAMILY")

    assert decision.reason == "possible_match"


def test_two_possible_matches_name_no_single_conversation():
    first, second = stored(1, talk(0, 30), title="Family"), stored(2, talk(200, 230), title="Family")

    decision = decide(talk(100, 106), first, second, title="Family")

    assert outcome(decision) == ("confirm", "possible_match", None)


def test_with_nothing_plausible_a_new_conversation_is_created():
    assert outcome(decide(talk(0, 5))) == ("create", None, None)
    assert decide(talk(0, 5)).counts == Counts(parsed=5)


# ---------- explicit choices ----------

def test_a_confirmation_offers_only_its_own_choices():
    history = talk(0, 29) + [line(29, "Sam", "ok")]
    decision = decide(history + [line(29, "Sam", "ok"), line(30, "Alex")], stored(1, history))

    assert decision.offered("append", 1, "identical_looking") is decision.choices[0]
    assert decision.offered("append_including_identical", 1, "identical_looking") is decision.choices[1]
    assert decision.offered("create_new", None, "identical_looking") is decision.choices[2]
    assert decision.offered("append", 1, "one_sided") is None  # another reason
    assert decision.offered("append", 2, "identical_looking") is None  # another conversation
    assert decision.offered("create_new", 1, "identical_looking") is None


def test_automatic_outcomes_offer_nothing():
    history = talk(0, 30)

    for decision in (decide(history + talk(30, 31), stored(1, history)), decide(talk(0, 5))):
        assert decision.offered("append", 1, None) is None
        assert decision.offered("create_new", None, None) is None
