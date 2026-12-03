from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Any

import numpy as np


@dataclass
class CameraModel:
    camera_id: int
    model: str
    width: int
    height: int
    params: list[float]

    @property
    def intrinsics_pinhole(self) -> tuple[float, float, float, float]:
        if self.model in ("PINHOLE", "OPENCV", "OPENCV_FISHEYE", "FULL_OPENCV"):
            fx, fy, cx, cy = self.params[:4]
            return float(fx), float(fy), float(cx), float(cy)
        if self.model in ("SIMPLE_PINHOLE", "SIMPLE_RADIAL", "RADIAL"):
            f, cx, cy = self.params[:3]
            return float(f), float(f), float(cx), float(cy)
        raise ValueError(f"不支援的 COLMAP 相機模型：{self.model}")


@dataclass
class ImagePose:
    image_id: int
    qvec: np.ndarray  # [qw, qx, qy, qz]
    tvec: np.ndarray  # [tx, ty, tz]
    camera_id: int
    name: str
    points2d: list[tuple[float, float, int]]

    @property
    def R(self) -> np.ndarray:
        return qvec_to_rotmat(self.qvec)

    @property
    def camera_center(self) -> np.ndarray:
        r = self.R
        return -r.T @ self.tvec


@dataclass
class Point3D:
    point3d_id: int
    xyz: np.ndarray
    rgb: np.ndarray
    error: float
    track: list[tuple[int, int]]  # (image_id, point2d_idx)


@dataclass
class SparseModel:
    cameras: dict[int, CameraModel]
    images: dict[int, ImagePose]
    points3d: dict[int, Point3D]

    @property
    def images_by_name(self) -> dict[str, ImagePose]:
        return {img.name: img for img in self.images.values()}


def qvec_to_rotmat(qvec: np.ndarray) -> np.ndarray:
    qw, qx, qy, qz = [float(x) for x in qvec]
    return np.array(
        [
            [
                1 - 2 * qy * qy - 2 * qz * qz,
                2 * qx * qy - 2 * qz * qw,
                2 * qx * qz + 2 * qy * qw,
            ],
            [
                2 * qx * qy + 2 * qz * qw,
                1 - 2 * qx * qx - 2 * qz * qz,
                2 * qy * qz - 2 * qx * qw,
            ],
            [
                2 * qx * qz - 2 * qy * qw,
                2 * qy * qz + 2 * qx * qw,
                1 - 2 * qx * qx - 2 * qy * qy,
            ],
        ],
        dtype=np.float64,
    )


