"""How a newer WhatsApp export of a chat relates to the conversations already stored.

WhatsApp exports a chat in full every time, so a newer export of the same chat repeats the stored
messages and has the new ones at the end. A stored conversation is continued from its *tail block*:
its last 20 messages (all of them when it has fewer), found as one unbroken run in the export. Only
the messages after that run can be added; nothing before or inside it is ever written again.

Messages are compared by minute, sender and normalised text (normalise_text), so iOS seconds,
Unicode composition, direction marks and spacing make no difference. Stored text is never changed.

Rules, first match wins. "Confident" means exactly one conversation, found at exactly one place,
whose matched run has at least two distinct human senders (system messages are not senders). With
a detected date order, rules 5 to 6b only consider conversations that read dates the same way.

  5   Each conversation's tail as an exact run of the export.
        confident: nothing after it -> unchanged (no_new_messages); a new message looks identical
        to a stored one -> confirm (identical_looking); otherwise -> append automatically.
        One sender -> one_sided; found more than once -> ambiguous_position;
        in several conversations -> multiple_conversations
  6a  The export's own last 20 messages as an exact run inside a stored conversation.
        confident -> unchanged (older_export); anything else found -> no_safe_boundary
  6b  Each tail as a loose run (minute and sender only).
        confident and at most min(3, run length // 4) texts differ -> history_differs;
        anything else found -> no_safe_boundary
  6c  Date order detected: the conversations that read dates the other way, against the export
      read their way (only when every message still has a valid date).
        confident -> date_order_differs; anything else found -> no_safe_boundary
  6d  Same title, and at least half of the export's distinct senders take part -> possible_match
  6e  Nothing plausible -> create automatically

A "confirm" decision writes nothing: it offers choices, always ending with create_new. An explicit
request is checked against a freshly made decision (Decision.offered) before anything is written.

Pure Python: the stored conversations are read through Store, which the repository implements.
"""

import unicodedata
from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

from app.domain.entities import DateOrder, Message, ParsedChat
from app.domain.parsing.whatsapp import parse_whatsapp_chat

TAIL_LENGTH = 20
MAX_EXAMPLES = 5
_MINUTE = timedelta(minutes=1)
# Direction marks and isolates, the Arabic letter mark and a stray BOM: invisible, so never compared.
_INVISIBLE = dict.fromkeys(
    map(ord, "\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff")
)

Kind = Literal["create", "append", "unchanged", "confirm"]
Action = Literal["append", "append_including_identical", "create_new"]
Key = tuple[datetime, str | None, str]  # (minute, sender, text), normalised


class StoredMessage(Protocol):
    conversation_id: int
    position: int  # 0-based export order
    sent_at: datetime
    sender: str | None
    content: str


class StoredConversation(Protocol):
    id: int
    title: str
    date_order: str
    message_count: int


class Store(Protocol):
    """Read access to the importing user's stored conversations."""

    def conversations(self) -> Sequence[StoredConversation]: ...

    def tails(self, length: int) -> Mapping[int, Sequence[StoredMessage]]:
        """Each conversation's last `length` messages in position order, by conversation id."""
        ...

    def messages_between(
        self, start: datetime, end: datetime, conversation_id: int | None = None
    ) -> Sequence[StoredMessage]:
        """Messages with start <= sent_at < end, of one conversation or of all of them."""
        ...

    def run(self, conversation_id: int, first_position: int, length: int) -> Sequence[StoredMessage]:
        """Up to `length` messages of a conversation in position order, from first_position on."""
        ...

    def participants(self, conversation_id: int) -> Sequence[str]:
        """The distinct senders of a conversation; system messages have none."""
        ...


@dataclass(frozen=True, slots=True)
class Counts:
    parsed: int  # messages in the export
    already_imported: int | None = None  # export messages up to the end of the matched run
    changed_in_history: int | None = None  # in the run with a different text; the stored text is kept
    safe: int | None = None  # after the run and added (or offered): not identical-looking unless included
    skipped: int | None = None  # after the run and identical-looking: left out unless included


