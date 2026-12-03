from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sklearn.cluster import KMeans
from sqlmodel import Session, select

from app.config import get_settings
from app.db import upsert_item_fts
from app.models import Item, ItemEmbedding, Location
from app.search.vocabulary import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, aliases_for_subcategory
from app.search.embeddings import get_embedder, vec_to_blob
from app.worker.segment import blur_sensitive_image, get_ocr_engine, segment_image

CATEGORIES = [
    "包袋",
    "皮夾證件",
    "3C電子",
    "鑰匙吊飾",
    "水壺雨傘",
    "服飾配件",
    "文具書籍",
    "運動玩具",
    "其他",
]

SUBCATEGORIES: dict[str, list[str]] = {
    "包袋": ["後背包", "手提包", "斜背包", "筆電包", "購物袋"],
    "皮夾證件": ["長夾", "短夾", "零錢包", "悠遊卡套", "學生證", "身分證件"],
    "3C電子": ["手機", "藍牙耳機", "行動電源", "充電器", "鍵盤滑鼠", "智慧手錶"],
    "鑰匙吊飾": ["家用鑰匙", "機車鑰匙", "汽車遙控鑰匙", "娃娃吊飾"],
    "水壺雨傘": ["保溫杯", "馬克杯", "杯子", "水杯", "隨行杯", "透明水壺", "摺疊傘", "長柄傘"],
    "服飾配件": ["帽子", "眼鏡", "外套", "圍巾手套", "手錶飾品"],
    "文具書籍": ["筆記本", "課本書籍", "鉛筆盒", "計算機"],
    "運動玩具": ["球具手套", "玩具模型", "球類", "飛盤滑板"],
    "其他": ["日常用品"],
}

MATERIALS = ["皮革", "帆布尼龍", "金屬", "塑膠矽膠", "玻璃陶瓷", "布料毛絨", "紙質", "其他"]

COLOR_PALETTE: dict[str, tuple[int, int, int]] = {
    "黑色": (28, 28, 32),
    "白色": (236, 236, 236),
    "灰色": (132, 136, 140),
    "銀色": (195, 202, 210),
    "紅色": (195, 45, 45),
    "藍色": (45, 105, 195),
    "綠色": (52, 148, 78),
    "黃色": (228, 190, 42),
    "橘色": (226, 122, 38),
    "紫色": (130, 72, 178),
    "粉紅色": (228, 138, 168),
    "棕色": (122, 78, 44),
    "米色": (214, 196, 162),
}

_PALETTE_NAMES = list(COLOR_PALETTE.keys())
_PALETTE_LAB = cv2.cvtColor(
    np.array([[COLOR_PALETTE[n] for n in _PALETTE_NAMES]], dtype=np.uint8),
    cv2.COLOR_RGB2LAB,
)[0].astype(np.float32)

_PII_PATTERNS = [
    re.compile(r"\b[A-Z][1289]\d{8}\b"),  # 台灣身分證/居留證號
    re.compile(r"(?:\d[ -]?){12,19}"),     # 信用卡/金融卡/學號長數字
    re.compile(r"\b09\d{2}[-\s]?\d{6}\b"), # 手機號碼
]
_PII_KEYWORDS = ("身分證", "身份證", "健保卡", "信用卡", "金融卡", "學生證", "駕照", "護照", "居留證")


class ItemFeaturesSchema(BaseModel):
    category: str = Field(description="依物品本身外觀判斷；必須為包袋、皮夾證件、3C電子、鑰匙吊飾、水壺雨傘、服飾配件、文具書籍、運動玩具、其他之一")
    subcategory: str = Field(description="具體物品子類別（繁體中文）；無法辨識時填空字串，不可猜測")
    colors: list[str] = Field(description="1 到 2 個主要顏色（繁體中文，如黑色、紅色）")
    material: str = Field(description="主要材質（皮革、帆布尼龍、金屬、塑膠矽膠、玻璃陶瓷、布料毛絨、紙質、其他之一）")
    brand_text: str | None = Field(default=None, description="物品上清晰可見的品牌名稱或印刷字樣")
    has_logo: bool = Field(description="物品外觀是否有品牌商標或顯著印字")
    has_charm: bool = Field(description="物品是否附掛吊飾、掛繩或鑰匙圈")
    tags: list[str] = Field(description="3 到 6 個關鍵外觀特徵標籤（繁體中文）")
    is_sensitive: bool = Field(description="是否含個人證件、信用卡號、手機等敏感個資")
    caption: str = Field(description="20-45 字精準繁體中文物品外觀描述（不可外洩個資號碼）")
    claim_hint: str | None = Field(default=None, description="僅管理員可見的認領核對線索（例如內部品牌標籤、背面刮痕或細節）")


