from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from app.config import get_settings

_SESSION_CACHE: dict[str, Any] = {}
_OCR_ENGINE: Any | None = None
_OCR_PROVIDER: str = "uninitialized"
_OPENCL_READY: bool = False

try:
    if cv2.ocl.haveOpenCL():
        cv2.ocl.setUseOpenCL(True)
        _OPENCL_READY = bool(cv2.ocl.useOpenCL())
except Exception:
    _OPENCL_READY = False


def get_ocr_engine() -> Any:
    global _OCR_ENGINE, _OCR_PROVIDER
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        try:
            _OCR_ENGINE = RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
            _OCR_PROVIDER = "DmlExecutionProvider"
        except Exception:
            _OCR_ENGINE = RapidOCR()
            _OCR_PROVIDER = "CPUExecutionProvider"
    return _OCR_ENGINE


def get_opencl_status() -> str:
    if not _OPENCL_READY:
        return "disabled"
    try:
        return cv2.ocl.Device.getDefault().name() or "OpenCL"
    except Exception:
        return "OpenCL"


def ensure_u2net_home() -> Path:
    settings = get_settings()
    model_dir = settings.DATA_DIR / "models" / "u2net"
    model_dir.mkdir(parents=True, exist_ok=True)
    os.environ["U2NET_HOME"] = str(model_dir)
    return model_dir


def get_rembg_session(model_name: str = "isnet-general-use") -> Any:
    ensure_u2net_home()
    if model_name not in _SESSION_CACHE:
        from rembg import new_session

        _SESSION_CACHE[model_name] = new_session(
            model_name,
            providers=["DmlExecutionProvider", "CPUExecutionProvider"],
        )
    return _SESSION_CACHE[model_name]


