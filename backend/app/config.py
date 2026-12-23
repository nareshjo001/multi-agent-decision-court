"""
Multi-Agent Decision Court Configuration
Implements Module 27 (LLM Provider Abstraction Config) & Module 38 (Security & App Settings).
"""

import os
from typing import Literal, Optional
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


DEMO_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


class Settings(BaseSettings):
    APP_NAME: str = "Multi-Agent Decision Court"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False
    
    # LLM Settings (Module 27)
    LLM_PROVIDER: Literal["mock", "openrouter", "huggingface", "openai", "custom"] = "mock"
    LLM_MODEL: str = Field(
        default="meta-llama/llama-3.3-70b-instruct:free",
        validation_alias=AliasChoices("LLM_MODEL", "OPENROUTER_MODEL")
    )
    FALLBACK_LLM_MODEL: str = "google/gemini-2.0-flash-lite:free"
    OPENROUTER_API_KEY: Optional[str] = None
    HUGGINGFACE_API_KEY: Optional[str] = None
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_BASE_URL: Optional[str] = None
    
    # Execution & Cost Settings (Module 46 & 47)
    MAX_DEBATE_ROUNDS: int = Field(3, ge=1, le=12)
    MAX_PARALLEL_CHECKS: int = Field(3, ge=1, le=16)
    LLM_TIMEOUT_SECONDS: float = Field(60, gt=0)
    LLM_MAX_RETRIES: int = Field(3, ge=0, le=10)
    TEMPERATURE: float = Field(0.2, ge=0, le=2)
    LLM_ALLOW_FALLBACK: bool = False
    LLM_CONTEXT_TOKENS: int = Field(32768, gt=0)
    LLM_OUTPUT_TOKENS: int = Field(4096, gt=0)
    LLM_RUN_TOKEN_LIMIT: int = Field(250000, gt=0)
    # Optional monetary ceiling requires configured upper-bound rates for all permitted models.
    LLM_RUN_COST_LIMIT_USD: float | None = Field(None, gt=0, allow_inf_nan=False)
    LLM_USD_PER_MILLION_TOKENS: float | None = Field(None, gt=0, allow_inf_nan=False)
    
    # Database & Storage Settings (Module 39)
    DATABASE_URL: str = "sqlite+aiosqlite:///./court.db"
    STORAGE_DIR: str = "./storage"
    
    # Security (Module 38)
    ACCESS_MODE: Literal["local", "shared"] = "local"
    COURT_ORIGIN: str = ""
    COURT_DIRECTORY: str = ""
    SESSION_MINUTES: int = Field(30, ge=1, le=60)
    SECRET_KEY: str = "madc-dev-secret-key-change-in-production-32bytes"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    
    model_config = SettingsConfigDict(
        env_file=(".env", "backend/.env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings(_env_file=None) if os.getenv("COURT_TESTING") == "1" else Settings()
