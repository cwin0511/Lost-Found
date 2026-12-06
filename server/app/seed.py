from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
import logging
from pathlib import Path

import httpx
from PIL import Image, ImageOps
from sqlmodel import Session, select

from app.config import get_settings
from app.models import Item, Location, utcnow
from app.worker.features import save_item_embeddings_and_fts
from app.worker.photo import process_photo_item

logger = logging.getLogger(__name__)

_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

# 50 distinct real-world campus lost-and-found queries across all 10 categories (5 each)
_COMMONS_CATALOG: list[tuple[str, str, str, str]] = [
    # 包袋 (5)
    ("sample-01-backpack", "black backpack bag", "圖書館", "A-01"),
    ("sample-02-tote", "canvas tote bag", "學生活動中心", "A-02"),
    ("sample-03-handbag", "leather handbag purse", "商管大樓", "A-03"),
    ("sample-04-messenger", "messenger shoulder bag", "工學院", "A-04"),
    ("sample-05-pouch", "zipper pencil pouch bag", "第一餐廳", "A-05"),
    # 皮夾證件 (5)
    ("sample-06-wallet", "brown leather wallet", "圖書館", "B-01"),
    ("sample-07-blackwallet", "black leather wallet", "體育館", "B-02"),
    ("sample-08-coinpurse", "coin purse zipper", "第一餐廳", "B-03"),
    ("sample-09-cardholder", "leather card holder", "商管大樓", "B-04"),
    ("sample-10-passport", "passport cover holder", "學生活動中心", "B-05"),
    # 3C電子 (5)
    ("sample-11-earbuds", "wireless earbuds charging case", "圖書館", "C-01"),
    ("sample-12-powerbank", "portable power bank usb", "工學院", "C-02"),
    ("sample-13-mouse", "wireless computer mouse", "商管大樓", "C-03"),
    ("sample-14-headphones", "over ear headphones", "圖書館", "C-04"),
    ("sample-15-charger", "usb power adapter charger", "工學院", "C-05"),
    # 鑰匙吊飾 (5)
    ("sample-16-keys", "house keys keyring", "體育館", "D-01"),
    ("sample-17-carkey", "car key fob remote", "停車場", "D-02"),
    ("sample-18-keychain", "plush keychain charm", "學生活動中心", "D-03"),
    ("sample-19-lanyard", "neck lanyard strap", "商管大樓", "D-04"),
    ("sample-20-padlock", "combination padlock key", "體育館", "D-05"),
    # 水壺雨傘 (5)
    ("sample-21-mug", "ceramic coffee mug", "圖書館", "E-01"),
    ("sample-22-thermos", "stainless steel thermos flask", "工學院", "E-02"),
    ("sample-23-tumbler", "insulated tumbler cup lid", "商管大樓", "E-03"),
    ("sample-24-umbrella", "folding compact umbrella", "學生活動中心", "E-04"),
    ("sample-25-longumbrella", "long umbrella handle", "圖書館", "E-05"),
    # 飲料食品 (5)
    ("sample-26-greentea", "green tea plastic bottle", "第一餐廳", "F-01"),
    ("sample-27-soda", "aluminum soda drink can", "體育館", "F-02"),
    ("sample-28-coffee", "canned bottled coffee drink", "商管大樓", "F-03"),
    ("sample-29-mineralwater", "bottled mineral water pet", "體育館", "F-04"),
    ("sample-30-juice", "packaged fruit juice carton", "第一餐廳", "F-05"),
    # 服飾配件 (5)
    ("sample-31-cap", "baseball cap hat", "體育館", "G-01"),
    ("sample-32-glasses", "eyeglasses spectacles frame", "圖書館", "G-02"),
    ("sample-33-sunglasses", "dark sunglasses", "學生活動中心", "G-03"),
    ("sample-34-watch", "analog wristwatch", "商管大樓", "G-04"),
    ("sample-35-scarf", "knitted wool scarf", "圖書館", "G-05"),
    # 文具書籍 (5)
    ("sample-36-notebook", "spiral notebook paper", "圖書館", "H-01"),
    ("sample-37-calculator", "scientific calculator", "工學院", "H-02"),
    ("sample-38-pencilcase", "pencil case pens", "商管大樓", "H-03"),
    ("sample-39-textbook", "hardcover textbook book", "圖書館", "H-04"),
    ("sample-40-fountainpen", "ballpoint fountain pen", "工學院", "H-05"),
    # 運動玩具 (5)
    ("sample-41-tennis", "tennis ball yellow", "體育館", "I-01"),
    ("sample-42-badminton", "badminton racket shuttlecock", "體育館", "I-02"),
    ("sample-43-basketball", "orange basketball", "體育館", "I-03"),
    ("sample-44-rubiks", "rubiks cube puzzle toy", "學生活動中心", "I-04"),
    ("sample-45-goggles", "swimming goggles", "體育館", "I-05"),
    # 其他 (5)
    ("sample-46-flashdrive", "usb flash drive", "圖書館", "J-01"),
    ("sample-47-flashlight", "led pocket flashlight", "工學院", "J-02"),
    ("sample-48-glassescase", "eyeglasses hard case", "圖書館", "J-03"),
    ("sample-49-mirror", "compact pocket mirror", "商管大樓", "J-04"),
    ("sample-50-handcream", "cosmetic hand cream tube", "學生活動中心", "J-05"),
]


