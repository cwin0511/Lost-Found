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
from app.db import get_engine, upsert_item_fts
from app.models import Item, ItemEmbedding, Location
from app.search.vocabulary import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, aliases_for_subcategory
from app.search.embeddings import blob_to_vec, get_embedder, vec_to_blob
from app.worker.segment import (
    assess_mask_quality,
    auto_white_balance,
    blur_sensitive_image,
    get_ocr_engine,
    make_center_fallback_mask,
    segment_image,
)

CATEGORIES = [
    "包袋",
    "皮夾證件",
    "3C電子",
    "鑰匙吊飾",
    "水壺雨傘",
    "飲料食品",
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
    "飲料食品": ["瓶裝綠茶", "瓶裝飲料", "罐裝飲料", "手搖飲料", "咖啡飲品", "礦泉水", "零食點心"],
    "服飾配件": ["帽子", "眼鏡", "外套", "圍巾手套", "手錶飾品"],
    "文具書籍": ["筆記本", "課本書籍", "鉛筆盒", "計算機", "剪刀"],
    "運動玩具": ["球具手套", "玩具模型", "球類", "飛盤滑板"],
    "其他": ["日常用品"],
}

MATERIALS = ["皮革", "帆布尼龍", "金屬", "塑膠矽膠", "玻璃陶瓷", "布料毛絨", "紙質", "其他"]

