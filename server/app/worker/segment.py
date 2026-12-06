from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

from app.config import get_settings

logger = logging.getLogger(__name__)
_SESSION_CACHE: dict[str, Any] = {}
_OCR_ENGINE: Any | None = None
_OCR_PROVIDER: str = "uninitialized"
_OPENCL_READY: bool = False
_OPENCL_FALLBACK_WARNED: set[str] = set()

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
            logger.info("RapidOCR initialized with DirectML requested for detector/classifier/recognizer")
        except Exception as exc:
            _OCR_ENGINE = RapidOCR()
            _OCR_PROVIDER = "CPUExecutionProvider"
            logger.warning(
                "RapidOCR DirectML initialization failed (%s): %s; using CPU",
                type(exc).__name__,
                exc,
            )
    return _OCR_ENGINE


def _session_providers(session: Any) -> list[str]:
    inner_session = getattr(session, "inner_session", None)
    get_providers = getattr(inner_session, "get_providers", None)
    return list(get_providers()) if callable(get_providers) else []


def _record_timing(timings_ms: dict[str, float] | None, name: str, elapsed_ms: float) -> None:
    if timings_ms is not None:
        timings_ms[name] = timings_ms.get(name, 0.0) + elapsed_ms


def get_image_backend_status(
    opencl_operations_used: set[str] | None = None,
) -> dict[str, Any]:
    return {
        "opencv_opencl_device": get_opencl_status(),
        "opencv_umat_operations": sorted(opencl_operations_used or ()),
        "rembg_session_providers": {
            name: _session_providers(session) for name, session in _SESSION_CACHE.items()
        },
        "ocr_provider_requested": _OCR_PROVIDER,
        "colmap_sift_matching": "not run",
    }


def _record_opencl_operation(
    operation: str,
    opencl_operations_used: set[str] | None,
) -> None:
    if opencl_operations_used is not None:
        opencl_operations_used.add(operation)


def get_opencl_status() -> str:
    if not _OPENCL_READY:
        return "disabled"
    try:
        return cv2.ocl.Device.getDefault().name() or "OpenCL"
    except Exception:
        return "OpenCL"


def _gaussian_blur(
    image: np.ndarray,
    kernel_size: tuple[int, int],
    sigma_x: float,
    opencl_operations_used: set[str] | None = None,
) -> np.ndarray:
    started = time.perf_counter()
    backend = "CPU"
    try:
        if (
            _OPENCL_READY
            and "GaussianBlur" not in _OPENCL_FALLBACK_WARNED
            and image.shape[0] * image.shape[1] >= 512 * 512
            and min(kernel_size) >= 51
        ):
            try:
                result = cv2.GaussianBlur(cv2.UMat(image), kernel_size, sigmaX=sigma_x)
                _record_opencl_operation("GaussianBlur", opencl_operations_used)
                backend = f"OpenCL:{get_opencl_status()}"
                return result.get() if isinstance(result, cv2.UMat) else np.asarray(result)
            except cv2.error as exc:
                logger.warning("OpenCL GaussianBlur unavailable; using CPU: %s", exc)
                _OPENCL_FALLBACK_WARNED.add("GaussianBlur")
        return cv2.GaussianBlur(image, kernel_size, sigmaX=sigma_x)
    finally:
        logger.debug(
            "Gaussian blur timing kernel=%s backend=%s elapsed_ms=%.2f",
            kernel_size,
            backend,
            (time.perf_counter() - started) * 1000,
        )


def _sobel_magnitude(
    rgb: np.ndarray,
    opencl_operations_used: set[str] | None = None,
) -> np.ndarray:
    started = time.perf_counter()
    backend = "CPU"
    try:
        if (
            _OPENCL_READY
            and "Sobel" not in _OPENCL_FALLBACK_WARNED
            and rgb.shape[0] * rgb.shape[1] >= 512 * 512
        ):
            try:
                gpu_rgb = cv2.UMat(rgb)
                gray = cv2.cvtColor(gpu_rgb, cv2.COLOR_RGB2GRAY)
                grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
                grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
                magnitude = cv2.magnitude(grad_x, grad_y)
                _record_opencl_operation("Sobel", opencl_operations_used)
                backend = f"OpenCL:{get_opencl_status()}"
                return magnitude.get()
            except cv2.error as exc:
                logger.warning("OpenCL Sobel unavailable; using CPU: %s", exc)
                _OPENCL_FALLBACK_WARNED.add("Sobel")

        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        return cv2.magnitude(grad_x, grad_y)
    finally:
        logger.debug(
            "Sobel timing backend=%s elapsed_ms=%.2f",
            backend,
            (time.perf_counter() - started) * 1000,
        )


