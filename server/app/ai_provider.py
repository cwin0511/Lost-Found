from __future__ import annotations

import base64
from io import BytesIO
import logging
import time
from typing import Any

import httpx
from PIL import Image
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import SystemSetting, utcnow
from app.search.vocabulary import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, normalize_colors

logger = logging.getLogger(__name__)

VALID_AI_MODES = (
    "auto_ollama_first",
    "auto_gemini_first",
    "ollama_only",
    "gemini_only",
    "local_clip_only",
)

_SETTING_KEYS = (
    "ai_provider_mode",
    "ollama_base_url",
    "ollama_text_model",
    "ollama_vision_model",
    "ollama_keep_alive",
    "ollama_timeout_sec",
    "gemini_api_key",
    "gemini_model",
)

# 30-minute in-memory TTL cache for search query expansion:
# key = (mode, model, normalized_query) -> (expires_monotonic, payload)
_QUERY_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_QUERY_CACHE_TTL_SEC = 1800.0


class QueryExpansionSchema(BaseModel):
    intent_hint: str = Field(description="一句繁體中文簡短說明使用者可能想找的物品類型")
    suggested_categories: list[str] = Field(
        default_factory=list,
        description="1 到 3 個最可能的主分類（從包袋、皮夾證件、3C電子、鑰匙吊飾、水壺雨傘、服飾配件、文具書籍、運動玩具、其他中挑選）",
    )
    suggested_keywords: list[str] = Field(
        default_factory=list,
        description="4 到 8 個具體物品子類別、同義詞或外觀特徵關鍵字（繁體中文）",
    )
    followup_question: str | None = Field(
        default=None,
        description="若搜尋詞較模糊時，提出一句簡短具體的釐清問題；若已明確可為 null",
    )
    followup_options: list[str] = Field(
        default_factory=list,
        description="對應 followup_question 的 2 到 4 個簡短選項",
    )


def mask_secret(secret: str | None) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••" + s[-2:]
    return f"{s[:4]}••••{s[-4:]}"


def clear_query_cache() -> None:
    _QUERY_CACHE.clear()


def _defaults_from_env() -> dict[str, Any]:
    s = get_settings()
    mode = s.AI_PROVIDER_MODE if s.AI_PROVIDER_MODE in VALID_AI_MODES else "auto_ollama_first"
    return {
        "ai_provider_mode": mode,
        "ollama_base_url": s.OLLAMA_BASE_URL.rstrip("/"),
        "ollama_text_model": s.OLLAMA_TEXT_MODEL,
        "ollama_vision_model": s.OLLAMA_VISION_MODEL,
        "ollama_keep_alive": s.OLLAMA_KEEP_ALIVE,
        "ollama_timeout_sec": int(s.OLLAMA_TIMEOUT_SEC),
        "gemini_api_key": s.GEMINI_API_KEY,
        "gemini_model": s.GEMINI_MODEL,
    }


def get_ai_config(db: Session | None = None) -> dict[str, Any]:
    cfg = _defaults_from_env()
    rows: list[SystemSetting] = []
    if db is not None:
        rows = list(db.exec(select(SystemSetting).where(SystemSetting.key.in_(_SETTING_KEYS))).all())  # type: ignore[attr-defined]
    else:
        try:
            with Session(get_engine()) as session:
                rows = list(session.exec(select(SystemSetting).where(SystemSetting.key.in_(_SETTING_KEYS))).all())  # type: ignore[attr-defined]
        except Exception:
            rows = []

    for row in rows:
        if row.key == "ollama_timeout_sec":
            try:
                cfg[row.key] = max(5, min(120, int(row.value)))
            except ValueError:
                pass
        elif row.key == "ollama_base_url":
            val = (row.value or "").strip().rstrip("/")
            if val:
                cfg[row.key] = val
        elif row.key == "ai_provider_mode":
            if row.value in VALID_AI_MODES:
                cfg[row.key] = row.value
        elif row.key == "gemini_api_key":
            # Explicitly stored empty string means user cleared key in admin
            cfg[row.key] = row.value
        elif row.value:
            cfg[row.key] = row.value
    return cfg


