from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from skimage.metrics import structural_similarity

SECTORS_8 = [
    ("正前方", -22.5, 22.5),
    ("右前方", 22.5, 67.5),
    ("右側", 67.5, 112.5),
    ("右後方", 112.5, 157.5),
    ("正後方", 157.5, 180.0),  # also -180 to -157.5
    ("左後方", -157.5, -112.5),
    ("左側", -112.5, -67.5),
    ("左前方", -67.5, -22.5),
]


def azimuth_to_sector(az_deg: float) -> str:
    az = ((az_deg + 180.0) % 360.0) - 180.0
    if az >= 157.5 or az < -157.5:
        return "正後方"
    for name, lo, hi in SECTORS_8:
        if name == "正後方":
            continue
        if lo <= az < hi:
            return name
    return "正前方"


def elevation_to_label(el_deg: float) -> str:
    if el_deg < -10.0:
        return "底部仰角"
    if el_deg < 22.5:
        return "平視"
    if el_deg < 50.0:
        return "俯角約 35°"
    return "高俯角"


@dataclass
class ViewMetric:
    name: str
    azimuth_deg: float
    elevation_deg: float
    sector: str
    elevation_label: str
    iou: float
    ssim: float
    score: float
    rgb_acc: float = 0.0


@dataclass
class QualityReport:
    passed: bool
    mean_iou: float
    mean_ssim: float
    mean_score: float
    per_view: list[ViewMetric]
    retake_guides: list[dict[str, Any]]
    mean_rgb_acc: float = 0.0