def _crop_foreground_on_neutral(rgb: np.ndarray, mask: np.ndarray, size: int = 448) -> Image.Image:
    if mask.shape[:2] != rgb.shape[:2]:
        raise ValueError(
            f"影像與前景遮罩尺寸不一致：image={rgb.shape[:2]} mask={mask.shape[:2]}"
        )
    fg = mask >= 128
    out = rgb.copy()
    out[~fg] = 245
    if fg.any():
        ys, xs = np.where(fg)
        y0, y1 = int(ys.min()), int(ys.max())
        x0, x1 = int(xs.min()), int(xs.max())
        pad = max(8, int(max(y1 - y0, x1 - x0) * 0.08))
        y0 = max(0, y0 - pad)
        y1 = min(rgb.shape[0], y1 + pad + 1)
        x0 = max(0, x0 - pad)
        x1 = min(rgb.shape[1], x1 + pad + 1)
        crop = out[y0:y1, x0:x1]
    else:
        crop = out
    im = Image.fromarray(crop, mode="RGB")
    im.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), (245, 247, 248))
    canvas.paste(im, ((size - im.width) // 2, (size - im.height) // 2))
    return canvas


def extract_dominant_colors(rgbs: list[np.ndarray], masks: list[np.ndarray], top_k: int = 2) -> list[str]:
    """對侵蝕前景像素執行 LAB K-Means 分群並對應繁體中文色彩名詞。"""
    samples: list[np.ndarray] = []
    erode_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    for rgb, m in zip(rgbs, masks):
        fg = cv2.erode((m >= 128).astype(np.uint8), erode_k) > 0
        if int(fg.sum()) < 64:
            fg = m >= 128
        if int(fg.sum()) < 16:
            continue
        pts = rgb[fg]
        if len(pts) > 1500:
            idx = np.linspace(0, len(pts) - 1, 1500, dtype=int)
            pts = pts[idx]
        samples.append(pts)

    if not samples:
        return ["灰色"]

    all_rgb = np.vstack(samples)
    all_lab = cv2.cvtColor(all_rgb.reshape(1, -1, 3), cv2.COLOR_RGB2LAB)[0].astype(np.float32)
    n_clusters = min(3, max(1, len(all_lab) // 40))
    km = KMeans(n_clusters=n_clusters, n_init=5, random_state=42)
    labels = km.fit_predict(all_lab)
    counts = np.bincount(labels)
    order = np.argsort(-counts)

    chosen: list[str] = []
    total = float(counts.sum()) + 1e-6
    for cid in order:
        if len(chosen) >= top_k:
            break
        if len(chosen) >= 1 and (counts[cid] / total) < 0.22:
            continue
        center_lab = km.cluster_centers_[cid]
        dists = np.linalg.norm(_PALETTE_LAB - center_lab[None, :], axis=1)
        cname = _PALETTE_NAMES[int(np.argmin(dists))]
        if cname not in chosen:
            chosen.append(cname)
    return chosen or ["灰色"]


def detect_ocr_and_pii(images: list[np.ndarray]) -> tuple[str, bool]:
    """執行 RapidOCR 擷取印刷文字並檢查是否包含敏感個資。"""
    try:
        ocr = get_ocr_engine()
    except Exception:
        return "", False

    texts: list[str] = []
    seen: set[str] = set()
    is_sensitive = False
    for rgb in images[:4]:
        try:
            res, _ = ocr(rgb)
        except Exception:
            continue
        if not res:
            continue
        for item in res:
            txt = str(item[1]).strip()
            conf = float(item[2]) if len(item) > 2 else 0.9
            if conf < 0.55 or len(txt) < 2:
                continue
            if txt not in seen:
                seen.add(txt)
                texts.append(txt)
            if any(p.search(txt) for p in _PII_PATTERNS) or any(k in txt for k in _PII_KEYWORDS):
                is_sensitive = True

    joined = " ".join(texts[:12])
    return joined[:300], is_sensitive


def _gemini_extract(crops_blurred: list[Image.Image], ocr_hint: str) -> dict[str, Any] | None:
    settings = get_settings()
    if not settings.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        prompt = (
            "你是失物招領系統的物品分類 AI。只根據物品本身可見的形狀、顏色與材質判斷，"
            "不要把背景或拍攝道具當成物品特徵；不確定的子類別請留空，不要猜品牌或型號。"
            "照片背景已去除，敏感區域已事先模糊。輸出嚴格符合 schema 的繁體中文結構化屬性。"
            f"{f'（OCR參考文字，若涉個資切勿填入公開欄位：{ocr_hint[:120]}）' if ocr_hint else ''}"
        )
        contents: list[Any] = [prompt]
        for im in crops_blurred[:4]:
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=88)
            contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))

        resp = client.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ItemFeaturesSchema,
                temperature=0.1,
            ),
        )
        if not resp.text:
            return None
        parsed = ItemFeaturesSchema.model_validate_json(resp.text)
        data = parsed.model_dump()
        data["category"] = CATEGORY_ALIASES.get(data["category"], data["category"])
        if data["category"] not in CATEGORIES:
            data["category"] = None
        if data["material"] not in MATERIALS:
            data["material"] = "其他"
        raw_subcategory = str(data.get("subcategory") or "").strip()
        data["subcategory"] = SUBCATEGORY_ALIASES.get(raw_subcategory, raw_subcategory) or None
        if data["subcategory"] not in SUBCATEGORIES.get(data["category"], []):
            data["subcategory"] = None
        return data
    except Exception:
        return None