def save_ai_config(db: Session, updates: dict[str, Any]) -> dict[str, Any]:
    for key, raw_val in updates.items():
        if key not in _SETTING_KEYS:
            continue
        val = str(raw_val if raw_val is not None else "").strip()
        if key == "ollama_base_url":
            val = val.rstrip("/")
        if key == "ai_provider_mode" and val not in VALID_AI_MODES:
            continue
        if key == "ollama_timeout_sec":
            try:
                val = str(max(5, min(120, int(val))))
            except ValueError:
                val = "30"
        existing = db.get(SystemSetting, key)
        if existing is None:
            db.add(SystemSetting(key=key, value=val, updated_at=utcnow()))
        else:
            existing.value = val
            existing.updated_at = utcnow()
            db.add(existing)
    db.commit()
    clear_query_cache()
    return get_ai_config(db)


def _provider_chain(mode: str, has_gemini_key: bool) -> list[str]:
    if mode == "local_clip_only":
        return []
    if mode == "ollama_only":
        return ["ollama"]
    if mode == "gemini_only":
        return ["gemini"] if has_gemini_key else []
    if mode == "auto_gemini_first":
        return ["gemini", "ollama"] if has_gemini_key else ["ollama"]
    # default auto_ollama_first
    return ["ollama", "gemini"] if has_gemini_key else ["ollama"]


def _pil_to_b64_jpeg(im: Image.Image, max_size: int = 512) -> str:
    work = im.convert("RGB")
    if max(work.size) > max_size:
        work = work.copy()
        work.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    buf = BytesIO()
    work.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_multiview_grid(crops: list[Image.Image], tile_size: int = 384) -> Image.Image:
    """Arrange up to 4 multi-angle cutouts into one 2x2 contact sheet so VLMs see all 4 views reliably."""
    from PIL import ImageDraw

    slots = list(crops[:4])
    while len(slots) < 4:
        slots.append(slots[-1])
    grid = Image.new("RGB", (tile_size * 2, tile_size * 2), (245, 247, 248))
    draw = ImageDraw.Draw(grid)
    positions = [(0, 0), (tile_size, 0), (0, tile_size), (tile_size, tile_size)]
    for idx, (im, (px, py)) in enumerate(zip(slots, positions), start=1):
        tile = im.convert("RGB").copy()
        tile.thumbnail((tile_size - 8, tile_size - 8), Image.Resampling.LANCZOS)
        ox = px + (tile_size - tile.width) // 2
        oy = py + (tile_size - tile.height) // 2
        grid.paste(tile, (ox, oy))
        draw.rectangle([px + 6, py + 6, px + 54, py + 26], fill=(15, 118, 110))
        draw.text((px + 12, py + 10), f"V{idx}", fill=(255, 255, 255))
    return grid


def _extract_json_text(raw: str) -> str:
    s = (raw or "").strip()
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        return s[start : end + 1]
    return s


def _normalize_item_features(data: dict[str, Any]) -> dict[str, Any]:
    from app.worker.features import CATEGORIES, MATERIALS

    raw_cat = str(data.get("category") or "").strip()
    cat = CATEGORY_ALIASES.get(raw_cat, raw_cat)
    data["category"] = cat if cat in CATEGORIES else None
    if data.get("material") not in MATERIALS:
        data["material"] = "其他"
    raw_sub = str(data.get("subcategory") or "").strip()
    sub = SUBCATEGORY_ALIASES.get(raw_sub, raw_sub) or None
    # Preserve concise VLM subcategories (2-12 chars) instead of erasing unrecognized everyday nouns
    if sub and 2 <= len(sub) <= 12:
        data["subcategory"] = sub
    else:
        data["subcategory"] = None
    rot = int(data.get("upright_rotation_cw") or 0)
    data["upright_rotation_cw"] = rot if rot in (0, 90, 180, 270) else 0
    data["colors"] = normalize_colors(data.get("colors"))
    return data


