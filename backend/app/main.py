"""
Main FastAPI Application Entrypoint.
Implements Module 40 (API Design), Module 43 (Backend Structure), and Database Lifespan.
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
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
    # Startup: Initialize Database Tables
    await init_db()
    await recover_abandoned()
    yield
    # Shutdown: Clean up resources


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Domain-Independent Agentic AI Decision Validation Platform",
    lifespan=lifespan,
)


@app.middleware("http")
async def local_browser_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin not in DEMO_ORIGINS:
        return JSONResponse({"detail": "Unsupported origin"}, status_code=403)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(DEMO_ORIGINS),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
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