def _best_prompt_match(
    scores: np.ndarray,
    labels: list[str],
    min_margin: float,
) -> tuple[str | None, float]:
    if len(labels) < 2:
        return None, 0.0
    mean_scores = np.asarray(scores).mean(axis=0)
    if mean_scores.size != len(labels):
        raise ValueError("分類分數數量必須與候選標籤數相同")
    order = np.argsort(mean_scores)
    best_idx = int(order[-1])
    margin = float(mean_scores[best_idx] - mean_scores[int(order[-2])])
    return (labels[best_idx] if margin >= min_margin else None), margin


def _offline_clip_extract(
    crops: list[Image.Image],
    colors: list[str],
    ocr_text: str,
    is_sensitive: bool,
) -> dict[str, Any]:
    embedder = get_embedder()
    img_vecs = embedder.encode_images(crops)
    mean_vec = img_vecs.mean(axis=0)
    mean_vec /= float(np.linalg.norm(mean_vec)) + 1e-8

    cat_prompts = [f"這是一個{c}" for c in CATEGORIES]
    cat_vecs = embedder.encode_text(cat_prompts)
    cat_scores = img_vecs @ cat_vecs.T
    category, category_margin = _best_prompt_match(cat_scores, CATEGORIES, 0.02)

    subcategory: str | None = None
    subcategory_margin = 0.0
    if category is not None:
        sub_list = SUBCATEGORIES.get(category, ["日常用品"])
        sub_prompts = [f"這是一個{s}" for s in sub_list]
        sub_vecs = embedder.encode_text(sub_prompts)
        subcategory, subcategory_margin = _best_prompt_match(
            img_vecs @ sub_vecs.T,
            sub_list,
            0.015,
        )

    mat_prompts = [f"{m}材質的物品" for m in MATERIALS]
    mat_vecs = embedder.encode_text(mat_prompts)
    material_candidate, material_margin = _best_prompt_match(
        img_vecs @ mat_vecs.T,
        MATERIALS,
        0.015,
    )
    material = material_candidate or "其他"

    logo_vecs = embedder.encode_text(["外觀印有明顯品牌標誌或文字的物品", "表面素面無任何標誌與文字的物品"])
    has_logo = bool((mean_vec @ logo_vecs[0]) > (mean_vec @ logo_vecs[1]) or len(ocr_text.strip()) >= 3)

    charm_vecs = embedder.encode_text(["物品上掛有吊飾掛繩或鑰匙圈", "沒有附掛任何吊飾或掛繩的物品"])
    has_charm = bool((mean_vec @ charm_vecs[0]) > (mean_vec @ charm_vecs[1]) + 0.015)

    brand_text = None
    if not is_sensitive and ocr_text:
        alpha_tokens = [tok for tok in ocr_text.split() if len(tok) >= 2 and tok.isascii()]
        if alpha_tokens:
            brand_text = alpha_tokens[0][:30]

    color_str = "與".join(colors[:2]) if colors else "素色"
    material_prefix = material if material_candidate is not None else ""
    if category is None:
        caption = f"{color_str}物品，AI分類待確認"
    elif subcategory is None:
        caption = f"{color_str}{material_prefix}{category}類物品，具體類型待確認"
    else:
        caption = f"{color_str}{material_prefix}{subcategory}（{category}）"
    if brand_text:
        caption += f"，表面可見 {brand_text}"
    if has_charm:
        caption += "，附掛吊飾/掛件"
    if is_sensitive:
        caption = (
            f"{color_str}物品（分類待確認，已隱藏敏感資訊）"
            if category is None or subcategory is None
            else f"{color_str}{subcategory}（已隱藏敏感資訊）"
        )

    if category is None:
        tags = ["分類待確認", *colors[:2]]
    elif subcategory is None:
        tags = [category, "具體類型待確認", *colors[:2]]
    else:
        tags = [category, subcategory, *colors[:2]]
    if material_candidate is not None:
        tags.append(material)
    if brand_text:
        tags.append(brand_text)
    if not is_sensitive and ocr_text:
        for tok in ocr_text.split():
            if len(tok) >= 2 and tok not in tags:
                tags.append(tok[:24])
    tags = list(dict.fromkeys(tags))
    if ocr_text:
        claim_hint = f"OCR原始辨識字樣：{ocr_text[:80]}"
    elif category is None or subcategory is None or material_candidate is None:
        claim_hint = (
            f"AI分類信心不足：類別分差 {category_margin:.3f}，"
            f"子類別分差 {subcategory_margin:.3f}，材質分差 {material_margin:.3f}"
        )
    else:
        claim_hint = f"主要色彩為 {color_str}，材質接近{material}"

    return {
        "category": category,
        "subcategory": subcategory,
        "colors": colors,
        "material": material,
        "brand_text": None if is_sensitive else brand_text,
        "has_logo": has_logo,
        "has_charm": has_charm,
        "tags": tags,
        "is_sensitive": is_sensitive,
        "caption": caption,
        "claim_hint": claim_hint,
    }


