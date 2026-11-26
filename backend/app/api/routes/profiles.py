from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.schemas.conversations import Participant
from app.api.schemas.errors import UNAUTHORIZED, error_response
from app.api.schemas.profiles import Fact, Measurement, NoteCreate, NoteUpdate, ParticipantUpdate, Profile
from app.infrastructure.models import User
from app.services import profile_service

router = APIRouter(prefix="/api/conversations")

# OpenAPI documentation of the error responses; it does not change what the endpoints do.
CONVERSATION_NOT_FOUND = {
    404: error_response(
        "No such conversation, or it belongs to another user (the two look the same).", profile_service.NOT_FOUND
    )
}
PARTICIPANT_NOT_FOUND = {
    404: error_response(
        "No such conversation (or it belongs to another user), or no such participant in it.",
        profile_service.PARTICIPANT_NOT_FOUND,
    )
}
FACT_CHANGED = {
    409: error_response(
        "The note is not a current version of one of your notes in this conversation: it was edited or "
        "deleted meanwhile, or never existed there. Nothing was changed; reload it.",
        profile_service.FACT_CHANGED,
    )
}
MEASURED_OR_INVALID = {
    422: {
        "description": (
            "A measured fact, which cannot be edited or deleted (`detail` is a message); or the request is "
            "invalid, e.g. a field that cannot change (`detail` is FastAPI's list of validation errors)."
        ),
        "content": {
            "application/json": {
                "schema": {
                    "anyOf": [
                        {"$ref": "#/components/schemas/ErrorResponse"},
                        {"$ref": "#/components/schemas/HTTPValidationError"},
                    ]
                },
                "example": {"detail": profile_service.MEASURED_READ_ONLY},
            }
        },
    }
}


@router.patch(
    "/{conversation_id}/participants/{participant_id}",
    responses={
        **UNAUTHORIZED, **PARTICIPANT_NOT_FOUND,
        409: error_response(
            "Another \"You are\" choice for this conversation was saved at the same time.", profile_service.SELF_CHANGED
        ),
    },
)
def update_participant(
    conversation_id: int,
    participant_id: int,
    body: ParticipantUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[Participant]:
    """Save or clear "You are". Returns the conversation's participants as the change left them."""
    participants = profile_service.set_self(db, user.id, conversation_id, participant_id, body.is_self)
    return [Participant.model_validate(participant) for participant in participants]


@router.get("/{conversation_id}/profile", responses={**UNAUTHORIZED, **CONVERSATION_NOT_FOUND})
def get_relationship_profile(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Profile:
    """The relationship profile: the user's notes about the conversation as a whole."""
    return Profile.from_view(profile_service.get_profile(db, user.id, conversation_id))


@router.get("/{conversation_id}/participants/{participant_id}/profile", responses={**UNAUTHORIZED, **PARTICIPANT_NOT_FOUND})
def get_participant_profile(
    conversation_id: int,
    participant_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Profile:
    """A participant's profile: measured facts and the user's notes."""
    return Profile.from_view(profile_service.get_profile(db, user.id, conversation_id, participant_id))


@router.post(
    "/{conversation_id}/profile/facts",
    status_code=status.HTTP_201_CREATED,
    responses={**UNAUTHORIZED, **CONVERSATION_NOT_FOUND},
)
def add_relationship_note(
    conversation_id: int,
    body: NoteCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Fact:
    view = profile_service.add_note(
        db, user.id, conversation_id, None, category=body.category, setting=body.setting, statement=body.statement
    )
    return Fact.from_view(view)


@router.post(
    "/{conversation_id}/participants/{participant_id}/profile/facts",
    status_code=status.HTTP_201_CREATED,
    responses={**UNAUTHORIZED, **PARTICIPANT_NOT_FOUND},
)
def add_participant_note(
    conversation_id: int,
    participant_id: int,
    body: NoteCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Fact:
    view = profile_service.add_note(
        db, user.id, conversation_id, participant_id,
        category=body.category, setting=body.setting, statement=body.statement,
    )
    return Fact.from_view(view)


@router.patch(
    "/{conversation_id}/profile-facts/{fact_id}",
    responses={**UNAUTHORIZED, **CONVERSATION_NOT_FOUND, **FACT_CHANGED, **MEASURED_OR_INVALID},
)
def edit_note(
    conversation_id: int,
    fact_id: int,
    body: NoteUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Fact:
    """Edit the current version of a note: a new version replaces it and the old one is kept as history.
    An edit that changes nothing returns the current version."""
    return Fact.from_view(profile_service.edit_note(db, user.id, conversation_id, fact_id, body.changes()))


@router.delete(
    "/{conversation_id}/profile-facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**UNAUTHORIZED, **CONVERSATION_NOT_FOUND, **FACT_CHANGED, **MEASURED_OR_INVALID},
)
def delete_note(
    conversation_id: int,
    fact_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Delete the current version of a note together with its whole history."""
    profile_service.delete_note(db, user.id, conversation_id, fact_id)


@router.get(
    "/{conversation_id}/profile-facts/{fact_id}/history",
    responses={
        **UNAUTHORIZED,
        404: error_response(
            "No such conversation (or it belongs to another user), or no such fact in it.",
            profile_service.FACT_NOT_FOUND,
        ),
    },
)
def get_fact_history(
    conversation_id: int,
    fact_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[Fact]:
    """Every version, newest first. For a measured fact, every value its participant and metric had."""
    return [Fact.from_view(view) for view in profile_service.fact_history(db, user.id, conversation_id, fact_id)]


@router.post(
    "/{conversation_id}/profile/measured-facts/refresh",
    responses={**UNAUTHORIZED, **CONVERSATION_NOT_FOUND},
)
def refresh_measured_facts(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Measurement:
    """Recalculate the measured facts from the conversation's messages, when they are out of date.
    Calling it again when they are up to date writes nothing."""
    return Measurement.from_status(profile_service.refresh_measured(db, user.id, conversation_id))