@dataclass(frozen=True, slots=True)
class Choice:
    """One way to resolve a confirmation. For the append actions `messages` is exactly what is written."""

    action: Action
    conversation: StoredConversation | None = None
    date_order: DateOrder | None = None  # how the dates of `messages` were read
    counts: Counts | None = None
    messages: tuple[Message, ...] = ()


CREATE_NEW = Choice("create_new")


@dataclass(frozen=True, slots=True)
class Decision:
    kind: Kind
    counts: Counts
    reason: str | None = None
    conversation: StoredConversation | None = None  # the target, or the only candidate
    examples: tuple[Message, ...] = ()  # up to MAX_EXAMPLES identical-looking new messages
    messages: tuple[Message, ...] = ()  # kind "append": what is written
    choices: tuple[Choice, ...] = ()  # kind "confirm"

    def offered(self, action: str, conversation_id: int | None, reason: str | None) -> Choice | None:
        """The choice an explicit request names, if this is still the same confirmation and offers it."""
        if self.kind != "confirm" or reason != self.reason:
            return None
        return next(
            (c for c in self.choices if c.action == action and _id(c.conversation) == conversation_id),
            None,
        )


@dataclass(frozen=True, slots=True)
class _Match:
    """A tail found at one place: the export's messages after it, split by the identical-looking check."""

    conversation: StoredConversation
    date_order: DateOrder
    after: tuple[Message, ...]
    safe: tuple[Message, ...]
    identical: tuple[Message, ...]
    counts: Counts


def normalise_text(text: str) -> str:
    """Text as compared: Unicode NFC, no direction marks, whitespace runs as one space, trimmed."""
    return " ".join(unicodedata.normalize("NFC", text).translate(_INVISIBLE).split())


def normalise_name(name: str) -> str:
    """A sender or title as compared for participants and titles: normalised and case-folded."""
    return normalise_text(name).casefold()


