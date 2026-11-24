from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.schemas.errors import UNAUTHORIZED
from app.api.schemas.imports import ImportHistoryPage
from app.infrastructure.models import User
from app.services import conversation_service

router = APIRouter(prefix="/api/imports")


@router.get("", responses=UNAUTHORIZED)
def list_imports(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ImportHistoryPage:
    """The signed-in user's import attempts, newest first."""
    page = conversation_service.list_import_history(db, user.id, offset=offset, limit=limit)
    return ImportHistoryPage.from_page(page, offset=offset, limit=limit)