COLOR_PALETTE: dict[str, tuple[int, int, int]] = {
    "黑色": (28, 28, 32),
    "白色": (236, 236, 236),
    "灰色": (132, 136, 140),
    "銀色": (195, 202, 210),
    "金色": (212, 175, 55),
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

_MULTI_PROTOTYPES: dict[str, list[tuple[int, int, int]]] = {
    "藍色": [(22, 42, 92), (35, 92, 185), (105, 165, 230)],
    "綠色": [(22, 68, 42), (48, 145, 78), (118, 196, 138)],
    "紅色": [(115, 22, 32), (196, 42, 42), (225, 88, 82)],
    "棕色": [(78, 48, 28), (128, 82, 46), (168, 122, 82)],
    "黃色": [(212, 172, 32), (242, 212, 72)],
    "金色": [(186, 152, 54), (222, 192, 94)],
    "橘色": [(198, 92, 24), (236, 134, 48)],
    "紫色": [(78, 38, 118), (132, 72, 182), (176, 132, 214)],
    "粉紅色": [(212, 98, 142), (238, 158, 186)],
    "米色": [(216, 198, 166), (235, 224, 200)],
}

_CHROMATIC_NAMES: list[str] = []
_CHROMATIC_LAB_LIST: list[np.ndarray] = []
for _cname, _rgbs in _MULTI_PROTOTYPES.items():
    _lab_cv = cv2.cvtColor(np.array([_rgbs], dtype=np.uint8), cv2.COLOR_RGB2LAB)[0].astype(np.float32)
    for _row in _lab_cv:
        _CHROMATIC_NAMES.append(_cname)
        _CHROMATIC_LAB_LIST.append(
            np.array([_row[0] * (100.0 / 255.0), _row[1] - 128.0, _row[2] - 128.0], dtype=np.float32)
        )
_CHROMATIC_LAB = np.vstack(_CHROMATIC_LAB_LIST)

_PII_PATTERNS = [
    re.compile(r"\b[A-Z][1289]\d{8}\b"),  # 台灣身分證/居留證號
    re.compile(r"(?:\d[ -]?){12,19}"),     # 信用卡/金融卡/學號長數字
    re.compile(r"\b09\d{2}[-\s]?\d{6}\b"), # 手機號碼
]
_PII_KEYWORDS = ("身分證", "身份證", "健保卡", "信用卡", "金融卡", "學生證", "駕照", "護照", "居留證")


class ItemFeaturesSchema(BaseModel):
    # Autoregressive evidence-first decoding: list concrete observed parts BEFORE committing to category/tags
    visual_evidence: list[str] = Field(
        default_factory=list,
        description="先列出 3 到 5 個肉眼確實看到的具體結構零件、表面印字或材質細節（例如：雙指環握把、金屬刀刃、USB插孔、拉鍊頭）",
    )
    caption: str = Field(description="20-45 字精準繁體中文物品外觀描述，先描述外形、結構部件、表面質感與顏色（不可外洩個資號碼）")
    category: str = Field(description=f"依物品本身外觀判斷；必須為{'、'.join(CATEGORIES)}之一")
    subcategory: str = Field(description="具體物品子類別（2-6 字繁體中文常見名稱，如馬克杯、保溫杯、藍牙耳機、短夾）")
    colors: list[str] = Field(description="1 到 2 個主要顏色，僅限：黑色、白色、灰色、銀色、金色、紅色、藍色、綠色、黃色、橘色、紫色、粉紅色、棕色、米色")
    material: str = Field(description="主要材質（皮革、帆布尼龍、金屬、塑膠矽膠、玻璃陶瓷、布料毛絨、紙質、其他之一）")
    brand_text: str | None = Field(default=None, description="物品上清晰可見的品牌名稱或印刷字樣")
    has_logo: bool = Field(description="物品外觀是否有品牌商標或顯著印字")
    has_charm: bool = Field(description="物品是否附掛吊飾、掛繩或鑰匙圈")
    tags: list[str] = Field(description="6 到 10 個繁體中文多維度關鍵特徵標籤（含品類俗稱、外觀部件、表面質感、紋理配件與使用情境）")
    is_sensitive: bool = Field(description="是否含個人證件、信用卡號、手機等敏感個資")
    claim_hint: str | None = Field(default=None, description="僅管理員可見的認領核對線索（例如內部品牌標籤、背面刮痕或細節）")
    confidence: float = Field(default=0.85, ge=0.0, le=1.0, description="對此筆分類與描述的整體自評信心度（0.0 到 1.0）")
    upright_rotation_cw: int = Field(default=0, description="若物品在照片中橫躺或倒置，需順時針旋轉幾度才會正立：0、90、180 或 270")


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
    """對前景像素進行去高光、中心加權與標準 CIE Lab 色度分流＋多原型投票。"""
    pts_list: list[np.ndarray] = []
    wts_list: list[np.ndarray] = []
    erode_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

    for rgb, m in zip(rgbs, masks):
        fg_bin = (m >= 128).astype(np.uint8)
        fg = cv2.erode(fg_bin, erode_k) > 0
        if int(fg.sum()) < 64:
            fg = fg_bin > 0
        if int(fg.sum()) < 16:
            continue
        dist = cv2.distanceTransform(fg_bin, cv2.DIST_L2, 3)
        w = np.clip(dist[fg], 1.0, 24.0).astype(np.float32)
        pts = rgb[fg]
        if len(pts) > 2000:
            idx = np.linspace(0, len(pts) - 1, 2000, dtype=int)
            pts = pts[idx]
            w = w[idx]
        pts_list.append(pts)
        wts_list.append(w)

    if not pts_list:
        return ["灰色"]

    all_rgb = np.vstack(pts_list)
    all_w = np.concatenate(wts_list)
    lab_cv = cv2.cvtColor(all_rgb.reshape(1, -1, 3), cv2.COLOR_RGB2LAB)[0].astype(np.float32)
    l_star = lab_cv[:, 0] * (100.0 / 255.0)
    a_star = lab_cv[:, 1] - 128.0
    b_star = lab_cv[:, 2] - 128.0
    chroma = np.sqrt(a_star * a_star + b_star * b_star)

    # Suppress specular white highlights on dark or colored glossy objects
    med_l = float(np.median(l_star))
    med_c = float(np.median(chroma))
    if med_l < 78.0 or med_c >= 14.0:
        keep = ~((l_star > 88.0) & (chroma < 12.0))
        if int(keep.sum()) >= max(16, len(l_star) // 4):
            l_star = l_star[keep]
            a_star = a_star[keep]
            b_star = b_star[keep]
            chroma = chroma[keep]
            all_w = all_w[keep]

    achromatic_mask = chroma < 11.5
    votes: dict[str, float] = {}

    if achromatic_mask.any():
        l_ach = l_star[achromatic_mask]
        w_ach = all_w[achromatic_mask]
        for label, cond in (
            ("黑色", l_ach < 28.0),
            ("灰色", (l_ach >= 28.0) & (l_ach < 64.0)),
            ("銀色", (l_ach >= 64.0) & (l_ach < 82.0)),
            ("白色", l_ach >= 82.0),
        ):
            s = float(w_ach[cond].sum())
            if s > 0:
                votes[label] = votes.get(label, 0.0) + s

    chrom_mask = ~achromatic_mask
    if chrom_mask.any():
        l_ch = l_star[chrom_mask]
        a_ch = a_star[chrom_mask]
        b_ch = b_star[chrom_mask]
        c_ch = chroma[chrom_mask]
        w_ch = all_w[chrom_mask]

        # Warm indoor lighting white guard
        warm_white = (l_ch > 84.0) & (c_ch < 18.0) & (b_ch > 0.0) & (np.abs(a_ch) < 6.0)
        if warm_white.any():
            votes["白色"] = votes.get("白色", 0.0) + float(w_ch[warm_white].sum())

        real_ch = ~warm_white
        if real_ch.any():
            pix = np.stack([l_ch[real_ch], a_ch[real_ch], b_ch[real_ch]], axis=1)
            w_real = w_ch[real_ch]
            diff = pix[:, None, :] - _CHROMATIC_LAB[None, :, :]
            # Hue-weighted CIE Lab distance: downweight lightness L* so dark navy/green/red keep their hue
            dist_sq = 0.35 * (diff[:, :, 0] ** 2) + (diff[:, :, 1] ** 2) + (diff[:, :, 2] ** 2)
            best_idx = np.argmin(dist_sq, axis=1)
            for idx_p, w_val in zip(best_idx, w_real):
                cname = _CHROMATIC_NAMES[int(idx_p)]
                votes[cname] = votes.get(cname, 0.0) + float(w_val)

    if not votes:
        return ["灰色"]

    total_w = sum(votes.values()) + 1e-6
    ranked = sorted(votes.items(), key=lambda kv: kv[1], reverse=True)
    chosen: list[str] = [ranked[0][0]]
    primary_is_chrom = ranked[0][0] not in {"黑色", "灰色", "銀色", "白色"}

    for cname, vw in ranked[1:]:
        if len(chosen) >= top_k:
            break
        share = vw / total_w
        if primary_is_chrom and cname in {"黑色", "灰色", "銀色", "白色"}:
            if share < 0.28:
                continue
        elif share < 0.20:
            continue
        chosen.append(cname)
    return chosen or ["灰色"]


def detect_ocr_with_boxes(
    images: list[np.ndarray],
) -> tuple[str, bool, list[tuple[np.ndarray, str, float]]]:
    """執行 RapidOCR 擷取文字、敏感個資旗標，並回傳主圖高信心文字框供 SoM 與 2x 顯微拼圖使用。"""
    try:
        ocr = get_ocr_engine()
    except Exception:
        return "", False, []

    candidates: list[tuple[int, np.ndarray]] = [(i, img) for i, img in enumerate(images[:4])]
    for i, rgb in enumerate(images[:2]):
        candidates.append((-1 - i, cv2.rotate(rgb, cv2.ROTATE_90_CLOCKWISE)))

    texts: list[str] = []
    seen: set[str] = set()
    hero_boxes: list[tuple[np.ndarray, str, float]] = []
    is_sensitive = False
    for idx, rgb in candidates:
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
            if idx == 0 and conf >= 0.65:
                try:
                    box = np.asarray(item[0], dtype=np.int32)
                    hero_boxes.append((box, txt, conf))
                except Exception:
                    pass
            if any(p.search(txt) for p in _PII_PATTERNS) or any(k in txt for k in _PII_KEYWORDS):
                is_sensitive = True

    joined = " ".join(texts[:12])
    return joined[:300], is_sensitive, hero_boxes[:6]


def detect_ocr_and_pii(images: list[np.ndarray]) -> tuple[str, bool]:
    """執行 RapidOCR 擷取印刷文字（含 90° 旋轉補掃，避免橫放品牌字漏讀）並檢查是否含敏感個資。"""
    joined, is_sensitive, _ = detect_ocr_with_boxes(images)
    return joined, is_sensitive


def compute_physical_priors(
    rgb: np.ndarray,
    mask: np.ndarray,
    colors: list[str],
    ocr_boxes: list[tuple[np.ndarray, str, float]],
) -> dict[str, Any]:
    """Compute objective CV geometry, specularity, color, and high-conf OCR priors for VLM."""
    fg = mask >= 128
    aspect_ratio = 1.0
    solidity = 0.0
    spec_label = "霧面／消光"
    if fg.any():
        ys, xs = np.where(fg)
        bw = max(1, int(xs.max()) - int(xs.min()) + 1)
        bh = max(1, int(ys.max()) - int(ys.min()) + 1)
        aspect_ratio = round(max(bw, bh) / float(min(bw, bh)), 2)
        solidity = round(float(fg.sum()) / float(bw * bh), 2)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        fg_s = hsv[:, :, 1][fg]
        fg_v = hsv[:, :, 2][fg]
        spec_ratio = float(((fg_v > 228) & (fg_s < 42)).mean())
        if spec_ratio >= 0.14:
            spec_label = "亮面／高反光（金屬、玻璃或光滑塑膠）"
        elif spec_ratio >= 0.05:
            spec_label = "半亮面／微光澤"
    high_conf_ocr = [txt for _, txt, conf in ocr_boxes if conf >= 0.72][:6]
    return {
        "aspect_ratio": aspect_ratio,
        "solidity": solidity,
        "surface_gloss": spec_label,
        "lab_colors": colors[:2],
        "high_conf_ocr": high_conf_ocr,
    }


def build_som_context_image(
    rgb: np.ndarray,
    mask: np.ndarray,
    ocr_boxes: list[tuple[np.ndarray, str, float]],
    max_size: int = 512,
) -> Image.Image:
    """Set-of-Mark (SoM) annotated original context photo so VLM sees real scale + unclipped edges."""
    from PIL import ImageDraw

    im = Image.fromarray(rgb, mode="RGB").copy()
    orig_w, orig_h = im.size
    im.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    scale_x = im.width / float(max(1, orig_w))
    scale_y = im.height / float(max(1, orig_h))
    draw = ImageDraw.Draw(im)

    fg = mask >= 128
    if fg.any():
        ys, xs = np.where(fg)
        x0, y0 = int(xs.min() * scale_x), int(ys.min() * scale_y)
        x1, y1 = int(xs.max() * scale_x), int(ys.max() * scale_y)
        draw.rectangle([x0, y0, x1, y1], outline=(15, 118, 110), width=2)
        draw.rectangle([x0, max(0, y0 - 16), min(im.width - 1, x0 + 40), y0], fill=(15, 118, 110))
        draw.text((x0 + 4, max(0, y0 - 14)), "OBJ", fill=(255, 255, 255))

    for idx, (box, _, _) in enumerate(ocr_boxes[:4], start=1):
        xs_b = box[:, 0] * scale_x
        ys_b = box[:, 1] * scale_y
        bx0, by0 = int(max(0, xs_b.min())), int(max(0, ys_b.min()))
        bx1, by1 = int(min(im.width - 1, xs_b.max())), int(min(im.height - 1, ys_b.max()))
        if bx1 > bx0 + 4 and by1 > by0 + 4:
            draw.rectangle([bx0, by0, bx1, by1], outline=(217, 119, 6), width=2)
            draw.text((bx0 + 2, max(0, by0 - 12)), f"T{idx}", fill=(217, 119, 6))
    return im


def build_detail_zoom_sheet(
    rgb: np.ndarray,
    mask: np.ndarray,
    ocr_boxes: list[tuple[np.ndarray, str, float]],
    tile_size: int = 384,
) -> Image.Image | None:
    """Create a 2x2 macro detail sheet (D1-D4) from OCR text regions + highest-gradient foreground tiles."""
    from PIL import ImageDraw

    h, w = rgb.shape[:2]
    if min(h, w) < 160:
        return None

    crops: list[tuple[str, Image.Image]] = []
    # 1. Prioritize OCR text boxes (2x-3x zoom on logos/labels)
    for idx, (box, _, _) in enumerate(ocr_boxes[:2], start=1):
        x0, x1 = int(box[:, 0].min()), int(box[:, 0].max())
        y0, y1 = int(box[:, 1].min()), int(box[:, 1].max())
        pad = max(16, int(max(x1 - x0, y1 - y0) * 0.45))
        cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
        cx1, cy1 = min(w, x1 + pad), min(h, y1 + pad)
        if cx1 - cx0 >= 24 and cy1 - cy0 >= 16:
            crops.append((f"T{idx}", Image.fromarray(rgb[cy0:cy1, cx0:cx1], mode="RGB")))

    # 2. Fill remaining slots with highest-gradient foreground patches (zippers, buttons, clasps, textures)
    fg = mask >= 128
    if fg.any() and len(crops) < 4:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        grad = cv2.magnitude(gx, gy) * fg.astype(np.float32)

        ys, xs = np.where(fg)
        fx0, fx1 = int(xs.min()), int(xs.max())
        fy0, fy1 = int(ys.min()), int(ys.max())
        patch = max(64, int(min(fx1 - fx0, fy1 - fy0) * 0.36))
        step = max(32, patch // 2)
        scored_boxes: list[tuple[float, int, int, int, int]] = []
        for py in range(fy0, max(fy0 + 1, fy1 - patch + 1), step):
            for px in range(fx0, max(fx0 + 1, fx1 - patch + 1), step):
                py1, px1 = min(h, py + patch), min(w, px + patch)
                if float(fg[py:py1, px:px1].mean()) < 0.35:
                    continue
                score = float(grad[py:py1, px:px1].mean())
                scored_boxes.append((score, px, py, px1, py1))
        scored_boxes.sort(key=lambda t: t[0], reverse=True)
        chosen: list[tuple[int, int, int, int]] = []
        for _, px, py, px1, py1 in scored_boxes:
            if len(crops) >= 4:
                break
            if any(abs(px - ox) < patch * 0.55 and abs(py - oy) < patch * 0.55 for ox, oy, _, _ in chosen):
                continue
            chosen.append((px, py, px1, py1))
            crops.append((f"D{len(crops) + 1}", Image.fromarray(rgb[py:py1, px:px1], mode="RGB")))

    if not crops:
        return None
    while len(crops) < 4:
        crops.append(crops[-1])

    grid = Image.new("RGB", (tile_size * 2, tile_size * 2), (245, 247, 248))
    draw = ImageDraw.Draw(grid)
    positions = [(0, 0), (tile_size, 0), (0, tile_size), (tile_size, tile_size)]
    for (lbl, patch_im), (px, py) in zip(crops[:4], positions):
        tile = patch_im.copy()
        tile.thumbnail((tile_size - 8, tile_size - 8), Image.Resampling.LANCZOS)
        ox = px + (tile_size - tile.width) // 2
        oy = py + (tile_size - tile.height) // 2
        grid.paste(tile, (ox, oy))
        draw.rectangle([px + 6, py + 6, px + 54, py + 26], fill=(217, 119, 6))
        draw.text((px + 12, py + 10), lbl, fill=(255, 255, 255))
    return grid


_OFFLINE_SUBCLASS_PROTOTYPES: tuple[tuple[str, str, str], ...] = (
    ("包袋", "後背包", "有雙肩背帶與拉鍊的大容量後背包書包"),
    ("包袋", "手提包", "有手提握把的女士手提包或方形手袋"),
    ("包袋", "斜背包", "單肩斜背的郵差包或側背包"),
    ("包袋", "筆電包", "扁平手提筆電包或電腦保護套"),
    ("包袋", "購物袋", "帆布托特購物袋或印字環保提袋"),
    ("皮夾證件", "短夾", "對折皮革短夾或男用對開錢包皮夾"),
    ("皮夾證件", "長夾", "長方形拉鍊皮革長夾與卡夾錢包"),
    ("皮夾證件", "零錢包", "小型拉鍊零錢包或小巧收納包"),
    ("皮夾證件", "悠遊卡套", "裝有感應卡的證件套卡套或透明卡夾"),
    ("皮夾證件", "學生證", "印有大頭照與條碼的塑膠學生證或識別證"),
    ("皮夾證件", "身分證件", "深藍色或紅色封面護照本或個人證件本"),
    ("3C電子", "手機", "直立觸控螢幕智慧型手機與保護殼"),
    ("3C電子", "藍牙耳機", "白色無線藍牙耳機充電盒或頭戴式雙耳罩耳機"),
    ("3C電子", "行動電源", "長方形充電寶或行動電源電池組"),
    ("3C電子", "充電器", "帶有金屬插頭或USB插孔的手機充電器豆腐頭"),
    ("3C電子", "鍵盤滑鼠", "流線造型電腦滑鼠或無線按鍵鍵盤"),
    ("3C電子", "智慧手錶", "方形或圓形觸控螢幕智慧手錶與運動錶帶"),
    ("鑰匙吊飾", "家用鑰匙", "一串帶有鋸齒與圓孔的金屬鑰匙與鑰匙環"),
    ("鑰匙吊飾", "機車鑰匙", "黑色塑膠握柄配金屬齒狀的機車鑰匙"),
    ("鑰匙吊飾", "汽車遙控鑰匙", "附有解鎖按鍵與金屬鑰匙圈的汽車遙控器鑰匙"),
    ("鑰匙吊飾", "娃娃吊飾", "毛絨玩偶掛飾或掛鉤吊飾配件"),
    ("水壺雨傘", "保溫杯", "不鏽鋼圓柱體保溫瓶或保溫杯"),
    ("水壺雨傘", "馬克杯", "單側弧形握把的陶瓷馬克杯或咖啡水杯"),
    ("水壺雨傘", "隨行杯", "帶有飲水杯蓋的咖啡隨行杯或雙層飲料杯"),
    ("水壺雨傘", "透明水壺", "透明或半透明塑膠可重複裝水運動水壺"),
    ("水壺雨傘", "摺疊傘", "收合起來的布面摺疊雨傘配魔鬼氈傘帶或傘套"),
    ("水壺雨傘", "長柄傘", "長直傘身配彎鉤握把與傘尖的長柄雨傘"),
    ("飲料食品", "瓶裝綠茶", "貼有綠茶飲料印刷標籤的密封寶特瓶"),
    ("飲料食品", "瓶裝飲料", "貼有商業飲料商標與營養標示的寶特瓶飲料"),
    ("飲料食品", "罐裝飲料", "密封金屬鋁罐裝汽水或咖啡飲料"),
    ("飲料食品", "手搖飲料", "封口膜密封的手搖茶飲或外帶飲料杯"),
    ("飲料食品", "礦泉水", "貼有藍白色商標的密封礦泉水寶特瓶"),
    ("飲料食品", "零食點心", "彩色密封鋁箔或塑膠零食包裝袋"),
    ("服飾配件", "帽子", "有弧形帽簷的棒球帽或漁夫帽遮陽帽"),
    ("服飾配件", "眼鏡", "雙鏡片金屬或膠框近視眼鏡與太陽眼鏡"),
    ("服飾配件", "外套", "有袖子與拉鍊開合的防風外套或夾克"),
    ("服飾配件", "圍巾手套", "針織布料圍巾或保暖分指手套"),
    ("服飾配件", "手錶飾品", "指針圓錶盤金屬腕錶或手鍊項鍊"),
    ("文具書籍", "筆記本", "線圈裝訂或硬殼封面的筆記本記事本"),
    ("文具書籍", "課本書籍", "印刷彩頁封面的書本或厚教科書"),
    ("文具書籍", "鉛筆盒", "長條形布質或塑膠拉鍊鉛筆盒筆袋"),
    ("文具書籍", "計算機", "附小液晶螢幕與數字按鍵的掌上型計算機"),
    ("文具書籍", "剪刀", "雙指環握把與交叉金屬刀刃的辦公剪刀"),
    ("運動玩具", "球具手套", "網球羽毛球拍或皮革棒球手套"),
    ("運動玩具", "球類", "橘色籃球足球排球等圓形充氣運動球類"),
    ("運動玩具", "玩具模型", "立體造型塑膠模型公仔或積木玩具"),
    ("其他", "日常用品", "難以歸類的雜項一般個人日常用品工具"),
)

_OCR_BRAND_STOPWORDS = {
    "WIKIPED",
    "WIKIPEDIA",
    "DRIVER",
    "LICENSE",
    "LICENCE",
    "PASSPORT",
    "CARD",
    "LIKE",
    "WITH",
    "WHITE",
    "BLACK",
    "MADE",
    "CHINA",
    "TAIWAN",
}


def _extract_clean_brand_text(ocr_text: str) -> str | None:
    if not ocr_text:
        return None
    for raw_tok in ocr_text.split():
        tok = raw_tok.strip(".,'\"`~!@#$%^&*()[]{}<>:;?/\\|（）「」『』")
        if len(tok) < 2:
            continue
        if any(ch in tok for ch in ("（", "）", "(", ")")):
            continue
        if tok[0].isdigit():
            continue
        if tok.isascii():
            alpha_cnt = sum(1 for ch in tok if ch.isalpha())
            if alpha_cnt < 3:
                continue
            upper = tok.upper()
            if upper in _OCR_BRAND_STOPWORDS or any(sw in upper for sw in ("WIKIPED", "LICENSE", "LICENCE", "DRIVER")):
                continue
            return tok[:30]
        if any("\u4e00" <= ch <= "\u9fff" for ch in tok):
            return tok[:20]
    return None


def _knn_category_hint(mean_vec: np.ndarray, exclude_item_id: str | None = None) -> tuple[str | None, str | None, float]:
    """Use high-similarity VLM-verified items in DB as non-parametric fallback support."""
    if mean_vec.size < 16:
        return None, None, 0.0
    try:
        with Session(get_engine()) as db:
            rows = db.exec(
                select(ItemEmbedding, Item)
                .join(Item, Item.id == ItemEmbedding.item_id)
                .where(
                    ItemEmbedding.kind == "mean",
                    Item.status == "available",
                    Item.category.is_not(None),  # type: ignore[union-attr]
                )
            ).all()
    except Exception:
        return None, None, 0.0

    scored: list[tuple[float, str, str | None]] = []
    for emb, item in rows:
        if exclude_item_id and item.id == exclude_item_id:
            continue
        metrics = item.metrics_json if isinstance(item.metrics_json, dict) else {}
        if metrics.get("analyzer_source") == "offline:clip":
            continue
        vec = blob_to_vec(emb.vec_blob)
        if vec.shape != mean_vec.shape or not item.category:
            continue
        sim = float(np.dot(mean_vec, vec))
        if sim >= 0.78:
            scored.append((sim, item.category, item.subcategory))
    if not scored:
        return None, None, 0.0
    scored.sort(key=lambda t: t[0], reverse=True)
    top_sim, top_cat, top_sub = scored[0]
    if top_sim >= 0.84:
        return top_cat, top_sub, top_sim
    # Require top-3 category majority if similarity is moderate (0.78..0.84)
    votes: dict[str, float] = {}
    for sim, cat, _ in scored[:3]:
        votes[cat] = votes.get(cat, 0.0) + sim
    win_cat, win_score = max(votes.items(), key=lambda kv: kv[1])
    if win_cat == top_cat and len([1 for _, c, _ in scored[:3] if c == win_cat]) >= 2:
        return top_cat, top_sub, top_sim
    return None, None, 0.0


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

    proto_prompts = [desc for _, _, desc in _OFFLINE_SUBCLASS_PROTOTYPES]
    proto_vecs = embedder.encode_text(proto_prompts)
    proto_mean = np.asarray(img_vecs @ proto_vecs.T).mean(axis=0)
    use_prototypes = proto_mean.size == len(_OFFLINE_SUBCLASS_PROTOTYPES) and float(proto_mean.max() - proto_mean.min()) >= 1e-4

    subcategory: str | None = None
    subcategory_margin = 0.0
    if not use_prototypes:
        category, category_margin = _best_prompt_match(cat_scores, CATEGORIES, 0.008)
        if category is not None:
            sub_list = SUBCATEGORIES.get(category, ["日常用品"])
            sub_prompts = [f"這是一個{s}" for s in sub_list]
            sub_vecs = embedder.encode_text(sub_prompts)
            subcategory, subcategory_margin = _best_prompt_match(
                img_vecs @ sub_vecs.T,
                sub_list,
                0.008,
            )
    else:
        raw_cat_mean = np.asarray(cat_scores).mean(axis=0)
        cat_proto_scores: dict[str, list[tuple[str, float]]] = {c: [] for c in CATEGORIES}
        for (p_cat, p_sub, _), p_score in zip(_OFFLINE_SUBCLASS_PROTOTYPES, proto_mean):
            if p_cat in cat_proto_scores:
                cat_proto_scores[p_cat].append((p_sub, float(p_score)))

        knn_cat, knn_sub, knn_sim = _knn_category_hint(mean_vec)
        fused_cat_scores: list[float] = []
        for c_idx, c_name in enumerate(CATEGORIES):
            subs = sorted((s for _, s in cat_proto_scores.get(c_name, [])), reverse=True)
            if subs:
                top_proto = 0.65 * subs[0] + 0.35 * (sum(subs[:2]) / len(subs[:2]))
                fused = 0.78 * top_proto + 0.22 * float(raw_cat_mean[c_idx])
            else:
                fused = float(raw_cat_mean[c_idx])
            if knn_cat == c_name:
                fused += 0.035 if knn_sim >= 0.84 else 0.02
            fused_cat_scores.append(fused)

        fused_arr = np.asarray(fused_cat_scores, dtype=np.float32)
        order = np.argsort(fused_arr)
        best_c_idx = int(order[-1])
        category_margin = float(fused_arr[best_c_idx] - fused_arr[int(order[-2])])
        category = CATEGORIES[best_c_idx] if category_margin >= 0.002 else None

        if category is not None:
            sub_list = SUBCATEGORIES.get(category, ["日常用品"])
            sub_prompts = [f"這是一個{s}" for s in sub_list]
            sub_raw_mean = np.asarray(img_vecs @ embedder.encode_text(sub_prompts).T).mean(axis=0)
            proto_map = dict(cat_proto_scores.get(category, []))
            sub_fused = []
            for s_idx, s_name in enumerate(sub_list):
                p_val = proto_map.get(s_name, float(sub_raw_mean[s_idx]))
                val = 0.78 * p_val + 0.22 * float(sub_raw_mean[s_idx])
                if knn_cat == category and knn_sub == s_name:
                    val += 0.025
                sub_fused.append(val)
            if len(sub_list) == 1:
                subcategory = sub_list[0]
                subcategory_margin = 0.05
            else:
                sub_arr = np.asarray(sub_fused, dtype=np.float32)
                s_order = np.argsort(sub_arr)
                best_s_idx = int(s_order[-1])
                subcategory_margin = float(sub_arr[best_s_idx] - sub_arr[int(s_order[-2])])
                subcategory = sub_list[best_s_idx] if subcategory_margin >= 0.002 else None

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

    brand_text = None if is_sensitive else _extract_clean_brand_text(ocr_text)

    # Cylindrical object & OCR disambiguation: never mistake an umbrella for a beverage!
    ocr_norm = ocr_text.replace(" ", "")
    known_bev_brands = ("原翠", "茶裏王", "純喫茶", "麥香", "御茶園", "可口可樂", "舒跑", "寶礦力")
    matched_bev_brand = next((b for b in known_bev_brands if b in ocr_norm), None)
    has_umbrella_ocr = any(u in ocr_norm for u in ("雨傘", "摺疊傘", "晴雨傘", "自動傘", "折傘", "UMBRELLA"))
    has_bev_ocr = bool(matched_bev_brand or any(k in ocr_norm for k in ("礦泉水", "綠茶", "烏龍茶", "紅茶", "奶茶")))

    if has_umbrella_ocr:
        category = "水壺雨傘"
        subcategory = "摺疊傘"
    elif has_bev_ocr:
        category = "飲料食品"
        if "綠茶" in ocr_norm or "原翠" in ocr_norm:
            subcategory = "瓶裝綠茶"
        else:
            subcategory = "瓶裝飲料"
        material_candidate = "塑膠矽膠"
        material = "塑膠矽膠"
        if matched_bev_brand and not is_sensitive and not brand_text:
            brand_text = matched_bev_brand
    elif category == "飲料食品" and not has_bev_ocr:
        # Without commercial beverage OCR evidence, verify whether an apparent drink is actually an umbrella or bottle
        disambig_labels = ["摺疊傘", "透明水壺", "瓶裝飲料"]
        disambig_prompts = [
            "這是一把收合起來的布面摺疊雨傘或長柄傘，可見傘套、摺疊布料與傘柄",
            "這是一個可重複裝水的透明塑膠水壺或金屬保溫瓶容器",
            "這是一瓶超商販售的密封寶特瓶或鋁罐飲料，瓶身印有商業食品標籤",
        ]
        disambig_vecs = embedder.encode_text(disambig_prompts)
        pick, _ = _best_prompt_match(img_vecs @ disambig_vecs.T, disambig_labels, 0.0)
        if pick == "摺疊傘":
            category = "水壺雨傘"
            subcategory = "摺疊傘"
        elif pick == "透明水壺":
            category = "水壺雨傘"
            subcategory = "透明水壺"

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
    # Zero-shot visual attribute probes for richer offline tagging
    attr_pairs = [
        ("有握把", "側面帶有握把或手提把手的物品", "表面沒有握把的物品"),
        ("有吸管", "帶有飲水吸管或吸嘴的杯壺", "沒有吸管的物品"),
        ("有拉鍊", "表面有拉鍊開合的包袋或收納袋", "沒有拉鍊的物品"),
        ("有卡槽", "帶有卡片夾層或證件槽的皮夾卡套", "沒有卡槽的物品"),
        ("霧面質感", "表面呈現消光霧面質感的物品", "表面亮面反光的物品"),
        ("透明外觀", "外殼透明或半透明可見內部的物品", "完全不透明外殼的物品"),
    ]
    attr_prompts = [p for _, pos, neg in attr_pairs for p in (pos, neg)]
    attr_vecs = embedder.encode_text(attr_prompts)
    for idx_a, (tag_label, _, _) in enumerate(attr_pairs):
        if float(mean_vec @ attr_vecs[2 * idx_a]) > float(mean_vec @ attr_vecs[2 * idx_a + 1]) + 0.012:
            if tag_label not in tags:
                tags.append(tag_label)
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
    subcategory = (data.get("subcategory") or "").strip() or None
    if category not in CATEGORIES:
        category = None
        subcategory = None
    elif subcategory is not None and not (2 <= len(subcategory) <= 16):
        subcategory = None

    vlm_tags = [
        str(tag).strip()
        for tag in data.get("tags", [])
        if isinstance(tag, str) and tag.strip()
    ]
    known_subcategories = {
        candidate
        for candidates in SUBCATEGORIES.values()
        for candidate in candidates
    }
    filtered_vlm_tags = [
        tag
        for tag in vlm_tags
        if tag not in known_subcategories or tag == subcategory
    ]
    merged: list[str] = []
    if subcategory:
        merged.append(subcategory)
    if category:
        merged.append(category)
    # Keep VLM descriptive tags first so aliases never crowd them out
    merged.extend(filtered_vlm_tags)
    merged.extend(data.get("colors", []))
    if data.get("material"):
        merged.append(data["material"])
    if subcategory:
        merged.extend(aliases_for_subcategory(subcategory))
    data["category"] = category
    data["subcategory"] = subcategory
    data["tags"] = list(dict.fromkeys(merged))[:24]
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
    wb_rgbs: list[np.ndarray] = []
    fg_masks: list[np.ndarray] = []
    clean_crops: list[Image.Image] = []
    seg_quality = "ok"

    for p in sampled_paths:
        with Image.open(p) as im:
            rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"), dtype=np.uint8)
        if masks and p.name in masks:
            m = masks[p.name]
        else:
            _, m = segment_image(p)
        q_info = assess_mask_quality(m)
        analysis_mask = m
        if q_info["quality"] == "fallback":
            seg_quality = "fallback"
            analysis_mask = make_center_fallback_mask(rgb.shape[:2])
        raw_rgbs.append(rgb)
        wb_rgbs.append(auto_white_balance(rgb, analysis_mask))
        fg_masks.append(analysis_mask)
        clean_crops.append(_crop_foreground_on_neutral(rgb, analysis_mask))

    ocr_text, pii_detected, hero_ocr_boxes = detect_ocr_with_boxes([np.asarray(c) for c in clean_crops])
    # Also run OCR on raw hero RGB to get native-coordinate boxes for SoM & Detail Zoom
    _, raw_pii, raw_hero_boxes = detect_ocr_with_boxes([wb_rgbs[0]])
    is_sensitive = bool(is_sensitive_hint or pii_detected or raw_pii)
    colors = extract_dominant_colors(wb_rgbs, fg_masks)
    physical_priors = compute_physical_priors(wb_rgbs[0], fg_masks[0], colors, raw_hero_boxes or hero_ocr_boxes)

    som_image: Image.Image | None = None
    detail_sheet: Image.Image | None = None
    if is_sensitive:
        vlm_crops = [_crop_foreground_on_neutral(blur_sensitive_image(rgb, m), m) for rgb, m in zip(raw_rgbs, fg_masks)]
    else:
        vlm_crops = clean_crops
        som_image = build_som_context_image(raw_rgbs[0], fg_masks[0], raw_hero_boxes)
        detail_sheet = build_detail_zoom_sheet(raw_rgbs[0], fg_masks[0], raw_hero_boxes)

    from app.ai_provider import analyze_item_images_vlm

    vlm_data, analyzer_err = analyze_item_images_vlm(
        vlm_crops,
        "" if is_sensitive else ocr_text,
        return_diag=True,
        physical_priors=physical_priors,
        som_image=som_image,
        detail_sheet=detail_sheet,
        seg_quality=seg_quality,
    )
    if vlm_data is not None:
        vlm_data["is_sensitive"] = bool(is_sensitive or vlm_data.get("is_sensitive", False))
        if not vlm_data.get("colors"):
            vlm_data["colors"] = colors
        if vlm_data["is_sensitive"]:
            vlm_data["brand_text"] = None
        vlm_data["ocr_text"] = ocr_text
        vlm_data["_analyzer_error"] = None
        vlm_data["_seg_quality"] = seg_quality
        vlm_data["_physical_priors"] = physical_priors
        return _enrich_search_tags(vlm_data)

    offline = _offline_clip_extract(clean_crops, colors, ocr_text, is_sensitive)
    offline["ocr_text"] = ocr_text
    offline["_analyzer_source"] = "offline:clip"
    offline["_analyzer_error"] = analyzer_err
    offline["_seg_quality"] = seg_quality
    offline["_physical_priors"] = physical_priors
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
