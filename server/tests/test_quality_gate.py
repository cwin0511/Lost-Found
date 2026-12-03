import numpy as np

from app.worker.quality import evaluate_holdout_views, evaluate_view


def _textured_patch(seed: int = 42):
    rng = np.random.default_rng(seed)
    rgb = np.zeros((240, 240, 3), dtype=np.uint8)
    mask = np.zeros((240, 240), dtype=np.uint8)
    mask[40:200, 50:190] = 255
    yy, xx = np.mgrid[0:240, 0:240]
    pattern = ((np.sin(xx * 0.18) + np.cos(yy * 0.15)) * 55 + 128).clip(20, 240).astype(np.uint8)
    noise = rng.integers(-12, 12, size=(240, 240), dtype=np.int16)
    for c in range(3):
        ch = np.clip(pattern.astype(np.int16) + noise + c * 15, 0, 255).astype(np.uint8)
        rgb[:, :, c] = ch
    rgb[mask == 0] = 0
    return rgb, mask


def test_quality_gate_perfect_and_degraded():
    gt_rgb, gt_mask = _textured_patch()

    # Perfect match -> > 0.98
    iou, ssim, score = evaluate_view(gt_rgb, gt_mask, gt_rgb, gt_mask)
    assert iou == 1.0
    assert ssim > 0.99
    assert score > 0.98

    # Shifted silhouette & darkened/blurred texture -> score drops & retake guide emitted
    bad_rgb = np.roll(gt_rgb, shift=40, axis=1)
    bad_mask = np.roll(gt_mask, shift=40, axis=1)

    report = evaluate_holdout_views(
        rendered_views={
            "v_good.jpg": (gt_rgb, gt_mask),
            "v_bad.jpg": (bad_rgb, bad_mask),
        },
        gt_views={
            "v_good.jpg": (gt_rgb, gt_mask),
            "v_bad.jpg": (gt_rgb, gt_mask),
        },
        view_angles={
            "v_good.jpg": (0.0, 15.0),
            "v_bad.jpg": (-135.0, 35.0),
        },
    )
    assert not report.passed
    assert any(g["sector"] == "左後方" and "俯角約 35°" in g["elevation"] for g in report.retake_guides)


def test_quality_gate_detects_missing_sector():
    gt_rgb, gt_mask = _textured_patch()
    # Provide train views covering only front (-45..45), missing back sectors
    train_angles = [(float(az), 20.0) for az in range(-40, 45, 10)]
    report = evaluate_holdout_views(
        rendered_views={"v0.jpg": (gt_rgb, gt_mask)},
        gt_views={"v0.jpg": (gt_rgb, gt_mask)},
        view_angles={"v0.jpg": (0.0, 20.0)},
        covered_train_angles=train_angles,
    )
    assert not report.passed
    missing_sectors = {g["sector"] for g in report.retake_guides if g["reason"] == "缺少此角度照片"}
    assert "正後方" in missing_sectors
    assert "右側" in missing_sectors
