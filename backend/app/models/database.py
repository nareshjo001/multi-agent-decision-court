"""
Database Session & Connection Engine.
Implements Module 39 (Database Engine & Migration Setup).
"""

from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models.db_models import Base, CaseAccessDB

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    hide_parameters=True,
    future=True,
)

async_session = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db() -> None:
    """
    Initializes database tables on application startup.
    """
    async with engine.begin() as conn:
        # Keep the existing local schema unchanged. Only shared storage needs grants.
        tables = [table for table in Base.metadata.sorted_tables
                  if settings.ACCESS_MODE == "shared" or table != CaseAccessDB.__table__]
        await conn.run_sync(lambda db: Base.metadata.create_all(db, tables=tables))


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency providing an async database session.
    """
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
