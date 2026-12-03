from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.models import User
from app.security import current_user
from app.worker.features import CATEGORIES, COLOR_PALETTE, MATERIALS, SUBCATEGORIES

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/categories")
def get_categories(_: Annotated[User, Depends(current_user)]):
    return {
        "categories": CATEGORIES,
        "subcategories": SUBCATEGORIES,
        "materials": MATERIALS,
        "colors": list(COLOR_PALETTE.keys()),
    }


@router.get("/app/latest")
def get_latest_apk():
    settings = get_settings()
    ver_file = settings.DATA_DIR / "apk" / "version.json"
    apk_file = settings.DATA_DIR / "apk" / "lostfound-release.apk"
    if ver_file.is_file():
        try:
            data = json.loads(ver_file.read_text(encoding="utf-8-sig"))
            data["has_apk"] = apk_file.is_file()
            return data
        except Exception:
            pass
    return {
        "version_code": 1,
        "version_name": "1.0.0",
        "download_path": "/download",
        "has_apk": apk_file.is_file(),
        "notes": "拾光 Lost&Found 初始版本",
    }