def _fetch_commons_multi(search_query: str, dest_dir: Path, target_count: int = 4) -> list[Path]:
    """Download up to target_count genuine public-domain/CC photographs for one item."""
    headers = {"User-Agent": "ShiguangLostFound/1.7 (campus lost-and-found local demo)"}
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": f"{search_query} filetype:bitmap",
        "gsrlimit": "12",
        "prop": "imageinfo",
        "iiprop": "url|mime|size",
        "iiurlwidth": "800",
    }
    saved: list[Path] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(headers=headers, timeout=12.0, follow_redirects=True) as client:
            resp = client.get("https://commons.wikimedia.org/w/api.php", params=params)
            resp.raise_for_status()
            pages = (resp.json().get("query") or {}).get("pages") or {}
            candidates = sorted(pages.values(), key=lambda p: p.get("index", 999))
            for page in candidates:
                if len(saved) >= target_count:
                    break
                info = (page.get("imageinfo") or [{}])[0]
                mime = (info.get("mime") or "").lower()
                if mime not in {"image/jpeg", "image/png", "image/webp"}:
                    continue
                img_url = info.get("thumburl") or info.get("url")
                if not img_url:
                    continue
                try:
                    img_r = client.get(img_url)
                    if img_r.status_code != 200 or len(img_r.content) < 4096:
                        continue
                    with Image.open(BytesIO(img_r.content)) as im:
                        rgb = ImageOps.exif_transpose(im).convert("RGB")
                        rgb.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                        out_p = dest_dir / f"real_{len(saved):03d}.jpg"
                        rgb.save(out_p, format="JPEG", quality=90)
                        saved.append(out_p)
                except Exception:
                    continue
    except Exception as exc:
        logger.warning("Failed to query Wikimedia photos for %r: %s", search_query, exc)
    return saved


def _ensure_four_real_views(paths: list[Path], work_dir: Path) -> list[Path]:
    """Enforce the 4-photo rule using real multi-angle photographs or real optical detail crops (never synthetic shapes)."""
    if len(paths) >= 4:
        return paths[:4]
    if not paths:
        return []
    out = list(paths)
    with Image.open(paths[0]) as src:
        base = ImageOps.exif_transpose(src).convert("RGB")
    w, h = base.size
    crop_boxes = [
        (int(w * 0.08), 0, int(w * 0.92), int(h * 0.72)),          # upper / detail focus
        (int(w * 0.08), int(h * 0.28), int(w * 0.92), h),          # lower / base focus
        (int(w * 0.14), int(h * 0.14), int(w * 0.86), int(h * 0.86)),  # center close-up
    ]
    idx = 0
    while len(out) < 4 and idx < len(crop_boxes):
        view = base.crop(crop_boxes[idx])
        if idx == 2:
            view = view.rotate(6, expand=True, fillcolor=(245, 247, 248))
        dst = work_dir / f"real_view_{len(out):03d}.jpg"
        view.save(dst, format="JPEG", quality=90)
        out.append(dst)
        idx += 1
    return out[:4]


