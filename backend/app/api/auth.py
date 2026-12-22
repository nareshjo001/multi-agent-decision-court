"""
Authentication and User Profile Endpoints.
Implements Module 1 (User & Authentication).
"""

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.db_models import CaseDB
from pydantic import BaseModel

from app.schemas.enums import UserRole

router = APIRouter(prefix="/api/auth", tags=["Auth"])


LOCAL_OWNER = "local-demo"
LOCAL_ORG = "default_org"


def local_cases():
    # Pre-run SQLite cases used the anonymous owner in the default organization.
    return select(CaseDB).where(
        CaseDB.organization_id == LOCAL_ORG,
        CaseDB.created_by.in_((LOCAL_OWNER, "anonymous")),
    )


async def require_case(db: AsyncSession, case_id: str) -> CaseDB:
    case = await db.scalar(local_cases().where(CaseDB.case_id == case_id))
    if case is None:
        raise HTTPException(404, "Case not found.")
    return case


class UserProfileResponse(BaseModel):
    authenticated: bool = False
    user_id: str
    email: str
    name: str
    role: UserRole
    organization_id: str


@router.get("/me", response_model=UserProfileResponse)
async def get_current_user():
    """
    Local demonstration only. No identity has been authenticated.
    """
    return UserProfileResponse(
        user_id=LOCAL_OWNER,
        email="demo@localhost.invalid",
        name="Local demo",
        role=UserRole.ANALYST,
        organization_id=LOCAL_ORG,
    )