def run_model_converter(
    colmap_bin: str,
    input_dir: Path,
    output_dir: Path,
    output_type: str = "TXT",
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            colmap_bin,
            "model_converter",
            "--input_path",
            str(input_dir),
            "--output_path",
            str(output_dir),
            "--output_type",
            output_type,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def parse_sparse_txt(txt_dir: Path) -> SparseModel:
    cameras: dict[int, CameraModel] = {}
    with (txt_dir / "cameras.txt").open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            cam_id = int(parts[0])
            cameras[cam_id] = CameraModel(
                camera_id=cam_id,
                model=parts[1],
                width=int(parts[2]),
                height=int(parts[3]),
                params=[float(x) for x in parts[4:]],
            )

    images: dict[int, ImagePose] = {}
    with (txt_dir / "images.txt").open("r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
    for i in range(0, len(lines), 2):
        elems = lines[i].split()
        img_id = int(elems[0])
        qvec = np.array([float(x) for x in elems[1:5]], dtype=np.float64)
        tvec = np.array([float(x) for x in elems[5:8]], dtype=np.float64)
        cam_id = int(elems[8])
        name = " ".join(elems[9:])
        pts: list[tuple[float, float, int]] = []
        if i + 1 < len(lines):
            p_elems = lines[i + 1].split()
            for j in range(0, len(p_elems), 3):
                pts.append(
                    (float(p_elems[j]), float(p_elems[j + 1]), int(p_elems[j + 2]))
                )
        images[img_id] = ImagePose(
            image_id=img_id,
            qvec=qvec,
            tvec=tvec,
            camera_id=cam_id,
            name=name,
            points2d=pts,
        )

    points3d: dict[int, Point3D] = {}
    pts_file = txt_dir / "points3D.txt"
    if pts_file.exists():
        with pts_file.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                elems = line.split()
                pid = int(elems[0])
                xyz = np.array([float(x) for x in elems[1:4]], dtype=np.float64)
                rgb = np.array([int(x) for x in elems[4:7]], dtype=np.uint8)
                err = float(elems[7])
                track = [
                    (int(elems[k]), int(elems[k + 1]))
                    for k in range(8, len(elems), 2)
                ]
                points3d[pid] = Point3D(
                    point3d_id=pid,
                    xyz=xyz,
                    rgb=rgb,
                    error=err,
                    track=track,
                )

    return SparseModel(cameras=cameras, images=images, points3d=points3d)


def write_sparse_txt(model: SparseModel, txt_dir: Path) -> None:
    txt_dir.mkdir(parents=True, exist_ok=True)
    with (txt_dir / "cameras.txt").open("w", encoding="utf-8") as f:
        f.write("# Camera list with one line of data per camera:\n")
        for cam in model.cameras.values():
            params_str = " ".join(f"{p:.8g}" for p in cam.params)
            f.write(
                f"{cam.camera_id} {cam.model} {cam.width} {cam.height} {params_str}\n"
            )

    with (txt_dir / "images.txt").open("w", encoding="utf-8") as f:
        f.write("# Image list with two lines of data per image:\n")
        for img in model.images.values():
            q_str = " ".join(f"{v:.8g}" for v in img.qvec)
            t_str = " ".join(f"{v:.8g}" for v in img.tvec)
            f.write(f"{img.image_id} {q_str} {t_str} {img.camera_id} {img.name}\n")
            pts_str = " ".join(f"{x:.4f} {y:.4f} {pid}" for x, y, pid in img.points2d)
            f.write(f"{pts_str}\n")

    with (txt_dir / "points3D.txt").open("w", encoding="utf-8") as f:
        f.write("# 3D point list with one line of data per point:\n")
        for pt in model.points3d.values():
            xyz_str = " ".join(f"{v:.8g}" for v in pt.xyz)
            rgb_str = " ".join(str(int(c)) for c in pt.rgb)
            tr_str = " ".join(f"{iid} {pidx}" for iid, pidx in pt.track)
            f.write(
                f"{pt.point3d_id} {xyz_str} {rgb_str} {pt.error:.6g} {tr_str}\n"
            )


def estimate_ray_intersection_center(
    poses: list[ImagePose],
    cameras: dict[int, CameraModel] | None = None,
    masks: dict[str, np.ndarray] | None = None,
) -> np.ndarray | None:
    """以所有訓練視角（優先採前景遮罩質心光線，否則相機光軸）最小平方交點估計物體 3D 中心。"""
    if len(poses) < 4:
        return None
    A = np.zeros((3, 3), dtype=np.float64)
    b = np.zeros(3, dtype=np.float64)
    eye3 = np.eye(3, dtype=np.float64)
    used = 0
    for p in poses:
        ray_cam = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        if cameras is not None and masks is not None and p.name in masks:
            m = masks[p.name]
            ys, xs = np.where(m > 127)
            if len(xs) >= 32 and p.camera_id in cameras:
                fx, fy, cx, cy = cameras[p.camera_id].intrinsics_pinhole
                uc = float(xs.mean())
                vc = float(ys.mean())
                ray_cam = np.array([(uc - cx) / fx, (vc - cy) / fy, 1.0], dtype=np.float64)
        d = p.R.T @ ray_cam
        norm = float(np.linalg.norm(d))
        if norm < 1e-8:
            continue
        d /= norm
        P = eye3 - np.outer(d, d)
        A += P
        b += P @ p.camera_center
        used += 1

    if used < 4:
        return None
    eigvals = np.linalg.eigvalsh(A)
    if float(eigvals[0]) <= 0.25:
        return None
    try:
        return np.linalg.solve(A, b)
    except np.linalg.LinAlgError:
        return None


def has_trajectory_folding(model: SparseModel, ratio_threshold: float = 12.0) -> bool:
    """檢查連續影格相機軌跡是否因對稱面誤匹配而發生大尺度跳躍（對折）。"""
    poses = sorted(model.images.values(), key=lambda x: x.name)
    if len(poses) < 8:
        return False
    centers = np.array([p.camera_center for p in poses], dtype=np.float64)
    steps = np.linalg.norm(np.diff(centers, axis=0), axis=1)
    med_step = float(np.median(steps))
    max_step = float(np.max(steps))
    return bool(max_step / (med_step + 1e-6) > ratio_threshold)


def compute_object_frame(
    model: SparseModel,
    masks: dict[str, np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """回傳 (object_center [3], basis [3x3 列向量為 east, north, up])。"""
    poses = sorted(model.images.values(), key=lambda x: x.name)
    centers = np.array([p.camera_center for p in poses], dtype=np.float64)
    cam_mean = np.mean(centers, axis=0)
    med_dist = float(np.median(np.linalg.norm(centers - cam_mean, axis=1))) + 1e-6

    obj_center = estimate_ray_intersection_center(poses, model.cameras, masks)
    if obj_center is not None and float(np.linalg.norm(obj_center - cam_mean)) > 2.0 * med_dist:
        obj_center = None

    if obj_center is None:
        if len(model.points3d) >= 10:
            pts = np.array([p.xyz for p in model.points3d.values()], dtype=np.float64)
            obj_center = np.median(pts, axis=0)
        else:
            obj_center = cam_mean

    # Camera up direction in world space is R.T @ [0, -1, 0]
    cam_ups = np.array([p.R.T @ np.array([0.0, -1.0, 0.0]) for p in poses])
    up = np.mean(cam_ups, axis=0)
    up_norm = np.linalg.norm(up)
    if up_norm < 1e-6:
        up = np.array([0.0, 1.0, 0.0])
    else:
        up /= up_norm

    ref = centers[0] - obj_center
    ref_horiz = ref - np.dot(ref, up) * up
    if np.linalg.norm(ref_horiz) < 1e-6:
        ref_horiz = np.array([1.0, 0.0, 0.0]) - np.dot([1.0, 0.0, 0.0], up) * up
    north = ref_horiz / (np.linalg.norm(ref_horiz) + 1e-12)
    east = np.cross(north, up)
    east /= np.linalg.norm(east) + 1e-12
    north = np.cross(up, east)
    basis = np.vstack([east, north, up])  # rows: X=east, Y=north, Z=up
    return obj_center, basis


def compute_view_angles(
    poses: list[ImagePose] | dict[int, ImagePose],
    center: np.ndarray,
    basis: np.ndarray,
) -> dict[str, tuple[float, float]]:
    """計算每張影像相對於物體中心的 (azimuth_deg [-180, 180), elevation_deg [-90, 90])。"""
    pose_list = list(poses.values()) if isinstance(poses, dict) else poses
    east, north, up = basis[0], basis[1], basis[2]
    out: dict[str, tuple[float, float]] = {}
    for p in pose_list:
        vec = p.camera_center - center
        dist = float(np.linalg.norm(vec)) + 1e-12
        x_e = float(np.dot(vec, east))
        y_n = float(np.dot(vec, north))
        z_u = float(np.dot(vec, up))
        az = float(np.degrees(np.arctan2(x_e, y_n)))
        el = float(np.degrees(np.arcsin(np.clip(z_u / dist, -1.0, 1.0))))
        out[p.name] = (az, el)
    return out


def estimate_dims_cm_from_arcore(
    model: SparseModel,
    frame_poses: dict[str, dict[str, Any]],
) -> dict[str, float] | None:
    """若有 >= 6 張 ARCore 世界座標，以 Umeyama 對齊求真實尺度並估算前景點雲尺寸 (cm)。"""
    src_pts: list[np.ndarray] = []
    dst_pts: list[np.ndarray] = []
    for img in model.images.values():
        meta = frame_poses.get(img.name)
        if not meta or "position" not in meta:
            continue
        pos = meta["position"]
        if isinstance(pos, (list, tuple)) and len(pos) == 3:
            src_pts.append(img.camera_center)
            dst_pts.append(np.array([float(pos[0]), float(pos[1]), float(pos[2])]))

    if len(src_pts) < 6 or len(model.points3d) < 20:
        return None

    src = np.array(src_pts, dtype=np.float64)
    dst = np.array(dst_pts, dtype=np.float64)
    src_c = src - src.mean(axis=0)
    dst_c = dst - dst.mean(axis=0)
    var_src = float(np.sum(src_c ** 2))
    if var_src < 1e-8:
        return None
    scale = float(np.sqrt(np.sum(dst_c ** 2) / var_src))  # meters per colmap unit

    pts = np.array([p.xyz for p in model.points3d.values()], dtype=np.float64)
    lo = np.percentile(pts, 2, axis=0)
    hi = np.percentile(pts, 98, axis=0)
    dims_m = np.sort((hi - lo) * scale)[::-1]  # largest to smallest
    dims_cm = dims_m * 100.0
    return {
        "length": round(float(dims_cm[0]), 1),
        "width": round(float(dims_cm[1]), 1),
        "height": round(float(dims_cm[2]), 1),
    }
