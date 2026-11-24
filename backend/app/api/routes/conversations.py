from fastapi import APIRouter, Depends, Form, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.schemas.conversations import (
    ConversationDetail,
    ConversationSummary,
    ImportReason,
    ImportResponse,
    MessagePage,
)
from app.api.schemas.errors import UNAUTHORIZED, error_response
from app.domain.continuity import Action
from app.domain.entities import DateOrder
from app.infrastructure.models import User
from app.services import conversation_service

router = APIRouter(prefix="/api/conversations")

# OpenAPI documentation of the error responses; it does not change what the endpoints do.
NOT_FOUND = {
    404: error_response(
        "No such conversation, or it belongs to another user (the two look the same).",
        conversation_service.NOT_FOUND,
    )
}
IMPORT_RESPONSES = {
    201: {"description": "A new conversation was created (`status`: `created`)."},
    200: {
        "model": ImportResponse,
        "description": (
            "Nothing new was created: new messages were added to an existing conversation "
            "(`appended`), the export had nothing new (`unchanged`), or the user must choose first "
            "(`needs_confirmation`: send the file again with `action` and the other fields from one "
            "of `choices`)."
        ),
    },
    **UNAUTHORIZED,
    404: error_response(
        "A confirmation names a conversation that does not exist or belongs to another user.",
        conversation_service.NOT_FOUND,
    ),
    409: error_response(
        "This user already imported the same file; or a confirmation no longer matches what a fresh "
        "check decides (another file, or the conversations changed): check the file again.",
        conversation_service.ALREADY_IMPORTED,
    ),
    413: error_response("The file is larger than 5 MB.", "The file is larger than 5 MB."),
    422: {
        "description": (
            "The upload is not a usable chat export (`detail` is a message), or a form field is "
            "missing or invalid (`detail` is FastAPI's list of validation errors)."
        ),
        "content": {
            "application/json": {
                "schema": {
                    "anyOf": [
                        {"$ref": "#/components/schemas/ErrorResponse"},
                        {"$ref": "#/components/schemas/HTTPValidationError"},
                    ]
                },
                "example": {"detail": "The file is empty."},
            }
        },
    },
}


@router.post("/import", status_code=status.HTTP_201_CREATED, responses=IMPORT_RESPONSES)
def import_conversation(
    response: Response,
    file: UploadFile,
    date_order: DateOrder | None = Form(default=None),  # leave out to detect it from the file
    # A confirmation of a needs_confirmation answer; leave all of these out for a normal import.
    action: Action | None = Form(default=None),
    expected_file_hash: str | None = Form(default=None, max_length=64),
    expected_reason: ImportReason | None = Form(default=None),
    conversation_id: int | None = Form(default=None, ge=1),  # append actions only
    expected_new_count: int | None = Form(default=None, ge=0),  # append actions only
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ImportResponse:
    # shortcut: FastAPI receives the whole request body before this point; a deployed server
    # must also cap request bodies at the reverse proxy or web server.
    data = file.file.read(conversation_service.MAX_IMPORT_BYTES + 1)
    result = conversation_service.import_whatsapp_export(
        db,
        user_id=user.id,
        filename=file.filename,
        data=data,
        date_order=date_order,
        action=action,
        expected_file_hash=expected_file_hash,
        expected_reason=expected_reason,
        conversation_id=conversation_id,
        expected_new_count=expected_new_count,
    )
    if result.status != "created":
        response.status_code = status.HTTP_200_OK
    return ImportResponse.from_result(result)


@router.get("", responses=UNAUTHORIZED)
def list_conversations(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ConversationSummary]:
    return [
        ConversationSummary.model_validate(conversation)
        for conversation in conversation_service.list_conversations(db, user.id)
    ]


@router.get("/{conversation_id}", responses={**UNAUTHORIZED, **NOT_FOUND})
def get_conversation(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationDetail:
    overview = conversation_service.get_conversation_detail(db, user.id, conversation_id)
    return ConversationDetail.from_overview(overview)


@router.get("/{conversation_id}/messages", responses={**UNAUTHORIZED, **NOT_FOUND})
def get_messages(
    conversation_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessagePage:
    page = conversation_service.get_message_page(
        db, user.id, conversation_id, offset=offset, limit=limit
    )
    return MessagePage.from_slice(page, offset=offset, limit=limit)


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def delete_conversation(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    conversation_service.delete_conversation(db, user.id, conversation_id)