def _build_vision_prompt(
    ocr_hint: str,
    physical_priors: dict[str, Any] | None = None,
    has_som: bool = False,
    has_detail: bool = False,
    critique_context: str | None = None,
) -> str:
    from app.worker.features import CATEGORIES, COLOR_PALETTE, MATERIALS, SUBCATEGORIES

    sub_summary = "；".join(f"{c}({'/'.join(subs)})" for c, subs in SUBCATEGORIES.items())
    img_desc = ["圖1為高解析去背主視角", "圖2為 V1–V4 四角度拼圖"]
    if has_som:
        img_desc.append("附圖含 Set-of-Mark 原圖（OBJ 框為主體實際比例、T 框為文字位置，可用於確認去背有無切斷邊緣）")
    if has_detail:
        img_desc.append("附圖含 D1–D4 2× 細節顯微特寫拼圖（專供看清小字、品牌與材質紋理）")

    priors_clause = ""
    if physical_priors:
        lab_cols = "、".join(physical_priors.get("lab_colors") or [])
        hi_ocr = " / ".join(physical_priors.get("high_conf_ocr") or [])
        priors_clause = (
            "\n- 【CV 光學物理先驗（客觀量測參考）】："
            f"長寬比={physical_priors.get('aspect_ratio', '?')}、"
            f"實心度={physical_priors.get('solidity', '?')}、"
            f"表面反光={physical_priors.get('surface_gloss', '?')}"
            + (f"、白平衡物理主色={lab_cols}" if lab_cols else "")
            + (f"、高信心 OCR={hi_ocr}" if hi_ocr else "")
        )
    ocr_clause = (
        f"\n- OCR 偵測參考文字（若含身分證號/電話等個資切勿寫入公開欄位）：{ocr_hint[:120]}"
        if ocr_hint
        else ""
    )
    critique_clause = f"\n- 【藍軍覆核任務】：{critique_context}" if critique_context else ""

    return (
        f"你是台灣校園失物招領系統的高精度視覺建檔 AI。{'；'.join(img_desc)}。\n"
        "請先比對所有視角與顯微特寫的實際可見零件（如拉鍊、背帶、金屬鑰匙齒、滾輪按鍵、USB插頭、眼鏡框、杯蓋握把、摺疊布面或印刷標籤），嚴格遵守下列規則：\n"
        "1. 先於 visual_evidence 列出 3–5 個肉眼確實看見的具體結構零件或印刷字，再於 caption 用 20–45 字客觀描寫外形、零件、質感與色彩，切勿臆測畫面中沒有的配件。\n"
        f"2. category 必須嚴格從下列 {len(CATEGORIES)} 選 1：{','.join(CATEGORIES)}（只有完全不屬於前幾類才選其他）。\n"
        "3. 【易混淆圓柱／長條物客觀區分（只依實際畫面特徵判斷）】：\n"
        "   - 只有真正看得到「傘布皺摺、傘骨、彎鉤/伸縮傘柄或傘套束帶」才歸為『水壺雨傘 → 摺疊傘/長柄傘』。\n"
        "   - 只有看得到「堅硬金屬/雙層塑膠/陶瓷飲水杯身、瓶蓋或杯耳」且無商業零售飲料貼紙，才歸為『水壺雨傘 → 保溫杯/馬克杯/隨行杯/透明水壺』。\n"
        "   - 只有真正具備「商業密封飲料/零食包裝＋食品印刷標籤或容量ml字樣」才歸為『飲料食品』。\n"
        "   - 其餘 3C 配件（滑鼠、充電器、耳機、行動電源）、包袋、皮夾證件、鑰匙吊飾請依實體特徵直接歸類。\n"
        f"4. subcategory 請填 2–6 字台灣常用精準物品名詞（優先參考：{sub_summary}）。\n"
        f"5. colors 選 1–2 個主色，僅限：{','.join(COLOR_PALETTE.keys())}。\n"
        f"6. material 僅限：{','.join(MATERIALS)}。\n"
        "7. tags 請產出 6–10 個高檢索價值繁體中文標籤，涵蓋：①品類俗稱 ②實見構造部件 ③材質質感 ④紋理/配件 ⑤使用情境。\n"
        "8. confidence 請誠實自評 0.0–1.0（特徵明確給 0.85–0.98；若影像模糊、去背異常或難以判別請給 <=0.65）。\n"
        "9. upright_rotation_cw：依圖1判斷是否橫躺或倒置，回傳順時針轉正角度 90、180 或 270；已正立則回傳 0。"
        f"{priors_clause}{ocr_clause}{critique_clause}"
    )


