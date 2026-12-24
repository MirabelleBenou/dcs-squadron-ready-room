"""Setup SQLAlchemy 2.0 async (engine, session factory, Base déclarative)."""
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# Lot « Le diagnostic de l'agent » : une erreur de base ne recopie pas les valeurs liées (un rapport, un jeton) dans les logs.
engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True, hide_parameters=True)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