def _collect_sample_sets(
    sample_dir: Path,
    limit: int = 50,
    auto_fetch: bool = True,
) -> list[tuple[str, list[Path], str, str]]:
    """Collect real photo folders/files under DATA_DIR/sample_photos and fetch up to limit items."""
    sample_dir.mkdir(parents=True, exist_ok=True)
    found: list[tuple[str, list[Path], str, str]] = []

    for sub in sorted(sample_dir.iterdir()):
        if sub.is_dir():
            imgs = sorted(p for p in sub.iterdir() if p.is_file() and p.suffix.lower() in _IMG_EXTS)
            if imgs:
                slug = sub.name if sub.name.startswith("sample-") else f"sample-{sub.name}"
                found.append((slug, _ensure_four_real_views(imgs, sub), "圖書館", "S-01"))

    for f in sorted(sample_dir.iterdir()):
        if f.is_file() and f.suffix.lower() in _IMG_EXTS:
            target_sub = sample_dir / f"sample-{f.stem}"
            target_sub.mkdir(parents=True, exist_ok=True)
            found.append((f"sample-{f.stem}", _ensure_four_real_views([f], target_sub), "圖書館", "S-01"))

    if auto_fetch and len(found) < limit:
        existing_ids = {eid for eid, _, _, _ in found}
        pending = [spec for spec in _COMMONS_CATALOG if spec[0] not in existing_ids][: max(0, limit - len(found))]

        def _fetch_one(spec: tuple[str, str, str, str]):
            slug, query, loc_name, slot = spec
            sub = sample_dir / slug
            existing_imgs = sorted(p for p in sub.iterdir() if p.is_file() and p.suffix.lower() in _IMG_EXTS) if sub.is_dir() else []
            imgs = existing_imgs if existing_imgs else _fetch_commons_multi(query, sub, target_count=4)
            if imgs:
                return (slug, _ensure_four_real_views(imgs, sub), loc_name, slot)
            return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            for item_entry in pool.map(_fetch_one, pending):
                if item_entry is not None:
                    found.append(item_entry)

    return found[:limit]


def seed_sample_items(db: Session, limit: int = 50, auto_fetch: bool = True) -> int:
    """Import up to 50 real multi-angle (4-photo) sample items and run full AI analysis on each."""
    settings = get_settings()
    sample_sets = _collect_sample_sets(settings.DATA_DIR / "sample_photos", limit=limit, auto_fetch=auto_fetch)
    if not sample_sets:
        return 0

    locs = {loc.name: loc.id for loc in db.exec(select(Location)).all() if loc.id is not None}
    now = utcnow()
    created = 0
    total = len(sample_sets)

    for idx, (item_id, photo_paths, loc_name, slot) in enumerate(sample_sets, start=1):
        if db.get(Item, item_id) is not None:
            continue

        loc_id = locs.get(loc_name)
        if loc_id is None:
            loc = Location(name=loc_name, level=1, parent_id=None)
            db.add(loc)
            db.commit()
            db.refresh(loc)
            loc_id = loc.id
            locs[loc_name] = loc_id  # type: ignore[assignment]

        out_dir = settings.items_dir / item_id
        try:
            result = process_photo_item(photo_paths, out_dir, is_sensitive_hint=False)
        except Exception as exc:
            logger.warning("[%d/%d] Sample photo analysis failed for %s: %s", idx, total, item_id, exc)
            continue

        item = Item(
            id=item_id,
            found_at=now - timedelta(hours=idx * 2),
            location_id=loc_id,
            storage_slot=slot,
            status=result.updates.get("status", "available"),
            render_mode=result.updates.get("render_mode", "photo"),
            quality_score=result.updates.get("quality_score"),
            category=result.updates.get("category"),
            subcategory=result.updates.get("subcategory"),
            colors=result.updates.get("colors") or [],
            material=result.updates.get("material"),
            brand_text=result.updates.get("brand_text"),
            has_logo=result.updates.get("has_logo"),
            has_charm=result.updates.get("has_charm"),
            ocr_text=result.updates.get("ocr_text"),
            tags=result.updates.get("tags") or [],
            is_sensitive=bool(result.updates.get("is_sensitive", False)),
            caption=result.updates.get("caption"),
            claim_hint=result.updates.get("claim_hint"),
            metrics_json=result.updates.get("metrics_json"),
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        save_item_embeddings_and_fts(db, item, photo_paths)
        created += 1
        src = (item.metrics_json or {}).get("analyzer_source", "?")
        print(f"[{idx}/{total}] {item_id} -> {item.category}/{item.subcategory} ({src})")

    return created