def clean_foreground_mask(alpha: np.ndarray) -> np.ndarray:
    """保留靠近畫面中央的主要前景連通塊並修補細小破洞，回傳 uint8 (0 或 255)。"""
    h, w = alpha.shape[:2]
    binary = (alpha >= 128).astype(np.uint8)
    if binary.sum() == 0:
        return binary

    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
        binary, connectivity=8
    )
    if num_labels <= 1:
        return binary * 255

    cx_img, cy_img = w * 0.5, h * 0.5
    diag = float(np.hypot(w, h)) + 1e-6

    # Score each non-background component by area * centrality weight
    candidates: list[tuple[int, int, float, bool]] = []
    for lbl in range(1, num_labels):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        x, y, bw, bh = (
            int(stats[lbl, cv2.CC_STAT_LEFT]),
            int(stats[lbl, cv2.CC_STAT_TOP]),
            int(stats[lbl, cv2.CC_STAT_WIDTH]),
            int(stats[lbl, cv2.CC_STAT_HEIGHT]),
        )
        touches_border = x <= 1 or y <= 1 or (x + bw) >= (w - 1) or (y + bh) >= (h - 1)
        cx, cy = float(centroids[lbl][0]), float(centroids[lbl][1])
        dist_norm = float(np.hypot(cx - cx_img, cy - cy_img)) / diag
        border_pen = 0.35 if (touches_border and dist_norm > 0.12) else 1.0
        weight = area * max(0.20, 1.0 - 1.5 * dist_norm) * border_pen
        candidates.append((lbl, area, weight, touches_border))

    main_lbl, main_area, _, _ = max(candidates, key=lambda c: c[2])
    mx = int(stats[main_lbl, cv2.CC_STAT_LEFT])
    my = int(stats[main_lbl, cv2.CC_STAT_TOP])
    mbw = int(stats[main_lbl, cv2.CC_STAT_WIDTH])
    mbh = int(stats[main_lbl, cv2.CC_STAT_HEIGHT])
    max_gap = 0.12 * float(max(mbw, mbh))

    keep = np.zeros_like(binary)
    keep[labels == main_lbl] = 1
    for lbl, area, _, touches_border in candidates:
        if lbl == main_lbl:
            continue
        x = int(stats[lbl, cv2.CC_STAT_LEFT])
        y = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        gap = max(0, mx - (x + bw), x - (mx + mbw), my - (y + bh), y - (my + mbh))
        if (
            gap <= max_gap
            and area >= main_area * 0.03
            and not (touches_border and (gap > 2 or area < main_area * 0.15))
        ):
            keep[labels == lbl] = 1

    # Small closing to patch thin interior holes
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, kernel)

    # Fill enclosed holes
    inv = (1 - keep).astype(np.uint8)
    inv_num, inv_labels, inv_stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    for lbl in range(1, inv_num):
        x = int(inv_stats[lbl, cv2.CC_STAT_LEFT])
        y = int(inv_stats[lbl, cv2.CC_STAT_TOP])
        bw = int(inv_stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(inv_stats[lbl, cv2.CC_STAT_HEIGHT])
        area = int(inv_stats[lbl, cv2.CC_STAT_AREA])
        touches_border = x == 0 or y == 0 or (x + bw) == w or (y + bh) == h
        if not touches_border and area < (h * w * 0.02):
            keep[inv_labels == lbl] = 1

    return (keep * 255).astype(np.uint8)


def segment_image(
    image_path: Path,
    model_name: str = "isnet-general-use",
) -> tuple[np.ndarray, np.ndarray]:
    """去背並回傳 (rgb_uint8, mask_uint8[0|255])。"""
    from rembg import remove

    with Image.open(image_path) as im:
        rgb_pil = im.convert("RGB")
        rgb = np.asarray(rgb_pil, dtype=np.uint8)
        sess = get_rembg_session(model_name)
        rgba_pil = remove(rgb_pil, session=sess)
        rgba = np.asarray(rgba_pil, dtype=np.uint8)

    alpha = rgba[:, :, 3] if rgba.shape[2] == 4 else np.full(rgb.shape[:2], 255, dtype=np.uint8)
    mask = clean_foreground_mask(alpha)
    return rgb, mask


def save_colmap_mask(mask: np.ndarray, out_path: Path, dilate_px: int = 8) -> None:
    """輸出 COLMAP 專用遮罩（255=保留前景特徵，0=忽略背景）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    m = (mask >= 128).astype(np.uint8) * 255
    if dilate_px > 0:
        k = 2 * dilate_px + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        m = cv2.dilate(m, kernel)
    Image.fromarray(m, mode="L").save(out_path, format="PNG")


def make_masked_training_image(
    rgb: np.ndarray,
    mask: np.ndarray,
    out_path: Path,
    dilate_px: int = 4,
) -> None:
    """塗黑背景並向內安全外擴邊緣色彩，避免貼圖烘焙時黑邊滲色。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fg = (mask >= 128).astype(np.uint8)
    if dilate_px > 0:
        k = 2 * dilate_px + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        fg_dil = cv2.dilate(fg, kernel)
    else:
        fg_dil = fg

    out = rgb.copy()
    # Bleed foreground edge colors slightly outward into the 4px ring so TextureMesh never samples black
    if dilate_px > 0 and fg.sum() > 0:
        ring = (fg_dil > 0) & (fg == 0)
        if ring.any():
            inpaint_mask = ring.astype(np.uint8) * 255
            bgr = cv2.cvtColor(out, cv2.COLOR_RGB2BGR)
            bgr_inpaint = cv2.inpaint(bgr, inpaint_mask, inpaintRadius=4, flags=cv2.INPAINT_TELEA)
            out = cv2.cvtColor(bgr_inpaint, cv2.COLOR_BGR2RGB)

    out[fg_dil == 0] = 0
    Image.fromarray(out, mode="RGB").save(out_path, format="JPEG", quality=95)


def make_edge_extended_texture_image(
    rgb: np.ndarray,
    mask: np.ndarray,
    out_path: Path,
) -> None:
    """為 TextureMesh 產生無零亮度背景的專用影像：將最近前景色彩平滑向外延展至背景並限制在 [16, 245]，消除接縫勻光除以零溢位。"""
    from scipy.ndimage import distance_transform_edt

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fg = mask >= 128
    if not fg.any():
        Image.fromarray(np.clip(rgb, 16, 245).astype(np.uint8), mode="RGB").save(
            out_path, format="JPEG", quality=95
        )
        return

    indices = distance_transform_edt(~fg, return_distances=False, return_indices=True)
    extended = rgb[indices[0], indices[1]]
    blurred_bg = cv2.GaussianBlur(extended, (15, 15), sigmaX=5.0)
    blurred_bg = np.clip(blurred_bg, 16, 245).astype(np.uint8)
    out = blurred_bg.copy()
    out[fg] = np.clip(rgb[fg], 16, 255).astype(np.uint8)
    Image.fromarray(out, mode="RGB").save(out_path, format="JPEG", quality=95)


def blur_sensitive_image(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """針對敏感物件偵測 OCR 文字方塊與高對比條碼區塊並進行強力高斯模糊，避免個資外洩。"""
    fg = (mask >= 128).astype(np.uint8)
    if fg.sum() == 0:
        return rgb.copy()

    text_mask = np.zeros(rgb.shape[:2], dtype=np.uint8)
    try:
        ocr = get_ocr_engine()
        res, _ = ocr(rgb)
        if res:
            for item in res:
                box = np.asarray(item[0], dtype=np.int32)
                cv2.fillPoly(text_mask, [box], 255)
    except Exception:
        pass

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(grad_x, grad_y)
    high_freq = ((mag > 45.0) & (fg > 0)).astype(np.uint8) * 255

    k_rect = cv2.getStructuringElement(cv2.MORPH_RECT, (29, 13))
    text_regions = cv2.dilate(cv2.bitwise_or(text_mask, high_freq), k_rect)
    if int((text_regions > 0).sum()) < int(fg.sum() * 0.05):
        ys, xs = np.where(fg > 0)
        y0, y1 = int(np.percentile(ys, 20)), int(np.percentile(ys, 80))
        x0, x1 = int(np.percentile(xs, 20)), int(np.percentile(xs, 80))
        text_regions[y0:y1, x0:x1] = 255

    blurred = cv2.GaussianBlur(rgb, (51, 51), sigmaX=18)
    out = rgb.copy()
    apply_mask = (text_regions > 0) & (fg > 0)
    out[apply_mask] = blurred[apply_mask]
    return out
