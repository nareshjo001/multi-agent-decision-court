"""Install test boundaries before collecting any module that imports the app."""
import os
import sys

import httpx
import pytest
import pytest_asyncio


SAFE_DB = "sqlite+aiosqlite:///:memory:"
if "app.config" in sys.modules:
    raise pytest.UsageError("Application loaded before test isolation")
for key, value in {"DATABASE_URL": SAFE_DB, "LLM_PROVIDER": "mock"}.items():
    if os.environ.get(key, value) != value:
        raise pytest.UsageError(f"Unsafe test configuration for {key}")
    os.environ[key] = value
os.environ["COURT_TESTING"] = "1"
for key in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "HUGGINGFACE_API_KEY", "OPENAI_BASE_URL"):
    os.environ.pop(key, None)


@pytest.fixture
def research_api(monkeypatch):
    """Opt in to historical API fixtures only in this isolated test process."""
    monkeypatch.setattr("app.services.provider_scope.RESEARCH_API", True)


@pytest_asyncio.fixture(autouse=True)
async def isolated_app(monkeypatch):
    from app.config import settings
    from app.models import database

    def offline(*args, **kwargs):
        raise AssertionError("Only in-process HTTP transports allowed in tests")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", offline)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    if settings.LLM_PROVIDER != "mock" or str(database.engine.url) != SAFE_DB:
        pytest.fail("Unsafe database or provider")
    yield
    await database.engine.dispose()
