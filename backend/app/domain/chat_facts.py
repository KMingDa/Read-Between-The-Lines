"""Measured chat facts: four interaction patterns per participant, computed from the messages.

Method version 1. Changing any definition here must raise METHOD_VERSION: that makes every stored
measurement out of date, and the next refresh records which method produced which value.

Rules shared by all four metrics:
- People's messages only, in export order. System messages (sender None) are ignored completely:
  they are not counted and do not break turns or sessions.
- Times are clock times exactly as exported, with no time zone. A gap is the plain difference of two
  clock times, so daylight-saving and time-zone changes and wrong device clocks are not detected or
  corrected; a gap across one is off by its size. A negative gap is skipped as invalid.
- Values are rounded half up to whole numbers, computed exactly with fractions.
- Below its threshold a metric is left out ("not enough data") rather than guessed.

Pure: no framework or database code.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction

from app.domain.entities import Message

METHOD_VERSION = 1
METRICS = ("message_share", "typical_length", "sessions_started", "reply_time")
# Every measured fact is filed the same way; only people's own notes choose these.
CATEGORY = "interaction_pattern"
SETTING = "online"

SHARE_MIN_MESSAGES = 10  # people's messages in the conversation
LENGTH_MIN_MESSAGES = 10  # the participant's messages
SESSION_GAP_MINUTES = 360  # a session starts after at least 6 hours without messages
SESSIONS_MIN = 5  # sessions in the conversation
REPLY_LIMIT_SECONDS = 43_200  # 12 hours: a longer gap is not counted as a reply
REPLIES_MIN = 10  # the participant's valid replies

Number = int | float  # an exact median is a whole number or ends in .5, both exact as a float


@dataclass(frozen=True, slots=True)
class Measurement:
    metric: str
    value: int  # whole percent, characters or minutes
    sample: dict[str, Number]  # the counts and exact median behind the value; never message text
    statement: str  # built from the value alone


def measure(messages: Sequence[Message]) -> dict[str, dict[str, Measurement]]:
    """{sender: {metric: Measurement}} with the metrics each sender qualifies for.

    Every sender of a person's message is a key, possibly with no metrics, in the order of their
    first message. The current METHOD_VERSION and thresholds are read on each call.
    """
    people = [message for message in messages if message.sender is not None]
    senders = list(dict.fromkeys(message.sender for message in people))
    result: dict[str, dict[str, Measurement]] = {sender: {} for sender in senders}
    for measured in (_message_share(people), _typical_length(people), _sessions_started(people, senders),
                     _reply_time(people, senders)):
        for sender, measurement in measured.items():
            result[sender][measurement.metric] = measurement
    return result


def statement(metric: str, value: int) -> str:
    """The sentence shown for a value. It depends on nothing else, so it stays while the value does."""
    if metric == "message_share":
        # Every participant sent at least one message, so 0 only ever means "rounded down to 0".
        return "Sent less than 1% of the messages." if value == 0 else f"Sent {value}% of the messages."
    if metric == "typical_length":
        return f"Typical message length: {_count(value, 'character')} (median)."
    if metric == "sessions_started":
        return f"Started {value}% of interaction sessions."
    if metric == "reply_time":
        return f"Median reply time: {_duration(value)}."
    raise ValueError(f"Unknown metric: {metric}")


def _message_share(people: list[Message]) -> dict[str, Measurement]:
    total = len(people)
    if total < SHARE_MIN_MESSAGES:
        return {}
    return {
        sender: _measurement(
            "message_share",
            _round_half_up(Fraction(100 * count, total)),
            {"participant_messages": count, "total_messages": total},
        )
        for sender, count in Counter(message.sender for message in people).items()
    }


def _typical_length(people: list[Message]) -> dict[str, Measurement]:
    lengths: dict[str, list[int]] = defaultdict(list)
    for message in people:
        lengths[message.sender].append(len(message.content))  # Unicode code points, as stored
    measured = {}
    for sender, values in lengths.items():
        if len(values) >= LENGTH_MIN_MESSAGES:
            median = _median(values)
            measured[sender] = _measurement(
                "typical_length", _round_half_up(median), {"messages": len(values), "median_characters": _exact(median)}
            )
    return measured


def _sessions_started(people: list[Message], senders: list[str]) -> dict[str, Measurement]:
    gap = timedelta(minutes=SESSION_GAP_MINUTES)
    started: Counter[str] = Counter()
    previous = None
    for message in people:
        # A negative gap is never >= gap, so it never starts a session.
        if previous is None or message.timestamp - previous.timestamp >= gap:
            started[message.sender] += 1  # the session's first message decides who started it
        previous = message
    total = sum(started.values())
    if total < SESSIONS_MIN:
        return {}
    return {
        sender: _measurement(
            "sessions_started",
            _round_half_up(Fraction(100 * started[sender], total)),
            {"sessions_started": started[sender], "total_sessions": total, "gap_minutes": SESSION_GAP_MINUTES},
        )
        for sender in senders
    }


def _reply_time(people: list[Message], senders: list[str]) -> dict[str, Measurement]:
    turns: list[list] = []  # [sender, first time, last time]: a run of messages from one sender
    for message in people:
        if turns and turns[-1][0] == message.sender:
            turns[-1][2] = message.timestamp
        else:
            turns.append([message.sender, message.timestamp, message.timestamp])

    valid: dict[str, list[int]] = defaultdict(list)
    over_limit: Counter[str] = Counter()
    negative: Counter[str] = Counter()
    for before, after in zip(turns, turns[1:]):
        # From the last message of one turn to the first of the next, credited to the one replying.
        seconds = (after[1] - before[2]) // timedelta(seconds=1)
        replier = after[0]
        if seconds < 0:
            negative[replier] += 1
        elif seconds > REPLY_LIMIT_SECONDS:
            over_limit[replier] += 1
        else:
            valid[replier].append(seconds)

    measured = {}
    for sender in senders:
        replies = valid[sender]
        if len(replies) >= REPLIES_MIN:
            median = _median(replies)
            measured[sender] = _measurement(
                "reply_time",
                _round_half_up(median / 60),
                {
                    "valid_replies": len(replies),
                    "median_seconds": _exact(median),
                    "excluded_over_limit": over_limit[sender],
                    "excluded_negative": negative[sender],
                    "limit_seconds": REPLY_LIMIT_SECONDS,
                },
            )
    return measured


def _measurement(metric: str, value: int, sample: dict[str, Number]) -> Measurement:
    return Measurement(metric=metric, value=value, sample=sample, statement=statement(metric, value))


def _median(values: list[int]) -> Fraction:
    """The middle value; for an even count, the mean of the two middle values (exact)."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[middle])
    return Fraction(ordered[middle - 1] + ordered[middle], 2)


def _round_half_up(value: Fraction) -> int:
    return math.floor(value + Fraction(1, 2))


def _exact(value: Fraction) -> Number:
    """A median as JSON can hold it exactly: whole, or a half (which a float represents exactly)."""
    return value.numerator if value.denominator == 1 else float(value)


def _count(value: int, unit: str) -> str:
    return f"{value} {unit}" if value == 1 else f"{value} {unit}s"


def _duration(minutes: int) -> str:
    if minutes == 0:
        return "less than 1 minute"  # the median is under 30 seconds
    if minutes < 60:
        return _count(minutes, "minute")
    hours, rest = divmod(minutes, 60)
    return _count(hours, "hour") + (f" {_count(rest, 'minute')}" if rest else "")
