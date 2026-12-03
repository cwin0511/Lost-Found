from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from sqlalchemy import Engine, event
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings


@lru_cache
def get_engine(db_url: str | None = None) -> Engine:
    settings = get_settings()
    if db_url is None:
        db_path = settings.db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_url = f"sqlite:///{db_path.as_posix()}"

    engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def init_db() -> None:
    import app.models  # noqa: F401

    engine = get_engine()
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(item)").fetchall()
        }
        if "retake_guides" not in cols:
            conn.exec_driver_sql("ALTER TABLE item ADD COLUMN retake_guides JSON")
        if "metrics_json" not in cols:
            conn.exec_driver_sql("ALTER TABLE item ADD COLUMN metrics_json JSON")


def get_session() -> Generator[Session, None, None]:
    engine = get_engine()
    with Session(engine) as session:
        yield session