def _enrich_search_tags(data: dict[str, Any]) -> dict[str, Any]:
    category = data.get("category")
    subcategory = data.get("subcategory")
    if category not in CATEGORIES:
        category = None
        subcategory = None
    elif subcategory not in SUBCATEGORIES.get(category, []):
        subcategory = None

    tags = [
        str(tag).strip()
        for tag in data.get("tags", [])
        if isinstance(tag, str) and tag.strip()
    ]
    known_subcategories = {
        candidate
        for candidates in SUBCATEGORIES.values()
        for candidate in candidates
    }
    tags = [
        tag
        for tag in tags
        if tag not in known_subcategories or tag == subcategory
    ]
    if category:
        tags.append(category)
    if subcategory:
        tags.extend([subcategory, *aliases_for_subcategory(subcategory)])
    tags.extend(data.get("colors", []))
    if data.get("material"):
        tags.append(data["material"])
    data["category"] = category
    data["subcategory"] = subcategory
    data["tags"] = list(dict.fromkeys(tags))[:16]
    return data


def extract_item_features(
    image_paths: list[Path],
    masks: dict[str, np.ndarray] | None = None,
    is_sensitive_hint: bool = False,
) -> dict[str, Any]:
    """對物品多角度照片進行去背、OCR 個資偵測、敏感區域模糊後，使用 Gemini API（或離線 Chinese-CLIP + K-Means）擷取特徵。"""
    if not image_paths:
        return {
            "category": "其他",
            "subcategory": "日常用品",
            "colors": ["灰色"],
            "material": "其他",
            "brand_text": None,
            "has_logo": False,
            "has_charm": False,
            "tags": ["其他"],
            "is_sensitive": is_sensitive_hint,
            "ocr_text": "",
            "caption": "日常物品",
            "claim_hint": None,
        }

    idxs = np.linspace(0, len(image_paths) - 1, min(6, len(image_paths)), dtype=int)
    sampled_paths = [image_paths[int(i)] for i in idxs]

    raw_rgbs: list[np.ndarray] = []
    fg_masks: list[np.ndarray] = []
    clean_crops: list[Image.Image] = []
    blurred_crops: list[Image.Image] = []

    for p in sampled_paths:
        with Image.open(p) as im:
            rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"), dtype=np.uint8)
        if masks and p.name in masks:
            m = masks[p.name]
        else:
            _, m = segment_image(p)
        raw_rgbs.append(rgb)
        fg_masks.append(m)
        clean_crops.append(_crop_foreground_on_neutral(rgb, m))
        blurred_rgb = blur_sensitive_image(rgb, m)
        blurred_crops.append(_crop_foreground_on_neutral(blurred_rgb, m))

    ocr_text, pii_detected = detect_ocr_and_pii([np.asarray(c) for c in clean_crops])
    is_sensitive = bool(is_sensitive_hint or pii_detected)
    colors = extract_dominant_colors(raw_rgbs, fg_masks)

    gemini_data = _gemini_extract(blurred_crops, "" if is_sensitive else ocr_text)
    if gemini_data is not None:
        gemini_data["is_sensitive"] = bool(is_sensitive or gemini_data.get("is_sensitive", False))
        if not gemini_data.get("colors"):
            gemini_data["colors"] = colors
        if gemini_data["is_sensitive"]:
            gemini_data["brand_text"] = None
        gemini_data["ocr_text"] = ocr_text
        return _enrich_search_tags(gemini_data)

    offline = _offline_clip_extract(clean_crops, colors, ocr_text, is_sensitive)
    offline["ocr_text"] = ocr_text
    return _enrich_search_tags(offline)