def _detect_consistency_conflict(res: dict[str, Any], ocr_text: str) -> str | None:
    """Deterministic post-verifier catching contradictions between visual evidence/caption/OCR and category."""
    cat = res.get("category") or ""
    blob = " ".join(
        [
            str(res.get("caption") or ""),
            " ".join(str(v) for v in (res.get("visual_evidence") or [])),
            str(res.get("subcategory") or ""),
            ocr_text or "",
        ]
    )
    if any(k in blob for k in ("滑鼠", "滾輪", "耳機", "行動電源", "充電器", "USB")) and cat != "3C電子":
        return f"視覺證據指向 3C 電子零件，但分類為 {cat}"
    if any(k in blob for k in ("原翠", "茶裏王", "純喫茶", "寶礦力", "御茶園")) and cat != "飲料食品":
        return f"OCR/畫面含明確商業飲品品牌，但分類為 {cat}"
    if any(k in blob for k in ("馬克杯", "保溫杯", "保溫瓶")) and cat == "飲料食品":
        return "重複使用杯壺不應歸為飲料食品"
    if any(k in blob for k in ("拉鍊長夾", "皮革短夾", "卡槽")) and cat not in {"皮夾證件", "包袋"}:
        return f"視覺證據指向皮夾卡夾，但分類為 {cat}"
    return None


def _call_ollama_vision(
    cfg: dict[str, Any],
    crops_blurred: list[Image.Image],
    ocr_hint: str,
    physical_priors: dict[str, Any] | None = None,
    som_image: Image.Image | None = None,
    detail_sheet: Image.Image | None = None,
    critique_context: str | None = None,
) -> dict[str, Any] | None:
    from app.worker.features import ItemFeaturesSchema

    prompt = _build_vision_prompt(
        ocr_hint,
        physical_priors=physical_priors,
        has_som=som_image is not None,
        has_detail=detail_sheet is not None,
        critique_context=critique_context,
    )
    hero_img = crops_blurred[0]
    vision_images = [_pil_to_b64_jpeg(hero_img, max_size=768)]
    if len(crops_blurred) > 1:
        vision_images.append(_pil_to_b64_jpeg(_make_multiview_grid(crops_blurred, tile_size=448), max_size=896))
    if som_image is not None:
        vision_images.append(_pil_to_b64_jpeg(som_image, max_size=512))
    if detail_sheet is not None:
        vision_images.append(_pil_to_b64_jpeg(detail_sheet, max_size=768))

    payload = {
        "model": cfg["ollama_vision_model"],
        "stream": False,
        "think": False,
        "keep_alive": cfg["ollama_keep_alive"],
        "options": {"num_ctx": 4096, "num_predict": 720, "temperature": 0.1},
        "format": ItemFeaturesSchema.model_json_schema(),
        "messages": [
            {"role": "system", "content": "嚴格輸出符合 JSON Schema 的繁體中文失物視覺特徵，先列實見證據再下分類，不可猜測未出現的配件或文字。"},
            {
                "role": "user",
                "content": prompt,
                "images": vision_images,
            },
        ],
    }
    vision_read_timeout = max(75.0, float(cfg["ollama_timeout_sec"]) * 2.5)
    timeout = httpx.Timeout(connect=3.0, read=vision_read_timeout, write=15.0, pool=5.0)
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(f"{cfg['ollama_base_url']}/api/chat", json=payload)
        resp.raise_for_status()
        content = _extract_json_text((resp.json().get("message") or {}).get("content") or "")
    if not content:
        return None
    parsed = ItemFeaturesSchema.model_validate_json(content)
    return _normalize_item_features(parsed.model_dump())


