from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
import logging
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable, Iterator

import numpy as np
import trimesh

from app.config import get_settings
from app.worker.colmap_io import (
    SparseModel,
    compute_object_frame,
    compute_view_angles,
    estimate_dims_cm_from_arcore,
    has_trajectory_folding,
    parse_sparse_txt,
    run_model_converter,
    write_sparse_txt,
)
from app.worker.postprocess import (
    carve_visual_hull_mesh,
    clean_and_decimate_mesh,
    compute_train_mask_iou,
    export_glb_under_limit,
    filter_mesh_by_train_masks,
    level_uv_texture_multiview,
    supplement_missing_silhouette,
)
from app.worker.preprocess import FrameInfo, normalize_and_select_frames
from app.worker.quality import evaluate_holdout_views, save_holdout_comparison_image
from app.worker.render import (
    generate_mesh_previews,
    generate_photo_spin_preview,
    render_colmap_views,
)
from app.worker.segment import (
    blur_sensitive_image,
    get_image_backend_status,
    get_opencl_status,
    make_edge_extended_texture_image,
    make_masked_training_image,
    save_colmap_mask,
    segment_image,
)

ProgressCb = Callable[[str, int], None]
logger = logging.getLogger(__name__)


@contextmanager
def _measure_stage(timings_ms: dict[str, float], name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        timings_ms[name] = timings_ms.get(name, 0.0) + (
            time.perf_counter() - started
        ) * 1000


@dataclass
class ReconResult:
    status: str  # available | needs_retake | failed
    render_mode: str  # mesh | photo
    quality_score: float | None
    mean_iou: float | None = None
    mean_ssim: float | None = None
    elapsed_sec: float = 0.0
    n_input_frames: int = 0
    n_selected_frames: int = 0
    n_registered: int = 0
    n_holdout: int = 0
    glb_size_mb: float | None = None
    dims_cm: dict[str, float] | None = None
    retake_guides: list[dict[str, Any]] = field(default_factory=list)
    metrics_json: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


def _run_cmd(cmd: list[str], cwd: Path, timeout: int | None = None) -> subprocess.CompletedProcess:
    cwd.mkdir(parents=True, exist_ok=True)
    stage = Path(cmd[0]).stem
    if len(cmd) > 1:
        stage = f"{stage}/{cmd[1]}"
    started = time.perf_counter()
    try:
        res = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        logger.info(
            "External stage timing stage=%s elapsed_ms=%.2f",
            stage,
            (time.perf_counter() - started) * 1000,
        )
    if res.returncode != 0:
        tail = (res.stderr or res.stdout or "")[-800:]
        raise RuntimeError(
            f"Command failed ({res.returncode}): {cmd[0]} {cmd[1] if len(cmd) > 1 else ''}\n{tail}"
        )
    return res


def _colmap_build_supports_gpu(output: str) -> bool:
    lowered = output.lower()
    if "without gpu support" in lowered:
        return False
    return "with gpu support" in lowered


@lru_cache(maxsize=4)
def _colmap_has_gpu_support(colmap_bin: str) -> bool:
    result = subprocess.run(
        [colmap_bin, "-h"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    output = f"{result.stdout}\n{result.stderr}"
    if result.returncode != 0:
        raise RuntimeError(
            f"Unable to inspect COLMAP GPU support ({result.returncode}): {output[-800:]}"
        )
    return _colmap_build_supports_gpu(output)


@lru_cache(maxsize=1)
def _nvidia_gpu_available() -> bool:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return False
    try:
        result = subprocess.run(
            [nvidia_smi, "-L"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        logger.warning("nvidia-smi timed out; COLMAP will use CPU")
        return False
    return result.returncode == 0 and "GPU " in result.stdout


def _resolve_colmap_gpu(colmap_bin: str, mode: str) -> bool:
    if mode == "off":
        return False
    if mode not in {"auto", "on"}:
        raise ValueError(f"Unsupported COLMAP_GPU mode: {mode}")

    if not _colmap_has_gpu_support(colmap_bin):
        if mode == "on":
            raise RuntimeError(
                "COLMAP_GPU=on requires a COLMAP binary built with GPU support"
            )
        logger.info("COLMAP binary has no GPU support; SIFT and matching will use CPU")
        return False
    if mode == "on":
        return True
    if not _nvidia_gpu_available():
        logger.info("No NVIDIA CUDA GPU detected; COLMAP SIFT and matching will use CPU")
        return False
    return True


def _select_holdout_names(
    train_candidates: list[str],
) -> list[str]:
    """依已註冊影格順序等距抽出約 10% 驗證視角（至少 4 張），避免相鄰幀同時被抽走形成連貫缺口。"""
    ordered = sorted(train_candidates)
    n = len(ordered)
    k = max(4, int(round(0.10 * n)))
    k = min(k, max(1, n // 3))
    lo = 1 if n > 6 else 0
    hi = n - 2 if n > 6 else n - 1
    idxs = np.linspace(lo, hi, k, dtype=int)
    picked: list[str] = []
    seen: set[str] = set()
    for i in idxs:
        name = ordered[int(i)]
        if name not in seen:
            seen.add(name)
            picked.append(name)
    return picked


def _get_foreground_points_xyz(
    model: SparseModel,
    train_masks: dict[str, np.ndarray],
) -> np.ndarray:
    """唯讀擷取落在 train_views 前景遮罩內之稀疏 3D 點座標（不刪改 train_sparse 共視軌跡）。"""
    pts_list: list[np.ndarray] = []
    for pt in model.points3d.values():
        obs = 0
        fg_obs = 0
        for img_id, _ in pt.track:
            pose = model.images.get(img_id)
            if pose is None or pose.name not in train_masks:
                continue
            cam = model.cameras[pose.camera_id]
            fx, fy, cx, cy = cam.intrinsics_pinhole
            cam_pt = pose.R @ pt.xyz + pose.tvec
            if cam_pt[2] <= 0.05:
                continue
            u = int(round(fx * (cam_pt[0] / cam_pt[2]) + cx))
            v = int(round(fy * (cam_pt[1] / cam_pt[2]) + cy))
            if 0 <= u < cam.width and 0 <= v < cam.height:
                obs += 1
                if train_masks[pose.name][v, u] > 127:
                    fg_obs += 1
        if obs > 0 and (fg_obs / float(obs)) >= 0.60 and fg_obs >= 1:
            pts_list.append(pt.xyz)
    if not pts_list:
        return np.zeros((0, 3), dtype=np.float64)
    return np.asarray(pts_list, dtype=np.float64)


def _hs_hist(img_path: Path) -> np.ndarray:
    import cv2

    bgr = cv2.imread(str(img_path))
    if bgr is None:
        return np.zeros((32, 32), dtype=np.float32)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
    cv2.normalize(hist, hist)
    return hist


def _is_stationary_camera(
    frames: list[FrameInfo],
    frame_poses: dict[str, dict[str, Any]] | None,
) -> bool:
    """若任一掃描階段（≥4 張）之手機方位角總跨距 < 90°，判定為固定手機、旋轉物品拍攝。"""
    if not frame_poses:
        return False
    by_session: dict[str, list[float]] = {}
    for f in frames:
        pose = frame_poses.get(f.src_path.name)
        if not pose or "az" not in pose:
            continue
        try:
            az = ((float(pose["az"]) % 360.0) + 360.0) % 360.0
        except (TypeError, ValueError):
            continue
        by_session.setdefault(f.session, []).append(az)

    for vals in by_session.values():
        if len(vals) < 4:
            continue
        vals.sort()
        gaps = [vals[i + 1] - vals[i] for i in range(len(vals) - 1)]
        gaps.append(360.0 - vals[-1] + vals[0])
        span = 360.0 - max(gaps)
        if span < 90.0:
            return True
    return False


def _run_sequential_sfm(
    colmap_bin: str,
    norm_dir: Path,
    selected_paths: list[Path],
    work_dir: Path,
    log_cwd: Path,
    single_camera: bool,
    mask_path: Path | None = None,
    filter_stationary: bool = False,
    use_gpu: bool = False,
) -> tuple[Path | None, int, bool]:
    """針對對稱物體或全域匹配對折之序列拍攝，使用相鄰時序匹配（保留鄰近桌面特徵過渡暗面）+ 首尾閉環配對重建。"""
    import cv2

    seq_db = work_dir / "colmap_seq.db"
    seq_sparse_root = work_dir / "sparse_seq"
    if seq_db.exists():
        seq_db.unlink()
    if seq_sparse_root.exists():
        shutil.rmtree(seq_sparse_root, ignore_errors=True)
    seq_sparse_root.mkdir(parents=True, exist_ok=True)

    seq_feat_cmd = [
        colmap_bin,
        "feature_extractor",
        "--database_path",
        str(seq_db),
        "--image_path",
        str(norm_dir),
        "--ImageReader.single_camera",
        "1" if single_camera else "0",
        "--ImageReader.camera_model",
        "SIMPLE_RADIAL",
        "--FeatureExtraction.use_gpu",
        "1" if use_gpu else "0",
        "--SiftExtraction.peak_threshold",
        "0.002",
        "--SiftExtraction.max_num_features",
        "8192",
    ]
    if mask_path is not None:
        seq_feat_cmd.extend(["--ImageReader.mask_path", str(mask_path)])
    _run_cmd(seq_feat_cmd, log_cwd)
    seq_match_cmd = [
        colmap_bin,
        "sequential_matcher",
        "--database_path",
        str(seq_db),
        "--FeatureMatching.use_gpu",
        "1" if use_gpu else "0",
        "--SequentialMatching.overlap",
        "15",
        "--SequentialMatching.quadratic_overlap",
        "0",
        "--SequentialMatching.loop_detection",
        "0",
    ]
    if filter_stationary:
        seq_match_cmd.extend(["--TwoViewGeometry.filter_stationary_matches", "1"])
    _run_cmd(seq_match_cmd, log_cwd)

    if len(selected_paths) >= 16:
        corr = float(
            cv2.compareHist(
                _hs_hist(selected_paths[0]),
                _hs_hist(selected_paths[-1]),
                cv2.HISTCMP_CORREL,
            )
        )
        if corr >= 0.65:
            pairs: list[str] = []
            k_end = min(6, len(selected_paths) // 4)
            head = [p.name for p in selected_paths[:k_end]]
            tail = [p.name for p in selected_paths[-k_end:]]
            for a in head:
                for b in tail:
                    pairs.append(f"{a} {b}")
            loop_file = work_dir / "loop_pairs.txt"
            loop_file.write_text("\n".join(pairs) + "\n", encoding="utf-8")
            try:
                _run_cmd(
                    [
                        colmap_bin,
                        "matches_importer",
                        "--database_path",
                        str(seq_db),
                        "--match_list_path",
                        str(loop_file),
                        "--match_type",
                        "pairs",
                        "--FeatureMatching.use_gpu",
                        "1" if use_gpu else "0",
                    ],
                    log_cwd,
                )
            except Exception:
                pass

    _run_cmd(
        [
            colmap_bin,
            "mapper",
            "--database_path",
            str(seq_db),
            "--image_path",
            str(norm_dir),
            "--output_path",
            str(seq_sparse_root),
        ],
        log_cwd,
    )
    submodels = [d for d in seq_sparse_root.iterdir() if d.is_dir()]
    best_sparse: Path | None = None
    best_reg = -1
    best_folded = True
    for sm in submodels:
        txt_tmp = work_dir / f"_probe_seq_{sm.name}"
        run_model_converter(colmap_bin, sm, txt_tmp, "TXT")
        parsed = parse_sparse_txt(txt_tmp)
        if len(parsed.images) > best_reg:
            best_reg = len(parsed.images)
            best_sparse = sm
            best_folded = has_trajectory_folding(parsed)
    return best_sparse, best_reg, best_folded


def _fallback_photo_mode(
    selected_paths: list[Path],
    out_dir: Path,
    masks: dict[str, np.ndarray] | None,
    view_angles: dict[str, tuple[float, float]] | None,
    t0: float,
    n_input: int,
    n_selected: int,
    n_registered: int,
    reason: str,
    dims_cm: dict[str, float] | None = None,
    segment_fn: Callable[[Path], tuple[np.ndarray, np.ndarray]] = segment_image,
    stage_timings_ms: dict[str, float] | None = None,
    approved_photo_only: bool = False,
) -> ReconResult:
    timings = stage_timings_ms if stage_timings_ms is not None else {}
    if masks is None:
        masks = {}
        mask_started = time.perf_counter()
        for p in selected_paths[:36]:
            _, m = segment_fn(p)
            masks[p.name] = m
        timings["fallback_mask_generation_ms"] = (
            time.perf_counter() - mask_started
        ) * 1000
    preview_started = time.perf_counter()
    generate_photo_spin_preview(
        selected_paths,
        masks,
        view_angles,
        out_dir / "photo_spin.webp",
        out_dir / "thumb.jpg",
    )
    timings["photo_spin_render_ms"] = (time.perf_counter() - preview_started) * 1000
    elapsed = round(time.perf_counter() - t0, 2)
    metrics: dict[str, Any] = {
        "fallback_reason": reason,
        "elapsed_sec": elapsed,
        "compute_backends": get_image_backend_status(),
        "stage_timings_ms": dict(timings),
    }
    return ReconResult(
        status="available" if approved_photo_only else "needs_retake",
        render_mode="photo",
        quality_score=None,
        elapsed_sec=elapsed,
        n_input_frames=n_input,
        n_selected_frames=n_selected,
        n_registered=n_registered,
        dims_cm=dims_cm,
        reason=reason,
        metrics_json=metrics,
    )


def reconstruct_item(
    input_images: list[Path],
    work_dir: Path,
    out_dir: Path,
    is_sensitive: bool = False,
    frame_poses: dict[str, dict[str, Any]] | None = None,
    session_override: str | None = None,
    retake_count: int = 0,
    progress_cb: ProgressCb | None = None,
) -> ReconResult:
    t0 = time.perf_counter()
    stage_timings_ms: dict[str, float] = {}
    opencl_operations_used: set[str] = set()
    colmap_use_gpu: bool | None = None
    settings = get_settings()
    colmap_bin = settings.COLMAP_BIN
    openmvs_dir = Path(settings.OPENMVS_DIR)

    def _prog(step: str, pct: int) -> None:
        if progress_cb:
            progress_cb(step, pct)

    def _timed_segment_image(image_path: Path) -> tuple[np.ndarray, np.ndarray]:
        with _measure_stage(stage_timings_ms, "segment_image_ms"):
            return segment_image(image_path, timings_ms=stage_timings_ms)

    def _compute_backends() -> dict[str, Any]:
        backends = get_image_backend_status(opencl_operations_used)
        backends["colmap_sift_matching"] = (
            "CUDA GPU" if colmap_use_gpu else "CPU" if colmap_use_gpu is False else "not run"
        )
        return backends

    def _photo_fallback(*args: Any, **kwargs: Any) -> ReconResult:
        kwargs.setdefault("segment_fn", _timed_segment_image)
        kwargs.setdefault("stage_timings_ms", stage_timings_ms)
        result = _fallback_photo_mode(*args, **kwargs)
        result.metrics_json["compute_backends"] = _compute_backends()
        logger.info(
            "Reconstruction stage timings ms=%s backends=%s",
            result.metrics_json.get("stage_timings_ms", {}),
            result.metrics_json["compute_backends"],
        )
        return result

    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    _prog("preprocess", 5)
    norm_dir = work_dir / "norm_frames"
    with _measure_stage(stage_timings_ms, "frame_preprocessing_ms"):
        frames = normalize_and_select_frames(
            input_images,
            norm_dir,
            max_edge=1600,
            target_per_session=72,
            session_override=session_override,
        )
    selected_paths = [f.out_path for f in frames]
    if len(selected_paths) < 12:
        return _photo_fallback(
            selected_paths,
            out_dir,
            None,
            None,
            t0,
            len(input_images),
            len(selected_paths),
            0,
            "有效清晰照片少於 12 張，轉為照片旋轉模式",
        )

    sessions = {f.session for f in frames}
    resolutions = {(f.width, f.height) for f in frames}
    multi_session = len(sessions) > 1
    stationary_camera = _is_stationary_camera(frames, frame_poses)
    single_camera = len(resolutions) == 1 and (not multi_session or stationary_camera)

    _prog("sfm_features", 15)
    db_path = work_dir / "colmap.db"
    sparse_root = work_dir / "sparse"
    sparse_root.mkdir(parents=True, exist_ok=True)
    log_cwd = work_dir / "logs"
    log_cwd.mkdir(parents=True, exist_ok=True)
    colmap_use_gpu = _resolve_colmap_gpu(colmap_bin, settings.COLMAP_GPU)
    logger.info(
        "Image processing backends: OpenCV OpenCL=%s; COLMAP SIFT/matching=%s",
        get_opencl_status(),
        "CUDA GPU" if colmap_use_gpu else "CPU",
    )

    feat_cmd = [
        colmap_bin,
        "feature_extractor",
        "--database_path",
        str(db_path),
        "--image_path",
        str(norm_dir),
        "--ImageReader.single_camera",
        "1" if single_camera else "0",
        "--ImageReader.camera_model",
        "SIMPLE_RADIAL",
        "--FeatureExtraction.use_gpu",
        "1" if colmap_use_gpu else "0",
        "--SiftExtraction.peak_threshold",
        "0.002",
        "--SiftExtraction.max_num_features",
        "8192",
    ]
    sfm_masks: Path | None = None
    if multi_session or stationary_camera:
        sfm_masks = work_dir / "sfm_masks"
        dilate_px = 0 if stationary_camera else 8
        with _measure_stage(stage_timings_ms, "sfm_mask_generation_ms"):
            for f in frames:
                _, mask = _timed_segment_image(f.out_path)
                save_colmap_mask(mask, sfm_masks / f"{f.out_path.name}.png", dilate_px=dilate_px)
        feat_cmd.extend(["--ImageReader.mask_path", str(sfm_masks)])

    _run_cmd(feat_cmd, log_cwd)

    _prog("sfm_matching", 25)
    ex_match_cmd = [
        colmap_bin,
        "exhaustive_matcher",
        "--database_path",
        str(db_path),
        "--FeatureMatching.use_gpu",
        "1" if colmap_use_gpu else "0",
    ]
    if stationary_camera:
        ex_match_cmd.extend(["--TwoViewGeometry.filter_stationary_matches", "1"])
    _run_cmd(ex_match_cmd, log_cwd)

    _prog("sfm_mapper", 35)
    _run_cmd(
        [
            colmap_bin,
            "mapper",
            "--database_path",
            str(db_path),
            "--image_path",
            str(norm_dir),
            "--output_path",
            str(sparse_root),
        ],
        log_cwd,
    )

    submodels = [d for d in sparse_root.iterdir() if d.is_dir()]
    best_sparse: Path | None = None
    best_reg_count = -1
    best_folded = False
    for sm in submodels:
        txt_tmp = work_dir / f"_probe_{sm.name}"
        run_model_converter(colmap_bin, sm, txt_tmp, "TXT")
        parsed = parse_sparse_txt(txt_tmp)
        if len(parsed.images) > best_reg_count:
            best_reg_count = len(parsed.images)
            best_sparse = sm
            best_folded = has_trajectory_folding(parsed)

    # Trigger sequential SfM fallback if single-session model has low registration or bilateral symmetry folding
    if not multi_session and (
        best_sparse is None
        or best_reg_count < int(0.80 * len(selected_paths))
        or best_folded
    ):
        seq_sparse, seq_reg, seq_folded = _run_sequential_sfm(
            colmap_bin,
            norm_dir,
            selected_paths,
            work_dir,
            log_cwd,
            single_camera,
            mask_path=sfm_masks if (multi_session or stationary_camera) else None,
            filter_stationary=stationary_camera,
            use_gpu=colmap_use_gpu,
        )
        if seq_sparse is not None and (
            best_sparse is None
            or (
                not seq_folded
                and best_folded
                and seq_reg >= max(16, int(0.75 * best_reg_count))
            )
            or (not seq_folded and seq_reg > best_reg_count)
        ):
            best_sparse = seq_sparse
            best_reg_count = seq_reg

    if best_sparse is None or best_reg_count < max(12, int(0.50 * len(selected_paths))):
        return _photo_fallback(
            selected_paths,
            out_dir,
            None,
            None,
            t0,
            len(input_images),
            len(selected_paths),
            max(0, best_reg_count),
            f"成功定位視角僅 {max(0, best_reg_count)}/{len(selected_paths)} 張，轉為照片旋轉模式",
        )

    _prog("undistort_segment", 45)
    undist_dir = work_dir / "undist"
    _run_cmd(
        [
            colmap_bin,
            "image_undistorter",
            "--image_path",
            str(norm_dir),
            "--input_path",
            str(best_sparse),
            "--output_path",
            str(undist_dir),
            "--output_type",
            "COLMAP",
            "--max_image_size",
            "1600",
        ],
        log_cwd,
    )

    undist_txt = work_dir / "undist_txt"
    run_model_converter(colmap_bin, undist_dir / "sparse", undist_txt, "TXT")
    full_model = parse_sparse_txt(undist_txt)

    undist_images_dir = undist_dir / "images"
    all_rgb: dict[str, np.ndarray] = {}
    all_masks: dict[str, np.ndarray] = {}
    with _measure_stage(stage_timings_ms, "registered_image_segmentation_ms"):
        for pose in full_model.images.values():
            img_p = undist_images_dir / pose.name
            rgb, mask = _timed_segment_image(img_p)
            all_rgb[pose.name] = rgb
            all_masks[pose.name] = mask

    center, basis = compute_object_frame(full_model)
    view_angles = compute_view_angles(full_model.images, center, basis)
    dims_cm = estimate_dims_cm_from_arcore(full_model, frame_poses) if frame_poses else None

    # STRICT 10% HOLDOUT ISOLATION
    reg_names = sorted(full_model.images_by_name.keys())
    holdout_names = _select_holdout_names(reg_names)
    train_names = [n for n in reg_names if n not in set(holdout_names)]
    assert set(train_names).isdisjoint(set(holdout_names))

    holdout_dir = work_dir / "holdout"
    holdout_dir.mkdir(parents=True, exist_ok=True)
    gt_views: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    holdout_poses = []
    for hn in holdout_names:
        gt_views[hn] = (all_rgb[hn], all_masks[hn])
        holdout_poses.append(full_model.images_by_name[hn])
        shutil.copy2(undist_images_dir / hn, holdout_dir / hn)

    holdout_names_file = work_dir / "holdout_names.txt"
    holdout_names_file.write_text("\n".join(holdout_names) + "\n", encoding="utf-8")

    train_undist = work_dir / "train_undist"
    train_sparse = train_undist / "sparse"
    train_sparse.mkdir(parents=True, exist_ok=True)
    _run_cmd(
        [
            colmap_bin,
            "image_deleter",
            "--input_path",
            str(undist_dir / "sparse"),
            "--output_path",
            str(train_sparse),
            "--image_names_path",
            str(holdout_names_file),
        ],
        log_cwd,
    )

    train_txt = work_dir / "train_txt"
    run_model_converter(colmap_bin, train_sparse, train_txt, "TXT")
    train_model = parse_sparse_txt(train_txt)
    assert set(train_model.images_by_name.keys()).isdisjoint(set(holdout_names))

    train_masks = {n: all_masks[n] for n in train_model.images_by_name.keys()}
    fg_pts_xyz = _get_foreground_points_xyz(train_model, train_masks)
    n_fg_pts = len(fg_pts_xyz)
    if n_fg_pts < 60:
        return _photo_fallback(
            [undist_images_dir / n for n in reg_names],
            out_dir,
            all_masks,
            view_angles,
            t0,
            len(input_images),
            len(selected_paths),
            len(reg_names),
            f"前景 3D 特徵點僅 {n_fg_pts} 個（透明或純黑無紋理），轉為照片旋轉模式",
            dims_cm=dims_cm,
        )

    center, basis = compute_object_frame(train_model, masks=train_masks)
    view_angles = compute_view_angles(full_model.images, center, basis)

    # Write masked training images ONLY (never any holdout image!) — preserve colmap image_deleter train_sparse covisibility
    train_images_dir = train_undist / "images"
    train_images_dir.mkdir(parents=True, exist_ok=True)
    for tn in train_model.images_by_name.keys():
        make_masked_training_image(all_rgb[tn], all_masks[tn], train_images_dir / tn, dilate_px=4)
    for hn in holdout_names:
        assert not (train_images_dir / hn).exists()

    _prog("mvs_densify", 55)
    mvs_dir = work_dir / "mvs"
    mvs_dir.mkdir(parents=True, exist_ok=True)
    _run_cmd(
        [
            str(openmvs_dir / "InterfaceCOLMAP.exe"),
            "-i",
            str(train_undist),
            "-o",
            str(mvs_dir / "scene.mvs"),
            "--image-folder",
            str(train_images_dir),
        ],
        log_cwd,
    )
    _run_cmd(
        [
            str(openmvs_dir / "DensifyPointCloud.exe"),
            str(mvs_dir / "scene.mvs"),
            "-o",
            str(mvs_dir / "scene_dense.mvs"),
            "--resolution-level",
            "0",
            "--max-resolution",
            "1280",
            "--number-views",
            "8",
        ],
        log_cwd,
    )

    _prog("mvs_reconstruct", 66)
    _run_cmd(
        [
            str(openmvs_dir / "ReconstructMesh.exe"),
            str(mvs_dir / "scene_dense.mvs"),
            "-o",
            str(mvs_dir / "scene_dense_mesh.mvs"),
            "--export-type",
            "ply",
        ],
        log_cwd,
    )

    raw_ply = mvs_dir / "scene_dense_mesh.ply"
    if not raw_ply.exists():
        plys = sorted(mvs_dir.glob("*mesh*.ply"))
        if plys:
            raw_ply = plys[0]

    # RefineMesh photometric normal refinement (with timeout fallback)
    _prog("mvs_refine", 72)
    if raw_ply.exists():
        refined_ply = mvs_dir / "scene_refined.ply"
        try:
            _run_cmd(
                [
                    str(openmvs_dir / "RefineMesh.exe"),
                    str(mvs_dir / "scene_dense.mvs"),
                    "-m",
                    str(raw_ply),
                    "-o",
                    str(mvs_dir / "scene_refined.mvs"),
                    "--export-type",
                    "ply",
                    "--scales",
                    "2",
                    "--max-face-area",
                    "64",
                    "--resolution-level",
                    "0",
                    "--max-resolution",
                    "1280",
                ],
                log_cwd,
                timeout=180,
            )
            if refined_ply.exists() and refined_ply.stat().st_size > 1000:
                raw_ply = refined_ply
        except Exception:
            pass

    _prog("mesh_cleanup", 78)
    raw_mesh = trimesh.load(raw_ply, process=True) if raw_ply.exists() else None
    if not isinstance(raw_mesh, trimesh.Trimesh) or len(raw_mesh.faces) < 20:
        vh_fallback = carve_visual_hull_mesh(
            list(train_model.images.values()),
            train_model.cameras,
            train_masks,
            fg_pts_xyz,
            grid_res=192,
        )
        if vh_fallback is None or len(vh_fallback.faces) < 20:
            return _photo_fallback(
                [undist_images_dir / n for n in reg_names],
                out_dir,
                all_masks,
                view_angles,
                t0,
                len(input_images),
                len(selected_paths),
                len(reg_names),
                "OpenMVS 與視覺外殼皆未產出有效網格，轉為照片旋轉模式",
                dims_cm=dims_cm,
            )
        cleaned = vh_fallback
    else:
        cleaned = filter_mesh_by_train_masks(
            raw_mesh,
            list(train_model.images.values()),
            train_model.cameras,
            train_masks,
            dilate_px=4,
            max_outside_frac=0.15,
        )

        train_iou = compute_train_mask_iou(
            cleaned, list(train_model.images.values()), train_model.cameras, train_masks
        )
        if train_iou < 0.93:
            vh = carve_visual_hull_mesh(
                list(train_model.images.values()),
                train_model.cameras,
                train_masks,
                fg_pts_xyz,
                grid_res=192,
            )
            if vh is not None and len(vh.faces) > 100:
                cleaned = supplement_missing_silhouette(
                    cleaned,
                    vh,
                    list(train_model.images.values()),
                    train_model.cameras,
                    train_masks,
                )

    cleaned_ply = mvs_dir / "cleaned_mesh.ply"
    clean_and_decimate_mesh(cleaned, cleaned_ply, target_faces=35000)

    _prog("texture_export", 85)
    tex_images_dir = work_dir / "train_tex_images"
    for tn in train_model.images_by_name.keys():
        make_edge_extended_texture_image(
            all_rgb[tn],
            all_masks[tn],
            tex_images_dir / tn,
            opencl_operations_used=opencl_operations_used,
        )
    for hn in holdout_names:
        assert not (tex_images_dir / hn).exists()

    _run_cmd(
        [
            str(openmvs_dir / "InterfaceCOLMAP.exe"),
            "-i",
            str(train_undist),
            "-o",
            str(mvs_dir / "scene_tex.mvs"),
            "--image-folder",
            str(tex_images_dir),
        ],
        log_cwd,
    )

    textured_obj = mvs_dir / "scene_textured.obj"
    tex_cmd_base = [
        str(openmvs_dir / "TextureMesh.exe"),
        str(mvs_dir / "scene_tex.mvs"),
        "--global-seam-leveling",
        "0",
        "--local-seam-leveling",
        "0",
        "--max-texture-size",
        "4096",
        "--empty-color",
        "2631720",
        "-o",
        str(textured_obj),
        "--export-type",
        "obj",
    ]
    used_mesh_ply = cleaned_ply
    try:
        _run_cmd([*tex_cmd_base, "--mesh-file", str(cleaned_ply)], log_cwd)
    except Exception:
        # Fallback to undecimated manifold mesh if decimated mesh hit atlas packing edge case
        alt_ply = mvs_dir / "cleaned_full_mesh.ply"
        clean_and_decimate_mesh(cleaned, alt_ply, target_faces=180000)
        used_mesh_ply = alt_ply
        _run_cmd([*tex_cmd_base, "--mesh-file", str(alt_ply)], log_cwd)

    train_rgb_only = {tn: all_rgb[tn] for tn in train_model.images_by_name.keys()}
    level_uv_texture_multiview(textured_obj, train_model, train_rgb_only, train_masks)

    model_full = out_dir / "model_full.glb"
    export_glb_under_limit(textured_obj, model_full, max_mb=5.0)
    glb_mb = round(model_full.stat().st_size / (1024 * 1024), 3)

    model_public = out_dir / "model_public.glb"
    if is_sensitive:
        blur_images_dir = work_dir / "train_undist_blur" / "images"
        blur_images_dir.mkdir(parents=True, exist_ok=True)
        train_blur_rgb: dict[str, np.ndarray] = {}
        with _measure_stage(stage_timings_ms, "sensitive_image_processing_ms"):
            for tn in train_model.images_by_name.keys():
                blurred = blur_sensitive_image(
                    all_rgb[tn],
                    all_masks[tn],
                    timings_ms=stage_timings_ms,
                    opencl_operations_used=opencl_operations_used,
                )
                train_blur_rgb[tn] = blurred
                make_edge_extended_texture_image(
                    blurred,
                    all_masks[tn],
                    blur_images_dir / tn,
                    opencl_operations_used=opencl_operations_used,
                )
        _run_cmd(
            [
                str(openmvs_dir / "InterfaceCOLMAP.exe"),
                "-i",
                str(train_undist),
                "-o",
                str(mvs_dir / "scene_blur.mvs"),
                "--image-folder",
                str(blur_images_dir),
            ],
            log_cwd,
        )
        textured_pub_obj = mvs_dir / "scene_textured_public.obj"
        _run_cmd(
            [
                str(openmvs_dir / "TextureMesh.exe"),
                str(mvs_dir / "scene_blur.mvs"),
                "--mesh-file",
                str(used_mesh_ply),
                "--global-seam-leveling",
                "0",
                "--local-seam-leveling",
                "0",
                "--max-texture-size",
                "4096",
                "--empty-color",
                "2631720",
                "-o",
                str(textured_pub_obj),
                "--export-type",
                "obj",
            ],
            log_cwd,
        )
        level_uv_texture_multiview(textured_pub_obj, train_model, train_blur_rgb, train_masks)
        export_glb_under_limit(textured_pub_obj, model_public, max_mb=5.0)
    else:
        shutil.copy2(model_full, model_public)

    _prog("quality_eval", 92)
    rendered_views = render_colmap_views(model_full, holdout_poses, full_model.cameras)
    train_angles = [view_angles[tn] for tn in train_model.images_by_name.keys() if tn in view_angles]
    q_report = evaluate_holdout_views(
        rendered_views,
        gt_views,
        view_angles,
        covered_train_angles=train_angles,
        pass_iou_threshold=0.90,
        pass_mean_threshold=0.75,
        pass_view_threshold=0.65,
    )
    save_holdout_comparison_image(
        rendered_views,
        gt_views,
        q_report,
        out_dir / "holdout_compare.jpg",
    )

    # Automatic fallback to photo spin mode for transparent/specular items or after 2 failed retakes
    if q_report.mean_ssim < 0.45 or q_report.mean_score < 0.55 or (not q_report.passed and retake_count >= 2):
        reason_str = (
            "補拍 2 次仍未達門檻，自動切換為 360° 實拍照片模式"
            if retake_count >= 2 and not q_report.passed
            else f"表面具透明折射或強反光特性（SSIM={q_report.mean_ssim:.3f}），自動切換為 360° 實拍照片模式"
        )
        res_fb = _photo_fallback(
            [undist_images_dir / n for n in reg_names],
            out_dir,
            all_masks,
            view_angles,
            t0,
            len(input_images),
            len(selected_paths),
            len(reg_names),
            reason_str,
            dims_cm=dims_cm,
        )
        res_fb.quality_score = q_report.mean_score
        res_fb.mean_iou = q_report.mean_iou
        res_fb.mean_ssim = q_report.mean_ssim
        res_fb.n_holdout = len(holdout_names)
        res_fb.metrics_json.update(
            {
                "mean_iou": q_report.mean_iou,
                "mean_ssim": q_report.mean_ssim,
                "mean_rgb_acc": q_report.mean_rgb_acc,
                "mean_score": q_report.mean_score,
            }
        )
        _prog("done", 100)
        return res_fb

    _prog("render_preview", 96)
    generate_mesh_previews(
        model_full,
        out_dir / "spin.webp",
        out_dir / "thumb.jpg",
        up_vec=basis[2],
    )
    if not q_report.passed:
        generate_photo_spin_preview(
            [undist_images_dir / n for n in reg_names],
            all_masks,
            view_angles,
            out_dir / "photo_spin.webp",
            out_dir / "thumb.jpg",
        )

    elapsed = round(time.perf_counter() - t0, 2)
    final_status = "available" if q_report.passed else "needs_retake"
    metrics = {
        "mean_iou": q_report.mean_iou,
        "mean_ssim": q_report.mean_ssim,
        "mean_rgb_acc": q_report.mean_rgb_acc,
        "mean_score": q_report.mean_score,
        "glb_size_mb": glb_mb,
        "elapsed_sec": elapsed,
        "n_registered": len(reg_names),
        "n_holdout": len(holdout_names),
        "per_view": [v.__dict__ for v in q_report.per_view],
        "stage_timings_ms": dict(stage_timings_ms),
        "compute_backends": _compute_backends(),
    }
    logger.info(
        "Reconstruction stage timings ms=%s backends=%s",
        metrics["stage_timings_ms"],
        metrics["compute_backends"],
    )
    _prog("done", 100)
    return ReconResult(
        status=final_status,
        render_mode="mesh",
        quality_score=q_report.mean_score,
        mean_iou=q_report.mean_iou,
        mean_ssim=q_report.mean_ssim,
        elapsed_sec=elapsed,
        n_input_frames=len(input_images),
        n_selected_frames=len(selected_paths),
        n_registered=len(reg_names),
        n_holdout=len(holdout_names),
        glb_size_mb=glb_mb,
        dims_cm=dims_cm,
        retake_guides=q_report.retake_guides,
        metrics_json=metrics,
    )