_SENTINEL_TAGS = {"分類待確認", "具體類型待確認", "其他", "日常用品"}


def extract_keywords_from_image(
    rgb: np.ndarray,
    mask: np.ndarray,
) -> dict[str, Any]:
    """使用本地 AI（去背裁切 + DirectML Chinese-CLIP + DirectML RapidOCR + LAB 主色）從搜尋圖片自動萃取檢索關鍵字。"""
    crop = _crop_foreground_on_neutral(rgb, mask)
    ocr_text, is_sensitive = detect_ocr_and_pii([np.asarray(crop)])
    colors = extract_dominant_colors([rgb], [mask], top_k=2)
    raw = _offline_clip_extract([crop], colors, ocr_text, is_sensitive)
    raw["ocr_text"] = "" if is_sensitive else ocr_text
    enriched = _enrich_search_tags(raw)

    keywords: list[str] = []
    for cand in [
        enriched.get("category"),
        enriched.get("subcategory"),
        *(enriched.get("colors") or []),
        enriched.get("material"),
        enriched.get("brand_text"),
        *(enriched.get("tags") or []),
    ]:
        if isinstance(cand, str):
            val = cand.strip()
            if val and val not in _SENTINEL_TAGS and val not in keywords:
                keywords.append(val)
    keywords = keywords[:10]
    return {
        "keywords": keywords,
        "query_text": " ".join(keywords),
        "features": enriched,
    }


def save_item_embeddings_and_fts(
    db: Session,
    item: Item,
    image_paths: list[Path],
    masks: dict[str, np.ndarray] | None = None,
) -> None:
    """為物品計算多視角與平均 Chinese-CLIP 向量並同步寫入 SQLite FTS5 全文索引。"""
    embedder = get_embedder()
    idxs = np.linspace(0, len(image_paths) - 1, min(8, len(image_paths)), dtype=int) if image_paths else []
    crops: list[Image.Image] = []
    for i in idxs:
        p = image_paths[int(i)]
        with Image.open(p) as im:
            rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"), dtype=np.uint8)
        m = masks[p.name] if masks and p.name in masks else np.full(rgb.shape[:2], 255, dtype=np.uint8)
        if item.is_sensitive:
            rgb = blur_sensitive_image(rgb, m)
        crops.append(_crop_foreground_on_neutral(rgb, m, size=224))

    existing = db.exec(select(ItemEmbedding).where(ItemEmbedding.item_id == item.id)).all()
    for row in existing:
        db.delete(row)

    if crops:
        vecs = embedder.encode_images(crops)
        for v_idx, v in enumerate(vecs):
            db.add(
                ItemEmbedding(
                    item_id=item.id,
                    kind=f"view_{v_idx}",
                    dim=embedder.dim,
                    vec_blob=vec_to_blob(v),
                )
            )
        mean_v = vecs.mean(axis=0)
        mean_v /= float(np.linalg.norm(mean_v)) + 1e-8
        db.add(
            ItemEmbedding(
                item_id=item.id,
                kind="mean",
                dim=embedder.dim,
                vec_blob=vec_to_blob(mean_v),
            )
        )

    loc_name = ""
    if item.location_id is not None:
        loc = db.get(Location, item.location_id)
        if loc is not None:
            loc_name = loc.name
    upsert_item_fts(db, item, loc_name)
    db.commit()