def _call_gemini_vision(
    cfg: dict[str, Any],
    crops_blurred: list[Image.Image],
    ocr_hint: str,
    physical_priors: dict[str, Any] | None = None,
    som_image: Image.Image | None = None,
    detail_sheet: Image.Image | None = None,
    critique_context: str | None = None,
) -> dict[str, Any] | None:
    from google import genai
    from google.genai import types
    from app.worker.features import ItemFeaturesSchema

    client = genai.Client(api_key=cfg["gemini_api_key"])
    prompt = _build_vision_prompt(
        ocr_hint,
        physical_priors=physical_priors,
        has_som=som_image is not None,
        has_detail=detail_sheet is not None,
        critique_context=critique_context,
    )
    contents: list[Any] = [prompt]
    send_imgs = [crops_blurred[0]]
    if len(crops_blurred) > 1:
        send_imgs.append(_make_multiview_grid(crops_blurred, tile_size=448))
    if som_image is not None:
        send_imgs.append(som_image)
    if detail_sheet is not None:
        send_imgs.append(detail_sheet)
    for im in send_imgs:
        buf = BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=90)
        contents.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"))

    try:
        resp = client.models.generate_content(
            model=cfg["gemini_model"],
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ItemFeaturesSchema,
                temperature=0.1,
            ),
        )
    except Exception as exc:
        if "404" in str(exc) and cfg.get("gemini_model") != "gemini-3.5-flash-lite":
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ItemFeaturesSchema,
                    temperature=0.1,
                ),
            )
        else:
            raise
    cleaned = _extract_json_text(resp.text or "")
    if not cleaned:
        return None
    parsed = ItemFeaturesSchema.model_validate_json(cleaned)
    return _normalize_item_features(parsed.model_dump())


def analyze_item_images_vlm(
    crops_blurred: list[Image.Image],
    ocr_hint: str,
    db: Session | None = None,
    return_diag: bool = False,
    physical_priors: dict[str, Any] | None = None,
    som_image: Image.Image | None = None,
    detail_sheet: Image.Image | None = None,
    seg_quality: str = "ok",
) -> Any:
    cfg = get_ai_config(db)
    chain = _provider_chain(cfg["ai_provider_mode"], bool(cfg.get("gemini_api_key")))
    last_err: str | None = None if chain else f"mode={cfg['ai_provider_mode']}"

    def _invoke(provider: str, use_extra_views: bool, critique: str | None) -> tuple[dict[str, Any] | None, str]:
        som_arg = som_image if use_extra_views else None
        det_arg = detail_sheet if use_extra_views else None
        if provider == "ollama":
            return (
                _call_ollama_vision(cfg, crops_blurred, ocr_hint, physical_priors, som_arg, det_arg, critique),
                f"ollama:{cfg['ollama_vision_model']}",
            )
        return (
            _call_gemini_vision(cfg, crops_blurred, ocr_hint, physical_priors, som_arg, det_arg, critique),
            f"gemini:{cfg['gemini_model']}",
        )

    primary_res: dict[str, Any] | None = None
    primary_provider: str | None = None
    primary_src = ""
    for provider in chain:
        try:
            res, src = _invoke(provider, use_extra_views=True, critique=None)
            if res is not None:
                primary_res = res
                primary_provider = provider
                primary_src = src
                break
        except Exception as exc:
            last_err = f"{provider}: {type(exc).__name__}: {exc}"
            logger.warning("VLM vision extraction failed for provider=%s: %s: %s", provider, type(exc).__name__, exc)
            continue

    if primary_res is None:
        return (None, last_err) if return_diag else None

    primary_res["_analyzer_source"] = primary_src
    primary_res["_cross_verified"] = False
    conflict = _detect_consistency_conflict(primary_res, ocr_hint)
    conf = float(primary_res.get("confidence") or 0.85)
    needs_second_pass = (
        conf < 0.70
        or primary_res.get("category") in (None, "其他")
        or seg_quality == "fallback"
        or conflict is not None
    )

    # Pass 2: Conditional heterogeneous cross-model red-team verification
    alt_providers = [p for p in chain if p != primary_provider]
    if needs_second_pass and alt_providers:
        critique = (
            f"初判為 {primary_res.get('category')}/{primary_res.get('subcategory')}（信心 {conf:.2f}），"
            f"描述：{primary_res.get('caption') or ''}。"
            + (f"偵測到潛在矛盾：{conflict}。" if conflict else "因信心偏低或去背異常，")
            + "請獨立重新檢視原圖 SoM 標記與 2× 顯微特寫，糾正任何誤判並給出最終結論。"
        )
        try:
            alt_res, alt_src = _invoke(alt_providers[0], use_extra_views=True, critique=critique)
            if alt_res is not None:
                alt_conf = float(alt_res.get("confidence") or 0.85)
                alt_conflict = _detect_consistency_conflict(alt_res, ocr_hint)
                if (conflict and not alt_conflict) or (alt_conf >= conf):
                    alt_res["_analyzer_source"] = f"{primary_src} -> {alt_src}"
                    alt_res["_cross_verified"] = True
                    primary_res = alt_res
                    conf = alt_conf
                else:
                    primary_res["_cross_verified"] = True
        except Exception as exc:
            logger.warning("Cross-model verification failed for provider=%s: %s", alt_providers[0], exc)

    primary_res["_needs_review"] = bool(conf < 0.65 or _detect_consistency_conflict(primary_res, ocr_hint) is not None)
    return (primary_res, None) if return_diag else primary_res


