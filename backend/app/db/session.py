from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

settings = get_settings()


def engine_pool_kwargs(current_settings: Settings) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "future": True,
        "pool_pre_ping": True,
    }
    if not current_settings.database_url.startswith("sqlite"):
        kwargs.update(
            {
                "pool_size": current_settings.db_pool_size,
                "max_overflow": current_settings.db_max_overflow,
                "pool_timeout": current_settings.db_pool_timeout_seconds,
                "pool_recycle": current_settings.db_pool_recycle_seconds,
            }
        )
    return kwargs


engine = create_engine(
    settings.database_url,
    **engine_pool_kwargs(settings),
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