def decide(
    chat: ParsedChat, store: Store, *, title: str, text: str, date_order: DateOrder | None
) -> Decision:
    """How to import `chat`, parsed from `text` with the request's date order (None: detected).

    `title` is the title a new conversation would get. The chat has at least one message.
    """
    counts = Counts(parsed=len(chat.messages))
    conversations = {c.id: c for c in store.conversations()}
    tails = {cid: _stored_keys(tail) for cid, tail in store.tails(TAIL_LENGTH).items() if tail}
    reading = chat.detected_date_order
    same = {
        cid: keys for cid, keys in tails.items()
        if date_order is not None or conversations[cid].date_order == reading
    }
    keys = _parsed_keys(chat.messages)

    exact = _exact_runs(keys, same)  # 5
    if exact:
        return _continue(exact, chat.messages, reading, conversations, same, store, counts)

    older = [(cid, run) for cid, run in _older_runs(keys, store) if cid in same]  # 6a
    if len(older) == 1 and _two_senders(older[0][1]):
        done = replace(counts, already_imported=counts.parsed, changed_in_history=0, safe=0, skipped=0)
        return Decision("unchanged", done, "older_export", conversations[older[0][0]])
    if older:
        return _ask("no_safe_boundary", counts)

    loose = _loose_runs(keys, same)  # 6b
    if len(loose) == 1:
        cid, end, differences = loose[0]
        if differences <= min(3, len(same[cid]) // 4) and _two_senders(same[cid]):
            match = _match(chat.messages, end, conversations[cid], reading, store, differences)
            return _ask("history_differs", match.counts, match, _append_choices(match))
    if loose:
        return _ask("no_safe_boundary", counts)

    other = {cid: keys for cid, keys in tails.items() if cid not in same}  # 6c
    if date_order is None and other:
        decision = _other_reading(chat, text, other, conversations, store, counts)
        if decision is not None:
            return decision

    candidates = _possible_matches(chat, title, conversations.values(), store)  # 6d
    if candidates:
        return _ask("possible_match", counts, conversation=candidates[0] if len(candidates) == 1 else None)
    return Decision("create", counts)  # 6e


def _continue(
    exact: dict[int, list[int]],
    messages: Sequence[Message],
    reading: DateOrder,
    conversations: Mapping[int, StoredConversation],
    tails: Mapping[int, list[Key]],
    store: Store,
    counts: Counts,
) -> Decision:
    """Rule 5: tails found as exact runs (`exact`: conversation id -> where each run ends)."""
    if len(exact) > 1:
        options = [
            choice
            for cid, ends in exact.items()
            if len(ends) == 1 and _two_senders(tails[cid])
            for choice in _append_choices(_match(messages, ends[0], conversations[cid], reading, store))
        ]
        return _ask("multiple_conversations", counts, choices=options)
    [(cid, ends)] = exact.items()
    if len(ends) > 1:
        return _ask("ambiguous_position", counts, conversation=conversations[cid])
    match = _match(messages, ends[0], conversations[cid], reading, store)
    if not _two_senders(tails[cid]):
        return _ask("one_sided", match.counts, match, _append_choices(match))
    if not match.after:
        return Decision("unchanged", match.counts, "no_new_messages", match.conversation)
    if match.identical:
        return _ask("identical_looking", match.counts, match, _append_choices(match, including=True))
    return Decision("append", match.counts, conversation=match.conversation, messages=match.safe)


def _other_reading(
    chat: ParsedChat,
    text: str,
    tails: Mapping[int, list[Key]],
    conversations: Mapping[int, StoredConversation],
    store: Store,
    counts: Counts,
) -> Decision | None:
    """Rule 6c: the export read like the conversations that read dates the other way."""
    reading: DateOrder = "month_first" if chat.detected_date_order == "day_first" else "day_first"
    other = parse_whatsapp_chat(text, reading)
    if len(other.messages) != len(chat.messages):
        return None  # some dates don't exist when read that way, so the export isn't written that way
    exact = _exact_runs(_parsed_keys(other.messages), tails)
    if len(exact) == 1:
        [(cid, ends)] = exact.items()
        if len(ends) == 1 and _two_senders(tails[cid]):
            match = _match(other.messages, ends[0], conversations[cid], reading, store)
            return _ask("date_order_differs", match.counts, match, _append_choices(match))
    return _ask("no_safe_boundary", counts) if exact else None


def _possible_matches(
    chat: ParsedChat, title: str, conversations: Iterable[StoredConversation], store: Store
) -> list[StoredConversation]:
    """Rule 6d: the same title, and 2 * M >= E for the export's E distinct senders, M of whom take
    part in the conversation. Names and titles are compared with normalise_name."""
    senders = {normalise_name(m.sender) for m in chat.messages if m.sender is not None}
    wanted = normalise_name(title)
    return [
        c
        for c in sorted(conversations, key=lambda c: c.id)
        if normalise_name(c.title) == wanted
        and 2 * len(senders & {normalise_name(name) for name in store.participants(c.id)}) >= len(senders)
    ]


def _match(
    messages: Sequence[Message],
    end: int,
    conversation: StoredConversation,
    reading: DateOrder,
    store: Store,
    changed: int = 0,
) -> _Match:
    after = tuple(messages[end:])
    safe, identical = _split(after, conversation.id, store)
    counts = Counts(len(messages), end, changed, len(safe), len(identical))
    return _Match(conversation, reading, after, safe, identical, counts)


def _split(
    after: tuple[Message, ...], conversation_id: int, store: Store
) -> tuple[tuple[Message, ...], tuple[Message, ...]]:
    """(safe, identical-looking): identical-looking means a stored message of the conversation has
    the same minute, sender and text. One lookup, over the minutes the new messages span."""
    if not after:
        return (), ()
    keys = _parsed_keys(after)
    start, end = min(k[0] for k in keys), max(k[0] for k in keys) + _MINUTE
    stored = set(_stored_keys(store.messages_between(start, end, conversation_id)))
    safe = tuple(m for m, k in zip(after, keys) if k not in stored)
    identical = tuple(m for m, k in zip(after, keys) if k in stored)
    return safe, identical


def _append_choices(match: _Match, *, including: bool = False) -> list[Choice]:
    """Add the safe messages; with `including`, also add everything, identical-looking ones too."""
    choices = []
    if match.safe:
        choices.append(Choice("append", match.conversation, match.date_order, match.counts, match.safe))
    if including and match.identical:
        counts = replace(match.counts, safe=len(match.after), skipped=0)
        choices.append(
            Choice("append_including_identical", match.conversation, match.date_order, counts, match.after)
        )
    return choices


def _ask(
    reason: str,
    counts: Counts,
    match: _Match | None = None,
    choices: Sequence[Choice] = (),
    conversation: StoredConversation | None = None,
) -> Decision:
    return Decision(
        "confirm",
        counts,
        reason,
        conversation=match.conversation if match else conversation,
        examples=match.identical[:MAX_EXAMPLES] if match else (),
        choices=(*choices, CREATE_NEW),
    )


# ---------- finding runs ----------

def _exact_runs(keys: list[Key], tails: Mapping[int, list[Key]]) -> dict[int, list[int]]:
    """Conversation id -> the export index just after every place its tail occurs exactly."""
    starts = _index(keys)
    found = {}
    for cid in sorted(tails):
        ends = _ends(keys, tails[cid], starts)
        if ends:
            found[cid] = ends
    return found


def _loose_runs(keys: list[Key], tails: Mapping[int, list[Key]]) -> list[tuple[int, int, int]]:
    """(conversation id, end, how many texts differ) wherever a tail occurs by minute and sender."""
    loose = [key[:2] for key in keys]
    starts = _index(loose)
    found = []
    for cid in sorted(tails):
        run = tails[cid]
        for end in _ends(loose, [key[:2] for key in run], starts):
            found.append((cid, end, sum(a != b for a, b in zip(keys[end - len(run):end], run))))
    return found


def _older_runs(keys: list[Key], store: Store) -> list[tuple[int, list[Key]]]:
    """(conversation id, run) wherever the export's own last messages occur in a stored conversation."""
    last = keys[-TAIL_LENGTH:]
    first = last[0]
    found = []
    for message in store.messages_between(first[0], first[0] + _MINUTE):
        if _stored_key(message) == first:
            run = _stored_keys(store.run(message.conversation_id, message.position, len(last)))
            if run == last:
                found.append((message.conversation_id, run))
    return found


def _index(keys: Sequence[Hashable]) -> dict[Hashable, list[int]]:
    starts: dict[Hashable, list[int]] = defaultdict(list)
    for i, key in enumerate(keys):
        starts[key].append(i)
    return starts


def _ends(keys: list, run: list, starts: Mapping[Hashable, list[int]]) -> list[int]:
    """The index just after every place `run` occurs as consecutive items of `keys`."""
    return [i + len(run) for i in starts.get(run[0], ()) if keys[i:i + len(run)] == run]


# ---------- keys ----------

def _key(sent_at: datetime, sender: str | None, content: str) -> Key:
    minute = sent_at.replace(second=0, microsecond=0)
    return minute, None if sender is None else normalise_text(sender), normalise_text(content)


def _parsed_keys(messages: Iterable[Message]) -> list[Key]:
    return [_key(m.timestamp, m.sender, m.content) for m in messages]


def _stored_key(message: StoredMessage) -> Key:
    return _key(message.sent_at, message.sender, message.content)


def _stored_keys(messages: Iterable[StoredMessage]) -> list[Key]:
    return [_stored_key(m) for m in messages]


def _two_senders(keys: Iterable[Key]) -> bool:
    """At least two distinct human senders, compared like names."""
    return len({sender.casefold() for _, sender, _ in keys if sender is not None}) >= 2


def _id(conversation: StoredConversation | None) -> int | None:
    return None if conversation is None else conversation.id