def _local_expand_query(query_text: str) -> dict[str, Any]:
    from app.search.engine import parse_query_cues
    from app.worker.features import CATEGORIES, SUBCATEGORIES

    q = (query_text or "").strip()
    cues = parse_query_cues(q)
    cats = list(dict.fromkeys(cues.get("categories") or []))
    kws: list[str] = [
        *(cues.get("subcategories") or []),
        *(cues.get("colors") or []),
        *(cues.get("materials") or []),
    ]

    # Intent heuristics for natural-language descriptions
    intent_rules = [
        (("飲料", "茶", "綠茶", "紅茶", "汽水", "咖啡", "奶茶", "零食"), "飲料食品", ["瓶裝綠茶", "瓶裝飲料", "罐裝飲料", "咖啡飲品", "礦泉水"]),
        (("喝水", "飲水", "杯", "壺", "瓶", "水"), "水壺雨傘", ["馬克杯", "保溫杯", "隨行杯", "水杯", "透明水壺"]),
        (("裝錢", "零錢", "卡", "證件", "錢包", "皮夾", "學生證"), "皮夾證件", ["短夾", "長夾", "零錢包", "悠遊卡套", "學生證"]),
        (("聽音樂", "耳機", "充電", "手機", "線", "滑鼠"), "3C電子", ["藍牙耳機", "行動電源", "充電器", "手機", "鍵盤滑鼠"]),
        (("背", "書包", "袋", "裝書"), "包袋", ["後背包", "斜背包", "手提包", "筆電包"]),
        (("鑰匙", "吊飾", "掛"), "鑰匙吊飾", ["家用鑰匙", "機車鑰匙", "娃娃吊飾"]),
        (("傘", "下雨", "遮雨"), "水壺雨傘", ["摺疊傘", "長柄傘"]),
        (("眼鏡", "帽", "外套", "手錶"), "服飾配件", ["眼鏡", "帽子", "外套", "手錶飾品"]),
    ]
    for triggers, cat, sub_kws in intent_rules:
        if any(t in q for t in triggers):
            if cat in CATEGORIES and cat not in cats:
                cats.append(cat)
            for k in sub_kws:
                if k not in kws:
                    kws.append(k)

    for c in cats[:2]:
        for sub in SUBCATEGORIES.get(c, [])[:3]:
            if sub not in kws:
                kws.append(sub)

    if not cats:
        cats = ["水壺雨傘", "包袋", "3C電子"]
    if not kws and q:
        kws = [q]

    return {
        "provider_badge": "本地 DirectML · CLIP 詞庫",
        "intent_hint": f"已根據「{q}」整理最可能的物品分類與關鍵字：" if q else "請輸入物品特徵或從分類快速縮小範圍",
        "suggested_categories": cats[:3],
        "suggested_keywords": kws[:8],
        "followup_question": None,
        "followup_options": [],
    }