def ensure_u2net_home() -> Path:
    settings = get_settings()
    model_dir = settings.DATA_DIR / "models" / "u2net"
    model_dir.mkdir(parents=True, exist_ok=True)
    os.environ["U2NET_HOME"] = str(model_dir)
    return model_dir


# Default to isnet-general-use: fast (<0.5s) on DirectML without VRAM/RAM OOM alongside 12B Ollama models
# (birefnet-general-lite 1024x1024 FP32 can spike >6GB VRAM/RAM on 16GB hosts).
DEFAULT_REMBG_MODEL = "isnet-general-use"


def get_rembg_session(model_name: str = DEFAULT_REMBG_MODEL) -> Any:
    ensure_u2net_home()
    if model_name not in _SESSION_CACHE:
        from rembg import new_session

        try:
            session = new_session(
                model_name,
                providers=["DmlExecutionProvider", "CPUExecutionProvider"],
            )
            chosen = model_name
        except Exception as exc:
            if model_name == "isnet-general-use":
                raise
            logger.warning(
                "rembg model %s failed to initialize (%s: %s); falling back to isnet-general-use",
                model_name,
                type(exc).__name__,
                exc,
            )
            session = new_session(
                "isnet-general-use",
                providers=["DmlExecutionProvider", "CPUExecutionProvider"],
            )
            chosen = "isnet-general-use"
        _SESSION_CACHE[model_name] = session
        logger.info(
            "rembg ONNX session model=%s providers=%s",
            chosen,
            _session_providers(session),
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


def assess_mask_quality(mask: np.ndarray) -> dict[str, Any]:
    """Evaluate foreground mask geometry to catch shattered or failed cutouts before VLM."""
    h, w = mask.shape[:2]
    fg = mask >= 128
    fg_ratio = float(fg.mean()) if h > 0 and w > 0 else 0.0
    if not fg.any():
        return {"fg_ratio": 0.0, "bbox_fill": 0.0, "quality": "fallback"}
    ys, xs = np.where(fg)
    bw = max(1, int(xs.max()) - int(xs.min()) + 1)
    bh = max(1, int(ys.max()) - int(ys.min()) + 1)
    bbox_fill = float(fg.sum()) / float(bw * bh)
    quality = "ok" if (0.025 <= fg_ratio <= 0.96 and bbox_fill >= 0.12) else "fallback"
    return {
        "fg_ratio": round(fg_ratio, 4),
        "bbox_fill": round(bbox_fill, 4),
        "quality": quality,
    }


def make_center_fallback_mask(shape: tuple[int, int]) -> np.ndarray:
    h, w = shape
    m = np.zeros((h, w), dtype=np.uint8)
    y0, y1 = max(1, int(h * 0.08)), max(2, int(h * 0.92))
    x0, x1 = max(1, int(w * 0.08)), max(2, int(w * 0.92))
    m[y0:y1, x0:x1] = 255
    return m


def decontaminate_foreground_edges(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Remove background color bleed along the 2px foreground contour using eroded inner-core pixels."""
    fg = (mask >= 128).astype(np.uint8)
    if int(fg.sum()) < 200:
        return rgb
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    core = cv2.erode(fg, k) > 0
    if int(core.sum()) < 64:
        return rgb
    ring = (fg > 0) & (~core)
    if not ring.any():
        return rgb
    from scipy.ndimage import distance_transform_edt

    indices = distance_transform_edt(~core, return_distances=False, return_indices=True)
    out = rgb.copy()
    out[ring] = rgb[indices[0][ring], indices[1][ring]]
    return out


def auto_white_balance(rgb: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    """Bounded Gray-World white balance (gains clamped to [0.85, 1.18]) for analysis copies."""
    arr = rgb.astype(np.float32)
    if mask is not None and mask.shape[:2] == rgb.shape[:2]:
        fg = mask >= 128
        sample = arr[fg] if int(fg.sum()) >= 64 else arr.reshape(-1, 3)
    else:
        sample = arr.reshape(-1, 3)
    means = sample.mean(axis=0)
    gray = float(means.mean())
    if gray < 12.0 or gray > 245.0:
        return rgb
    gains = np.clip(gray / np.maximum(means, 1.0), 0.85, 1.18)
    balanced = np.clip(arr * gains.reshape(1, 1, 3), 0, 255).astype(np.uint8)
    return balanced


def segment_image(
    image_path: Path,
    model_name: str = DEFAULT_REMBG_MODEL,
    timings_ms: dict[str, float] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """去背並回傳 (rgb_uint8, mask_uint8[0|255])。"""
    from rembg import remove

    decode_started = time.perf_counter()
    with Image.open(image_path) as im:
        rgb_pil = ImageOps.exif_transpose(im).convert("RGB")
        rgb = np.asarray(rgb_pil, dtype=np.uint8)
        decode_ms = (time.perf_counter() - decode_started) * 1000
        _record_timing(timings_ms, "image_decode_ms", decode_ms)

        session_started = time.perf_counter()
        sess = get_rembg_session(model_name)
        session_ms = (time.perf_counter() - session_started) * 1000
        _record_timing(timings_ms, "rembg_session_ms", session_ms)

        inference_started = time.perf_counter()
        rgba_pil = remove(rgb_pil, session=sess)
        inference_ms = (time.perf_counter() - inference_started) * 1000
        _record_timing(timings_ms, "rembg_inference_ms", inference_ms)
        rgba = np.asarray(rgba_pil, dtype=np.uint8)

    cleanup_started = time.perf_counter()
    alpha = rgba[:, :, 3] if rgba.shape[2] == 4 else np.full(rgb.shape[:2], 255, dtype=np.uint8)
    mask = clean_foreground_mask(alpha)
    cleanup_ms = (time.perf_counter() - cleanup_started) * 1000
    _record_timing(timings_ms, "mask_cleanup_ms", cleanup_ms)
    logger.debug(
        "Image segmentation timing size=%dx%d decode_ms=%.2f session_ms=%.2f inference_ms=%.2f mask_cleanup_ms=%.2f",
        rgb.shape[1],
        rgb.shape[0],
        decode_ms,
        session_ms,
        inference_ms,
        cleanup_ms,
    )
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
    opencl_operations_used: set[str] | None = None,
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
    blurred_bg = _gaussian_blur(
        extended,
        (15, 15),
        sigma_x=5.0,
        opencl_operations_used=opencl_operations_used,
    )
    blurred_bg = np.clip(blurred_bg, 16, 245).astype(np.uint8)
    out = blurred_bg.copy()
    out[fg] = np.clip(rgb[fg], 16, 255).astype(np.uint8)
    Image.fromarray(out, mode="RGB").save(out_path, format="JPEG", quality=95)


def blur_sensitive_image(
    rgb: np.ndarray,
    mask: np.ndarray,
    timings_ms: dict[str, float] | None = None,
    opencl_operations_used: set[str] | None = None,
) -> np.ndarray:
    """針對敏感物件偵測 OCR 文字方塊與高對比條碼區塊並進行強力高斯模糊，避免個資外洩。"""
    fg = (mask >= 128).astype(np.uint8)
    if fg.sum() == 0:
        return rgb.copy()

    text_mask = np.zeros(rgb.shape[:2], dtype=np.uint8)
    ocr_started = time.perf_counter()
    try:
        ocr = get_ocr_engine()
        res, _ = ocr(rgb)
        if res:
            for item in res:
                box = np.asarray(item[0], dtype=np.int32)
                cv2.fillPoly(text_mask, [box], 255)
    except Exception as exc:
        logger.warning(
            "Sensitive OCR failed (%s); continuing with edge-based text detection",
            type(exc).__name__,
        )
    finally:
        _record_timing(
            timings_ms,
            "sensitive_ocr_ms",
            (time.perf_counter() - ocr_started) * 1000,
        )
        logger.debug(
            "Sensitive OCR timing provider_requested=%s elapsed_ms=%.2f",
            _OCR_PROVIDER,
            (time.perf_counter() - ocr_started) * 1000,
        )

    sobel_started = time.perf_counter()
    mag = _sobel_magnitude(rgb, opencl_operations_used=opencl_operations_used)
    _record_timing(
        timings_ms,
        "sensitive_sobel_ms",
        (time.perf_counter() - sobel_started) * 1000,
    )
    high_freq = ((mag > 45.0) & (fg > 0)).astype(np.uint8) * 255

    k_rect = cv2.getStructuringElement(cv2.MORPH_RECT, (29, 13))
    morphology_started = time.perf_counter()
    text_regions = cv2.dilate(cv2.bitwise_or(text_mask, high_freq), k_rect)
    if int((text_regions > 0).sum()) < int(fg.sum() * 0.05):
        ys, xs = np.where(fg > 0)
        y0, y1 = int(np.percentile(ys, 20)), int(np.percentile(ys, 80))
        x0, x1 = int(np.percentile(xs, 20)), int(np.percentile(xs, 80))
        text_regions[y0:y1, x0:x1] = 255
    _record_timing(
        timings_ms,
        "sensitive_mask_processing_ms",
        (time.perf_counter() - morphology_started) * 1000,
    )

    blur_started = time.perf_counter()
    blurred = _gaussian_blur(
        rgb,
        (51, 51),
        sigma_x=18,
        opencl_operations_used=opencl_operations_used,
    )
    _record_timing(
        timings_ms,
        "sensitive_gaussian_blur_ms",
        (time.perf_counter() - blur_started) * 1000,
    )
    out = rgb.copy()
    apply_mask = (text_regions > 0) & (fg > 0)
    out[apply_mask] = blurred[apply_mask]
    return out
