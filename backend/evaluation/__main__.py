"""Dedicated CLI. Prevent importing local provider credentials or a persistent database."""
import os

os.environ.update(COURT_TESTING="1", DATABASE_URL="sqlite+aiosqlite:///:memory:", LLM_PROVIDER="mock")
for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENROUTER_API_KEY", "HUGGINGFACE_API_KEY"):
    os.environ.pop(name, None)

from .runner import main

if __name__ == "__main__":
    main()