def _sanitize_expansion(raw: QueryExpansionSchema, badge: str) -> dict[str, Any]:
    from app.worker.features import CATEGORIES

    cats: list[str] = []
    for c in raw.suggested_categories:
        mapped = CATEGORY_ALIASES.get(c.strip(), c.strip())
        if mapped in CATEGORIES and mapped not in cats:
            cats.append(mapped)

    kws: list[str] = []
    for k in raw.suggested_keywords:
        val = str(k).strip()
        if val and val not in kws:
            kws.append(val)

    opts: list[str] = []
    for o in raw.followup_options:
        val = str(o).strip()
        if val and val != "不確定" and val not in opts:
            opts.append(val)

    q_text = (raw.followup_question or "").strip() or None
    if len(opts) < 2:
        q_text = None
        opts = []

    return {
        "provider_badge": badge,
        "intent_hint": (raw.intent_hint or "").strip() or "AI 已為你推測可能物品分類與關鍵字：",
        "suggested_categories": cats[:3],
        "suggested_keywords": kws[:8],
        "followup_question": q_text,
        "followup_options": opts[:4],
    }


def _format_candidate_summary(candidate_summary: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for c in candidate_summary[:8]:
        name = c.get("subcategory") or c.get("category") or "未知"
        details = [
            "/".join(c.get("colors") or []),
            c.get("material") or "",
            c.get("brand_text") or "",
            c.get("location") or "",
        ]
        detail_str = "、".join(d for d in details if d)
        parts.append(f"{name}({detail_str})" if detail_str else name)
    return "；".join(parts) or "無"


def _call_ollama_expand(cfg: dict[str, Any], query_text: str, candidate_summary: list[dict[str, Any]]) -> dict[str, Any]:
    from app.worker.features import CATEGORIES

    cand_desc = _format_candidate_summary(candidate_summary)
    sys_prompt = (
        "你是台灣校園失物招領搜尋助手。"
        f"可用主分類僅限：{','.join(CATEGORIES)}。"
        "請根據使用者搜尋詞與『目前庫內候選』聯想可能物品分類與關鍵字（繁體中文），嚴格輸出 JSON。"
        "若庫內有多筆候選，followup_question 與 followup_options 必須嚴格根據庫內候選實際存在的差異（如顏色、子類、材質、外觀特徵、拾獲地點）提問，不可憑空捏造庫內沒有的選項。"
    )
    user_prompt = f"搜尋詞：{query_text}\n目前庫內候選：{cand_desc}"
    payload = {
        "model": cfg["ollama_text_model"],
        "stream": False,
        "think": False,
        "keep_alive": cfg["ollama_keep_alive"],
        "options": {"num_ctx": 2048, "num_predict": 320, "temperature": 0.1},
        "format": QueryExpansionSchema.model_json_schema(),
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    timeout = httpx.Timeout(connect=3.0, read=float(cfg["ollama_timeout_sec"]), write=10.0, pool=5.0)
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(f"{cfg['ollama_base_url']}/api/chat", json=payload)
        resp.raise_for_status()
        content = (resp.json().get("message") or {}).get("content") or ""
    parsed = QueryExpansionSchema.model_validate_json(content)
    return _sanitize_expansion(parsed, f"Ollama · {cfg['ollama_text_model']}")


def _call_gemini_expand(cfg: dict[str, Any], query_text: str, candidate_summary: list[dict[str, Any]]) -> dict[str, Any]:
    from google import genai
    from google.genai import types
    from app.worker.features import CATEGORIES

    cand_desc = _format_candidate_summary(candidate_summary)
    prompt = (
        f"你是台灣校園失物招領搜尋助手。可用主分類：{','.join(CATEGORIES)}。\n"
        f"使用者搜尋詞：{query_text}\n"
        f"目前庫內候選：{cand_desc}\n"
        "請推論使用者可能要找的物品分類、4-8個具體物品關鍵字或外觀特徵；"
        "若庫內有多筆候選，請嚴格根據庫內候選實際存在的差異（顏色、子類、材質、特徵或地點）提出一個簡短釐清提問與2-4個選項，不可捏造庫內沒有的選項。"
    )
    client = genai.Client(api_key=cfg["gemini_api_key"])
    resp = client.models.generate_content(
        model=cfg["gemini_model"],
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=QueryExpansionSchema,
            temperature=0.1,
        ),
    )
    parsed = QueryExpansionSchema.model_validate_json(resp.text or "{}")
    return _sanitize_expansion(parsed, f"Gemini · {cfg['gemini_model']}")


def expand_search_query(
    query_text: str,
    candidate_summary: list[dict[str, Any]] | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    q = (query_text or "").strip()
    if not q:
        return {
            "provider_badge": "本地 DirectML · CLIP 詞庫",
            "intent_hint": "",
            "suggested_categories": [],
            "suggested_keywords": [],
            "followup_question": None,
            "followup_options": [],
        }

    cfg = get_ai_config(db)
    mode = cfg["ai_provider_mode"]
    active_model = (
        cfg["gemini_model"]
        if mode in ("gemini_only", "auto_gemini_first") and cfg.get("gemini_api_key")
        else cfg["ollama_text_model"]
    )
    cache_key = (mode, active_model, q.lower())
    now_m = time.monotonic()
    cached = _QUERY_CACHE.get(cache_key)
    if cached and cached[0] > now_m:
        return dict(cached[1])

    chain = _provider_chain(mode, bool(cfg.get("gemini_api_key")))
    summary = candidate_summary or []
    for provider in chain:
        try:
            if provider == "ollama":
                res = _call_ollama_expand(cfg, q, summary)
            else:
                res = _call_gemini_expand(cfg, q, summary)
            _QUERY_CACHE[cache_key] = (now_m + _QUERY_CACHE_TTL_SEC, res)
            return dict(res)
        except Exception:
            continue

    fallback = _local_expand_query(q)
    _QUERY_CACHE[cache_key] = (now_m + _QUERY_CACHE_TTL_SEC, fallback)
    return dict(fallback)


def inspect_ollama_runtime(base_url: str) -> dict[str, Any]:
    url = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
    try:
        with httpx.Client(timeout=3.0) as client:
            tags_resp = client.get(f"{url}/api/tags")
            tags_resp.raise_for_status()
            raw_models = tags_resp.json().get("models") or []
            ps_resp = client.get(f"{url}/api/ps")
            loaded = ps_resp.json().get("models") or [] if ps_resp.status_code == 200 else []

            models: list[dict[str, Any]] = []
            for m in raw_models[:20]:
                name = m.get("name") or m.get("model") or ""
                if not name:
                    continue
                caps: list[str] = []
                try:
                    show_r = client.post(f"{url}/api/show", json={"model": name})
                    if show_r.status_code == 200:
                        caps = show_r.json().get("capabilities") or []
                except Exception:
                    pass
                models.append(
                    {
                        "name": name,
                        "size_gb": round(float(m.get("size") or 0) / (1024**3), 1),
                        "capabilities": caps,
                        "has_vision": "vision" in caps,
                    }
                )
        return {"online": True, "models": models, "loaded": loaded, "error": None}
    except Exception as exc:
        return {"online": False, "models": [], "loaded": [], "error": str(exc)}


def test_provider(provider: str, db: Session) -> dict[str, Any]:
    cfg = get_ai_config(db)
    t0 = time.perf_counter()
    try:
        if provider == "ollama":
            res = _call_ollama_expand(cfg, "喝水的黑色杯子", [])
            model = cfg["ollama_text_model"]
        elif provider == "gemini":
            if not cfg.get("gemini_api_key"):
                return {"ok": False, "latency_ms": 0, "model": cfg["gemini_model"], "result": None, "error": "尚未設定 Gemini API Key"}
            res = _call_gemini_expand(cfg, "喝水的黑色杯子", [])
            model = cfg["gemini_model"]
        else:
            return {"ok": False, "latency_ms": 0, "model": "", "result": None, "error": f"不支援的 provider: {provider}"}
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": True, "latency_ms": ms, "model": model, "result": res, "error": None}
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        model = cfg["ollama_text_model"] if provider == "ollama" else cfg["gemini_model"]
        return {"ok": False, "latency_ms": ms, "model": model, "result": None, "error": str(exc)}
