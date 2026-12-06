from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

import cv2
import numpy as np
from PIL import Image, ImageOps

from app.search.embeddings import get_embedder
from app.worker.features import _crop_foreground_on_neutral, extract_item_features
from app.worker.segment import blur_sensitive_image, decontaminate_foreground_edges, segment_image


@dataclass
class PhotoItemResult:
    updates: dict
    embeddings: list[dict]


def _photo_quality(path: Path) -> tuple[float, float]:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((640, 640), Image.Resampling.BILINEAR)
        rgb = np.asarray(image, dtype=np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(gray.mean())
    exposure = max(0.0, 1.0 - abs(brightness - 128.0) / 128.0)
    return sharpness * exposure, sharpness


def select_hero_photo(image_paths: list[Path]) -> tuple[Path, float]:
    """Choose one sharp, reasonably exposed image for the static catalog photo."""
    if not image_paths:
        raise ValueError("至少需要一張照片才能建立物品")
    ranked = [(_photo_quality(path), path) for path in image_paths]
    (score, sharpness), path = max(ranked, key=lambda pair: pair[0][0])
    if score <= 0.0:
        raise ValueError("照片亮度不足或無法讀取，請重新拍攝")
    return path, sharpness


def _save_cutout(
    rgb: np.ndarray,
    mask: np.ndarray,
    path: Path,
    write_thumbnail: bool = True,
) -> None:
    if mask.shape != rgb.shape[:2]:
        raise ValueError("去背遮罩尺寸與原始照片不一致")
    foreground = mask >= 128
    if not foreground.any():
        raise ValueError("無法辨識照片中的物品，請使用背景簡單且物品完整入鏡的照片")
    if float(foreground.mean()) >= 0.995:
        raise ValueError("無法從背景分離物品，請更換背景較簡單的照片")

    ys, xs = np.where(foreground)
    pad = max(8, int(max(ys.max() - ys.min(), xs.max() - xs.min()) * 0.08))
    y0 = max(0, int(ys.min()) - pad)
    y1 = min(rgb.shape[0], int(ys.max()) + pad + 1)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(rgb.shape[1], int(xs.max()) + pad + 1)
    clean_rgb = decontaminate_foreground_edges(rgb, mask)
    alpha = cv2.GaussianBlur(mask, (0, 0), sigmaX=0.8)
    rgba = np.dstack((clean_rgb, alpha))[y0:y1, x0:x1]
    cutout = Image.fromarray(rgba, mode="RGBA")
    cutout.thumbnail((1600, 1600), Image.Resampling.LANCZOS)

    path.parent.mkdir(parents=True, exist_ok=True)
    cutout.save(path, format="PNG", optimize=True)
    if write_thumbnail:
        canvas = Image.new("RGBA", (512, 512), (245, 247, 248, 255))
        thumb = cutout.copy()
        thumb.thumbnail((464, 464), Image.Resampling.LANCZOS)
        canvas.alpha_composite(thumb, ((512 - thumb.width) // 2, (512 - thumb.height) // 2))
        canvas.convert("RGB").save(path.with_name("thumb.jpg"), format="JPEG", quality=90, optimize=True)


def process_photo_item(
    image_paths: list[Path],
    out_dir: Path,
    is_sensitive_hint: bool = False,
) -> PhotoItemResult:
    """Create background-removed multi-view photos and searchable features without 3D reconstruction."""
    started = time.perf_counter()
    hero_path, sharpness = select_hero_photo(image_paths)
    segmented: list[tuple[Path, np.ndarray, np.ndarray]] = []
    masks: dict[str, np.ndarray] = {}
    for path in image_paths:
        rgb, mask = segment_image(path)
        segmented.append((path, rgb, mask))
        masks[path.name] = mask

    features = extract_item_features(
        image_paths,
        masks=masks,
        is_sensitive_hint=is_sensitive_hint,
    )
    rot_cw = int(features.get("upright_rotation_cw") or 0)
    rot_code = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }.get(rot_cw)

    is_sensitive = bool(features.get("is_sensitive"))
    crops: list[Image.Image] = []
    photo_files: list[str] = []
    hero_rgb: np.ndarray | None = None
    hero_mask: np.ndarray | None = None

    for index, (path, rgb, mask) in enumerate(segmented):
        if rot_code is not None:
            rgb = cv2.rotate(rgb, rot_code)
            mask = cv2.rotate(mask, rot_code)
        if is_sensitive:
            rgb = blur_sensitive_image(rgb, mask)
        photo_name = f"photo_{index:03d}.png"
        _save_cutout(rgb, mask, out_dir / photo_name, write_thumbnail=False)
        photo_files.append(photo_name)
        crops.append(_crop_foreground_on_neutral(rgb, mask, size=224))
        if path == hero_path:
            hero_rgb, hero_mask = rgb, mask

    if hero_rgb is None or hero_mask is None:
        raise ValueError("無法找到最佳照片，請重新拍攝")
    _save_cutout(hero_rgb, hero_mask, out_dir / "photo.png")

    vectors = get_embedder().encode_images(crops).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-8
    mean_vector = vectors.mean(axis=0)
    mean_vector /= float(np.linalg.norm(mean_vector)) + 1e-8
    elapsed_ms = (time.perf_counter() - started) * 1000

    allowed_feature_keys = (
        "category",
        "subcategory",
        "colors",
        "material",
        "brand_text",
        "has_logo",
        "has_charm",
        "ocr_text",
        "tags",
        "is_sensitive",
        "caption",
        "claim_hint",
    )
    updates = {key: features[key] for key in allowed_feature_keys if key in features}
    updates.update(
        {
            "status": "available",
            "render_mode": "photo",
            "quality_score": round(sharpness / (sharpness + 100.0), 4),
            "dims_cm": None,
            "retake_guides": [],
            "metrics_json": {
                "photo_only": True,
                "background_removed": True,
                "hero_photo": hero_path.name,
                "photo_files": photo_files,
                "photo_count": len(photo_files),
                "photo_processing_ms": round(elapsed_ms, 2),
                "analyzer_source": features.get("_analyzer_source") or "unknown",
                "analyzer_error": features.get("_analyzer_error"),
                "seg_quality": features.get("_seg_quality") or "ok",
                "vlm_confidence": features.get("confidence"),
                "visual_evidence": features.get("visual_evidence") or [],
                "cross_verified": bool(features.get("_cross_verified", False)),
                "needs_review": bool(features.get("_needs_review", False)),
                "physical_priors": features.get("_physical_priors"),
            },
        }
    )
    return PhotoItemResult(
        updates=updates,
        embeddings=[
            *(
                {"kind": f"view_{index}", "vec": vector.tolist()}
                for index, vector in enumerate(vectors)
            ),
            {"kind": "mean", "vec": mean_vector.tolist()},
        ],
    )