def evaluate_view(
    pred_rgb: np.ndarray,
    pred_mask: np.ndarray,
    gt_rgb: np.ndarray,
    gt_mask: np.ndarray,
) -> tuple[float, float, float]:
    """計算單一視角之 (iou, fg_ssim, score=0.5*iou+0.5*ssim)。"""
    pm = pred_mask > 127
    gm = gt_mask > 127
    inter = pm & gm
    union = pm | gm
    union_cnt = int(union.sum())
    inter_cnt = int(inter.sum())

    iou = float(inter_cnt) / float(union_cnt) if union_cnt > 0 else 0.0
    if inter_cnt < 64:
        return iou, 0.0, 0.5 * iou

    # Compute structural similarity map on grayscale [0, 1] with masked background so floor edges don't pollute SSIM
    pred_gray = cv2.cvtColor(pred_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    gt_gray = cv2.cvtColor(gt_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    pred_gray[~pm] = 0.0
    gt_gray[~gm] = 0.0

    # Restrict bounding box around union for speed while maintaining exact context padding
    ys, xs = np.where(union)
    pad = 12
    y0 = max(0, int(ys.min()) - pad)
    y1 = min(pred_gray.shape[0], int(ys.max()) + pad + 1)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(pred_gray.shape[1], int(xs.max()) + pad + 1)

    p_crop = pred_gray[y0:y1, x0:x1]
    g_crop = gt_gray[y0:y1, x0:x1]
    inter_crop = inter[y0:y1, x0:x1]

    min_dim = min(p_crop.shape[0], p_crop.shape[1])
    win_size = min(7, min_dim if min_dim % 2 == 1 else min_dim - 1)
    if win_size < 3:
        return iou, 0.0, 0.5 * iou

    _, ssim_map = structural_similarity(
        g_crop, p_crop, data_range=1.0, win_size=win_size, full=True
    )
    fg_ssim = float(np.clip(np.mean(ssim_map[inter_crop]), 0.0, 1.0))
    score = 0.5 * iou + 0.5 * fg_ssim
    return iou, fg_ssim, score


def evaluate_holdout_views(
    rendered_views: dict[str, tuple[np.ndarray, np.ndarray]],
    gt_views: dict[str, tuple[np.ndarray, np.ndarray]],
    view_angles: dict[str, tuple[float, float]],
    covered_train_angles: list[tuple[float, float]] | None = None,
    pass_iou_threshold: float = 0.90,
    pass_mean_threshold: float = 0.75,
    pass_view_threshold: float = 0.65,
) -> QualityReport:
    per_view: list[ViewMetric] = []
    for name, (pred_rgb, pred_mask) in rendered_views.items():
        if name not in gt_views:
            continue
        gt_rgb, gt_mask = gt_views[name]
        iou, ssim, score = evaluate_view(pred_rgb, pred_mask, gt_rgb, gt_mask)
        inter = (pred_mask > 127) & (gt_mask > 127)
        rgb_acc = (
            1.0
            - float(
                np.abs(pred_rgb[inter].astype(np.float32) - gt_rgb[inter].astype(np.float32)).mean()
                / 255.0
            )
            if int(inter.sum()) >= 64
            else 0.0
        )
        az, el = view_angles.get(name, (0.0, 0.0))
        per_view.append(
            ViewMetric(
                name=name,
                azimuth_deg=round(az, 1),
                elevation_deg=round(el, 1),
                sector=azimuth_to_sector(az),
                elevation_label=elevation_to_label(el),
                iou=round(iou, 4),
                ssim=round(ssim, 4),
                score=round(score, 4),
                rgb_acc=round(rgb_acc, 4),
            )
        )

    if not per_view:
        return QualityReport(
            passed=False,
            mean_iou=0.0,
            mean_ssim=0.0,
            mean_score=0.0,
            per_view=[],
            retake_guides=[
                {
                    "sector": "全部角度",
                    "elevation": "全角度",
                    "score": 0.0,
                    "reason": "無法建立有效驗證視角",
                    "hint": "請保持光線均勻並繞物品完整拍攝一圈",
                }
            ],
        )

    mean_iou = float(np.mean([v.iou for v in per_view]))
    mean_ssim = float(np.mean([v.ssim for v in per_view]))
    mean_score = float(np.mean([v.score for v in per_view]))
    mean_rgb_acc = float(np.mean([v.rgb_acc for v in per_view]))
    min_view_score = float(min(v.score for v in per_view))

    passed = (
        (mean_iou >= pass_iou_threshold)
        and (mean_score >= pass_mean_threshold)
        and (min_view_score >= pass_view_threshold)
    )

    guides: list[dict[str, Any]] = []
    seen_buckets: set[tuple[str, str]] = set()
    for v in sorted(per_view, key=lambda x: x.score):
        needs_guide = v.score < pass_view_threshold or (
            not passed and (v.score < pass_mean_threshold or v.iou < pass_iou_threshold)
        )
        if not needs_guide:
            continue
        key = (v.sector, v.elevation_label)
        if key in seen_buckets:
            continue
        seen_buckets.add(key)
        if v.iou < 0.88:
            reason = "輪廓吻合度不足"
        elif v.ssim < 0.60:
            reason = "紋理清晰度不足"
        else:
            reason = "整體重建相似度未達門檻"
        guides.append(
            {
                "sector": v.sector,
                "elevation": v.elevation_label,
                "azimuth_deg": v.azimuth_deg,
                "elevation_deg": v.elevation_deg,
                "score": round(v.score, 4),
                "reason": reason,
                "hint": f"請於「{v.sector} {v.elevation_label}」角度放慢移動速度補拍 4–6 張清晰照片",
            }
        )

    # Also detect completely uncovered 45-degree azimuth sectors in training views
    if covered_train_angles:
        covered_sectors = {azimuth_to_sector(az) for az, _ in covered_train_angles}
        for sec_name, lo, hi in SECTORS_8:
            if sec_name not in covered_sectors:
                mid_az = 180.0 if sec_name == "正後方" else 0.5 * (lo + hi)
                guides.append(
                    {
                        "sector": sec_name,
                        "elevation": "平視 / 俯角約 35°",
                        "azimuth_deg": mid_az,
                        "elevation_deg": 20.0,
                        "score": 0.0,
                        "reason": "缺少此角度照片",
                        "hint": f"請補拍「{sec_name}」方位照片以確保 360° 完整覆蓋",
                    }
                )
                passed = False

    return QualityReport(
        passed=passed,
        mean_iou=round(mean_iou, 4),
        mean_ssim=round(mean_ssim, 4),
        mean_score=round(mean_score, 4),
        per_view=per_view,
        retake_guides=guides,
        mean_rgb_acc=round(mean_rgb_acc, 4),
    )


def save_holdout_comparison_image(
    rendered_views: dict[str, tuple[np.ndarray, np.ndarray]],
    gt_views: dict[str, tuple[np.ndarray, np.ndarray]],
    report: QualityReport,
    out_path: Path,
    max_rows: int = 6,
) -> None:
    """輸出視覺化對比圖：左=Holdout 真實照片、中=模型渲染、右=輪廓差異（綠=交集、紅=僅GT、藍=僅渲染）。"""
    rows = [v for v in report.per_view if v.name in rendered_views and v.name in gt_views][:max_rows]
    if not rows:
        return

    cell_w, cell_h = 280, 220
    header_h = 34
    pad = 8
    canvas_w = cell_w * 3 + pad * 4
    canvas_h = len(rows) * (cell_h + header_h + pad) + pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (248, 250, 252))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msjh.ttc", 15)
    except Exception:
        font = ImageFont.load_default()

    def _fit(arr: np.ndarray) -> Image.Image:
        im = Image.fromarray(arr, mode="RGB")
        im.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
        bg = Image.new("RGB", (cell_w, cell_h), (235, 238, 242))
        ox = (cell_w - im.width) // 2
        oy = (cell_h - im.height) // 2
        bg.paste(im, (ox, oy))
        return bg

    for r_idx, vm in enumerate(rows):
        y_top = pad + r_idx * (cell_h + header_h + pad)
        gt_rgb, gt_mask = gt_views[vm.name]
        pred_rgb, pred_mask = rendered_views[vm.name]

        # Build silhouette overlay diff
        diff = np.full(gt_rgb.shape, 240, dtype=np.uint8)
        gm = gt_mask > 127
        pm = pred_mask > 127
        diff[gm & pm] = [46, 160, 67]  # green = overlap
        diff[gm & (~pm)] = [220, 60, 60]  # red = missing
        diff[(~gm) & pm] = [50, 120, 220]  # blue = extra

        label = f"{vm.name} | {vm.sector} ({vm.elevation_label}) | IoU={vm.iou:.3f} SSIM={vm.ssim:.3f} Score={vm.score:.3f}"
        draw.text((pad, y_top + 6), label, fill=(20, 25, 35), font=font)

        gt_vis = gt_rgb.copy()
        gt_vis[~gm] = 240
        pred_vis = pred_rgb.copy()
        pred_vis[~pm] = 240

        y_img = y_top + header_h
        canvas.paste(_fit(gt_vis), (pad, y_img))
        canvas.paste(_fit(pred_vis), (pad * 2 + cell_w, y_img))
        canvas.paste(_fit(diff), (pad * 3 + cell_w * 2, y_img))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=92)
