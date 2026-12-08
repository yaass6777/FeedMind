"""The category catalog: ``/categories``."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.category import CategoryPublic
from app.schemas.response import DataResponse, error_responses
from app.services import category as category_service

router = APIRouter(prefix="/categories", tags=["categories"])


@router.get(
    "",
    response_model=DataResponse[list[CategoryPublic]],
    responses=error_responses(401),
)
def list_categories(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[list[CategoryPublic]]:
    """Every category, ordered by id. Not paginated: the catalog is small."""
    categories = category_service.list_categories(db)
    return DataResponse(data=[CategoryPublic.model_validate(c) for c in categories])
