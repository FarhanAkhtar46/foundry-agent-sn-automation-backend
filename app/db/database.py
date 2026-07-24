from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.db.models import Base

engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


async def _add_missing_sqlite_columns(conn: AsyncConnection) -> None:
    """
    There is no Alembic in this project - Base.metadata.create_all only creates
    tables that don't exist yet, it never alters existing ones. For SQLite (the
    only DB this project targets), patch in newly-added nullable columns on an
    existing on-disk DB so local dev/test databases don't need to be deleted
    whenever a model gains a column.
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return

    result = await conn.execute(text("PRAGMA table_info(automation_jobs)"))
    existing_columns = {row[1] for row in result.fetchall()}

    if "dl_request_json" not in existing_columns:
        await conn.execute(text("ALTER TABLE automation_jobs ADD COLUMN dl_request_json TEXT"))


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _add_missing_sqlite_columns(conn)


async def dispose_db() -> None:
    await engine.dispose()
