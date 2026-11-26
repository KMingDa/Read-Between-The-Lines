from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints, model_validator

from app.api.schemas.conversations import ConversationRef, Participant
from app.services.profile_service import FactView, MeasurementStatus, ProfileView

Category = Literal["communication_preference", "interaction_pattern", "background", "relationship_context"]
Setting = Literal["online", "in_person", "general"]
Source = Literal["chat_observed", "user_provided"]  # measured from the chat, or written by the user
FactStatus = Literal["active", "superseded", "retired"]
Metric = Literal["message_share", "typical_length", "sessions_started", "reply_time"]
# Leading and trailing spaces are removed first; then 1 to 500 characters.
Statement = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ParticipantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_self: StrictBool  # true: this participant is "You are" (any previous choice is cleared)


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    setting: Setting
    statement: Statement


class NoteUpdate(BaseModel):
    """Only these can change; leave a field out to keep it. Any other field, or null, is a 422."""

    model_config = ConfigDict(extra="forbid")

    category: Category | None = None
    setting: Setting | None = None
    statement: Statement | None = None

    @model_validator(mode="after")
    def no_nulls(self) -> Self:
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Leave a field out to keep it; it cannot be null.")
        return self

    def changes(self) -> dict[str, str]:
        return {field: getattr(self, field) for field in self.model_fields_set}


class Fact(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    participant_id: int | None  # null: about the relationship
    source: Source
    category: Category
    setting: Setting
    statement: str
    status: FactStatus  # a profile shows active versions; history also superseded and retired ones
    metric: Metric | None  # chat_observed only, like method, value, sample and basis_message_count
    method: int | None  # the method version that produced the value
    value: int | None  # whole percent, characters or minutes
    sample: dict[str, Any] | None  # the counts behind the value; see the README for each metric
    basis_message_count: int | None  # the conversation's messages when it was last confirmed
    created_at: datetime  # a real instant: when this version was created
    updated_at: datetime  # when it last changed status, or (measured) was last confirmed
    has_history: bool  # older versions exist

    @classmethod
    def from_view(cls, view: FactView) -> Self:
        return cls.model_validate(view)


class Measurement(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    message_count: int  # the conversation's messages now
    measured_message_count: int | None  # what the measured facts cover; null until measured
    method: int  # the current method version
    out_of_date: bool  # true: call POST .../profile/measured-facts/refresh

    @classmethod
    def from_status(cls, status: MeasurementStatus) -> Self:
        return cls.model_validate(status)


class Profile(BaseModel):
    conversation: ConversationRef
    participant: Participant | None  # null: the relationship profile
    participants: list[Participant]  # everyone in the conversation, most messages first
    measurement: Measurement
    measured_facts: list[Fact]  # participant profiles only, in a fixed metric order
    notes: list[Fact]  # the user's own, newest first

    @classmethod
    def from_view(cls, view: ProfileView) -> Self:
        return cls(
            conversation=ConversationRef.model_validate(view.conversation),
            participant=None if view.participant is None else Participant.model_validate(view.participant),
            participants=[Participant.model_validate(participant) for participant in view.participants],
            measurement=Measurement.from_status(view.measurement),
            measured_facts=[Fact.from_view(fact) for fact in view.measured],
            notes=[Fact.from_view(fact) for fact in view.notes],
        )
