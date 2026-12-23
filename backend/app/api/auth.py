"""Single-worker, operator-provisioned identities. Never trust a client-supplied role or org."""
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import logging
from pathlib import Path
import secrets
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.db_models import CaseAccessDB, CaseDB

router = APIRouter(prefix="/api/auth", tags=["Auth"])
log = logging.getLogger("court.access")
LOCAL_OWNER = "local-demo"
LOCAL_ORG = "default_org"
COOKIE = "__Host-court"
IDENTIFIER = r"^[A-Za-z0-9_-]{1,64}$"


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    user_id: str = Field(pattern=IDENTIFIER)
    organization_id: str = Field(pattern=IDENTIFIER)
    role: Literal["ANALYST", "REVIEWER"]
    key_digest: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)


def directory() -> dict[str, Account]:
    try:
        path = Path(settings.COURT_DIRECTORY)
        if not path.is_absolute() or path.stat().st_size > 65536:
            raise ValueError()
        rows = TypeAdapter(list[Account]).validate_json(path.read_bytes())
        accounts = {a.user_id: a for a in rows}
        if (not rows or len(accounts) != len(rows) or len({a.key_digest for a in rows}) != len(rows)
                or any(a.organization_id == LOCAL_ORG or a.user_id in {LOCAL_OWNER, "anonymous"} for a in rows)):
            raise ValueError()
        return accounts
    except (OSError, ValueError):
        raise HTTPException(503, "Identity service unavailable.") from None


def shared():
    return settings.ACCESS_MODE == "shared"


def validate_setup():
    if shared():
        import re
        if (not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", settings.COURT_ORIGIN)
                or settings.DEBUG or settings.LLM_PROVIDER != "mock" or settings.LLM_ALLOW_FALLBACK
                or settings.DATABASE_URL == "sqlite+aiosqlite:///./court.db"):
            raise RuntimeError("Shared mode requires one HTTPS origin, dedicated storage, mock only and debug off.")
        directory()
        log.setLevel(logging.INFO)
        if not log.hasHandlers():
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s court.access %(message)s"))
            log.addHandler(handler)
    elif settings.COURT_DIRECTORY or settings.COURT_ORIGIN:
        raise RuntimeError("Set ACCESS_MODE=shared for a configured identity directory or origin.")


def trusted(connection):
    origins = connection.headers.getlist("origin")
    if not shared():
        from app.config import DEMO_ORIGINS
        host = connection.headers.get("host")
        if host and connection.url.hostname not in {"localhost", "127.0.0.1", "::1", "test", "testserver"}:
            return False
        return ((not connection.client or connection.client.host in {"127.0.0.1", "::1", "testclient"})
                and (not origins and connection.scope["type"] == "http" or
                     len(origins) == 1 and origins[0] in DEMO_ORIGINS))
    return (connection.scope["scheme"] in {"https", "wss"}
            and connection.headers.getlist("host") == [settings.COURT_ORIGIN.removeprefix("https://")]
            and (origins == [settings.COURT_ORIGIN] or
                 (not origins and connection.scope.get("method") == "GET")))


@dataclass(frozen=True)
class Session:
    account: Account
    expires: float
    context: str


demo = Account(user_id=LOCAL_OWNER, organization_id=LOCAL_ORG, role="ANALYST", key_digest="0" * 64)
current: ContextVar[Account | None] = ContextVar("account", default=None)
sessions: dict[str, Session] = {}
attempts: deque[float] = deque()


def actor():
    if not shared():
        return demo
    account = current.get()
    if not account:
        raise HTTPException(401, "Sign in required.")
    return account


def digest(value):
    return sha256(value.encode()).hexdigest()


def authenticate(connection):
    key = digest(connection.cookies.get(COOKIE, ""))
    entry = sessions.get(key)
    if (not entry or entry.expires <= monotonic()
            or directory().get(entry.account.user_id) != entry.account):
        sessions.pop(key, None)
        raise HTTPException(401, "Sign in required.")
    # Prevent stale tabs posting a previous user's draft after a new sign-in.
    supplied = connection.headers.get("x-court-context")
    if (connection.scope.get("method") == "POST" or supplied is not None) and supplied != entry.context:
        raise HTTPException(401, "Reload your session.")
    return entry


def managed_cases():
    return select(CaseDB).join(CaseAccessDB, CaseAccessDB.case_id == CaseDB.case_id).where(
        CaseAccessDB.organization_id == CaseDB.organization_id, CaseAccessDB.owner_id == CaseDB.created_by,
        CaseDB.organization_id != LOCAL_ORG, CaseDB.created_by.not_in((LOCAL_OWNER, "anonymous")))


def case_scope(*, review=False):
    if not shared():
        return select(CaseDB).where(CaseDB.organization_id == LOCAL_ORG,
                                    CaseDB.created_by.in_((LOCAL_OWNER, "anonymous")))
    user = actor()
    query = managed_cases().where(CaseDB.organization_id == user.organization_id)
    if review and user.role == "REVIEWER":
        return query.where(CaseAccessDB.reviewer_id == user.user_id, CaseDB.state == "VERDICT_READY")
    if not review and user.role == "ANALYST":
        return query.where(CaseDB.created_by == user.user_id)
    raise HTTPException(403, "Access denied.")


async def require_case(db: AsyncSession, case_id: str, *, review=False) -> CaseDB:
    case = await db.scalar(case_scope(review=review).where(CaseDB.case_id == case_id))
    if case is None:
        raise HTTPException(404, "Case not found.")
    return case


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(pattern=IDENTIFIER)
    access_key: SecretStr = Field(min_length=43, max_length=43)


@router.post("/login")
async def login(req: Login, request: Request, response: Response):
    if not shared():
        raise HTTPException(404)
    now = monotonic()
    while attempts and attempts[0] <= now - 60:
        attempts.popleft()
    if len(attempts) >= 30:
        raise HTTPException(429, "Try again later.")
    attempts.append(now)
    account = directory().get(req.user_id)
    if not secrets.compare_digest(digest(req.access_key.get_secret_value()), (account or demo).key_digest) or not account:
        raise HTTPException(401, "Sign in failed.")
    sessions.pop(digest(request.cookies.get(COOKIE, "")), None)
    for key, entry in list(sessions.items()):
        if entry.expires <= now:
            del sessions[key]
    if len(sessions) >= 64:
        raise HTTPException(429, "Session capacity reached.")
    lifetime = settings.SESSION_MINUTES * 60
    token = secrets.token_urlsafe(32)
    sessions[digest(token)] = Session(account, now + lifetime, secrets.token_urlsafe(16))
    response.set_cookie(COOKIE, token, max_age=lifetime, secure=True, httponly=True, samesite="strict", path="/")
    log.info("login actor=%s org=%s", account.user_id, account.organization_id)
    return {"authenticated": True}


@router.post("/logout")
async def logout(request: Request, response: Response):
    sessions.pop(digest(request.cookies.get(COOKIE, "")), None)
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return {"authenticated": False}


@router.get("/me")
async def get_current_user(request: Request):
    profile = actor().model_dump(exclude={"key_digest"})
    if shared():
        entry = authenticate(request)
        return dict(profile, authenticated=True, context=entry.context,
                    remaining_seconds=max(0, int(entry.expires - monotonic())))
    return dict(profile, authenticated=False, email="demo@localhost.invalid", name="Local demo")
