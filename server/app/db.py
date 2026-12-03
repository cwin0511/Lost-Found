from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
import re
from sqlalchemy import Engine, event, text
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings


_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM_RE = re.compile(r"[a-z0-9_-]+")


def tokenize_for_fts(raw_text: str) -> str:
    """將中英文混合文字轉為 unicode61 FTS5 索引詞（英文詞＋CJK 單字與雙字詞）。"""
    lowered = (raw_text or "").lower()
    tokens: list[str] = []
    tokens.extend(_ALNUM_RE.findall(lowered))
    for chunk in _CJK_RE.findall(lowered):
        chars = list(chunk)
        tokens.extend(chars)
        for i in range(len(chars) - 1):
            tokens.append(chars[i] + chars[i + 1])
    return " ".join(tokens)


def upsert_item_fts(db: Session, item, location_name: str = "") -> None:
    """更新單件物品於 item_fts 與 item_fts_trigram 的全文索引（敏感件自動排除 OCR/品牌明文）。"""
    parts = [
        item.category or "",
        item.subcategory or "",
        " ".join(item.colors or []),
        item.material or "",
        " ".join(item.tags or []),
        location_name or "",
    ]
    if not item.is_sensitive:
        parts.extend(
            [
                item.brand_text or "",
                item.caption or "",
                item.ocr_text or "",
            ]
        )
    raw_text = " ".join(p for p in parts if p).strip()
    seg_text = tokenize_for_fts(raw_text)

    db.execute(text("DELETE FROM item_fts WHERE item_id = :iid"), {"iid": item.id})
    db.execute(text("DELETE FROM item_fts_trigram WHERE item_id = :iid"), {"iid": item.id})
    if raw_text:
        db.execute(
            text("INSERT INTO item_fts(item_id, seg_text) VALUES (:iid, :seg)"),
            {"iid": item.id, "seg": seg_text},
        )
        db.execute(
            text("INSERT INTO item_fts_trigram(item_id, raw_text) VALUES (:iid, :raw)"),
            {"iid": item.id, "raw": raw_text},
        )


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
        item_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(item)").fetchall()
        }
        if "retake_guides" not in item_cols:
            conn.exec_driver_sql("ALTER TABLE item ADD COLUMN retake_guides JSON")
        if "metrics_json" not in item_cols:
            conn.exec_driver_sql("ALTER TABLE item ADD COLUMN metrics_json JSON")
        if "claim_hint" not in item_cols:
            conn.exec_driver_sql("ALTER TABLE item ADD COLUMN claim_hint TEXT")

        lr_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(lostreport)").fetchall()
        }
        if "category" not in lr_cols:
            conn.exec_driver_sql("ALTER TABLE lostreport ADD COLUMN category TEXT")
        if "colors" not in lr_cols:
            conn.exec_driver_sql("ALTER TABLE lostreport ADD COLUMN colors JSON")
        if "image_vec_blob" not in lr_cols:
            conn.exec_driver_sql("ALTER TABLE lostreport ADD COLUMN image_vec_blob BLOB")
        if "matched_item_ids" not in lr_cols:
            conn.exec_driver_sql("ALTER TABLE lostreport ADD COLUMN matched_item_ids JSON")

        conn.exec_driver_sql(
            "CREATE VIRTUAL TABLE IF NOT EXISTS item_fts USING fts5(item_id UNINDEXED, seg_text, tokenize='unicode61')"
        )
        conn.exec_driver_sql(
            "CREATE VIRTUAL TABLE IF NOT EXISTS item_fts_trigram USING fts5(item_id UNINDEXED, raw_text, tokenize='trigram')"
        )


def get_session() -> Generator[Session, None, None]:
    engine = get_engine()
    with Session(engine) as session:
        yield session
