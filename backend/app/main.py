"""
Main FastAPI Application Entrypoint.
Implements Module 40 (API Design), Module 43 (Backend Structure), and Database Lifespan.
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from app.api import auth
from fastapi.responses import JSONResponse
from app.services.provider_scope import describe
from app.models.runs import recover_abandoned
from fastapi.middleware.cors import CORSMiddleware

from app.config import DEMO_ORIGINS, settings
from app.models.database import init_db
from app.api.cases import router as cases_router
from app.api.court import router as court_router
from app.api.audit import router as audit_router
from app.api.auth import router as auth_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.validate_setup()
    auth.sessions.clear()
    auth.attempts.clear()
    await init_db()
    await recover_abandoned()
    try:
        yield
    finally:
        auth.sessions.clear()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Domain-Independent Agentic AI Decision Validation Platform",
    lifespan=lifespan,
)


@app.middleware("http")
async def access_boundary(request: Request, call_next):
    global active_requests, active_reviews
    if not auth.shared():
        if not auth.trusted(request):
            return JSONResponse({"detail": "Unsupported origin"}, status_code=403)
        return await call_next(request)

    response = None
    account = None
    context = None
    admitted = heavy = False
    try:
        if not auth.trusted(request):
            raise HTTPException(403, "Unsupported origin")
        path = request.scope["path"]
        if path != "/api/auth/login":
            entry = auth.authenticate(request)
            account = entry.account
            context = auth.current.set(account)
        review = path.rstrip("/").endswith(("/court/start", "/what-if"))
        if active_requests >= 16 or (review and active_reviews >= 2):
            raise HTTPException(429, "Service busy. Retry shortly.")
        admitted, heavy = True, review
        active_requests += 1
        active_reviews += int(heavy)
        if request.method != "GET":
            limit = 4096 if path == "/api/auth/login" else 2304 * 1024
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413, "Request too large.")
                body.extend(chunk)
            # Replay the bounded bytes to FastAPI, including multipart parsing.
            request._body = bytes(body)
            if account:
                auth.authenticate(request)  # A slow upload may outlive its session.
        response = await call_next(request)
        if account and path != "/api/auth/logout":
            auth.authenticate(request)
        if response.status_code == 422:
            raise HTTPException(422, "Check the submitted fields and limits.")
    except HTTPException as exc:
        response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception as exc:
        # Do not send user input or SQL parameters into server error logs.
        auth.log.error("operation=request_failed type=%s", type(exc).__name__)
        response = JSONResponse({"detail": "Request failed."}, status_code=500)
    finally:
        if admitted:
            active_requests -= 1
            active_reviews -= int(heavy)
        if context is not None:
            auth.current.reset(context)
        auth.log.info("actor=%s org=%s operation=%s status=%s",
                      account.user_id if account else "-", account.organization_id if account else "-",
                      getattr(request.scope.get("endpoint"), "__name__", "denied"),
                      response.status_code if response else 500)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


active_requests = active_reviews = 0

if not auth.shared():
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(DEMO_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Idempotency-Key"],
    )

# Include Routers
app.include_router(auth_router)
app.include_router(cases_router)
app.include_router(court_router)
app.include_router(audit_router)


@app.get("/api/health")
async def health_check():
    return {
        "status": "healthy",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "provider_scope": describe(),
        "llm_provider": settings.LLM_PROVIDER,
        "llm_model": settings.LLM_MODEL,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
