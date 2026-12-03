from pathlib import Path
import numpy as np
from PIL import Image
import trimesh

from app.worker.colmap_io import (
    CameraModel,
    ImagePose,
    Point3D,
    SparseModel,
    estimate_ray_intersection_center,
    has_trajectory_folding,
)
from app.worker.postprocess import level_uv_texture_multiview
from app.worker.preprocess import normalize_and_select_frames


def _make_pose(img_id: int, name: str, cam_center: np.ndarray, look_at: np.ndarray) -> ImagePose:
    fwd = look_at - cam_center
    fwd /= np.linalg.norm(fwd)
    up_hint = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    right = np.cross(fwd, up_hint)
    if np.linalg.norm(right) < 1e-6:
        right = np.cross(fwd, np.array([1.0, 0.0, 0.0]))
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    down /= np.linalg.norm(down)
    R = np.vstack([right, down, fwd])
    t = -R @ cam_center
    # Robust rotation matrix -> quaternion [qw, qx, qy, qz]
    tr = float(np.trace(R))
    if tr > 0.0:
        s = 2.0 * np.sqrt(tr + 1.0)
        qw = 0.25 * s
        qx = (R[2, 1] - R[1, 2]) / s
        qy = (R[0, 2] - R[2, 0]) / s
        qz = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = 2.0 * np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2])
        qw = (R[2, 1] - R[1, 2]) / s
        qx = 0.25 * s
        qy = (R[0, 1] + R[1, 0]) / s
        qz = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = 2.0 * np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2])
        qw = (R[0, 2] - R[2, 0]) / s
        qx = (R[0, 1] + R[1, 0]) / s
        qy = 0.25 * s
        qz = (R[1, 2] + R[2, 1]) / s
    else:
        s = 2.0 * np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1])
        qw = (R[1, 0] - R[0, 1]) / s
        qx = (R[0, 2] + R[2, 0]) / s
        qy = (R[1, 2] + R[2, 1]) / s
        qz = 0.25 * s
    return ImagePose(
        image_id=img_id,
        qvec=np.array([qw, qx, qy, qz], dtype=np.float64),
        tvec=t,
        camera_id=1,
        name=name,
        points2d=[],
    )


def test_normalize_rejects_black_placeholder_frames(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    rng = np.random.default_rng(1)
    # 20 textured sharp frames
    for i in range(20):
        arr = rng.integers(40, 210, size=(240, 240, 3), dtype=np.uint8)
        Image.fromarray(arr).save(src / f"A_{i:04d}.jpg")
    # 30 black CO3Dv2-style placeholder frames
    black = np.zeros((240, 240, 3), dtype=np.uint8)
    for i in range(20, 50):
        Image.fromarray(black).save(src / f"A_{i:04d}.jpg")

    out = tmp_path / "norm"
    selected = normalize_and_select_frames(sorted(src.glob("*.jpg")), out)
    assert len(selected) == 20
    assert all(f.brightness > 20.0 for f in selected)


def test_trajectory_folding_and_ray_intersection_center():
    cam = CameraModel(1, "PINHOLE", 400, 400, [300.0, 300.0, 200.0, 200.0])
    target = np.array([1.2, -0.4, 2.5], dtype=np.float64)
    poses = {}
    for i in range(16):
        th = 2.0 * np.pi * (i / 16.0)
        c = target + np.array([4.0 * np.cos(th), 0.3, 4.0 * np.sin(th)])
        poses[i + 1] = _make_pose(i + 1, f"A_{i:04d}.jpg", c, target)

    smooth_model = SparseModel(cameras={1: cam}, images=poses, points3d={})
    assert not has_trajectory_folding(smooth_model)

    est = estimate_ray_intersection_center(list(poses.values()))
    assert est is not None
    assert float(np.linalg.norm(est - target)) < 1e-4

    # Corrupt one frame to flip across the orbit -> trajectory folding detected
    folded_poses = dict(poses)
    folded_poses[8] = _make_pose(8, "A_0007.jpg", target + np.array([30.0, 0.0, 0.0]), target)
    folded_model = SparseModel(cameras={1: cam}, images=folded_poses, points3d={})
    assert has_trajectory_folding(folded_model)


def test_level_uv_texture_multiview_reduces_glare(tmp_path: Path):
    yy, xx = np.mgrid[0:256, 0:256]
    base_tex = np.stack(
        [
            np.clip(80 + xx * 0.4, 20, 220),
            np.clip(90 + yy * 0.3, 20, 220),
            np.full((256, 256), 110),
        ],
        axis=-1,
    ).astype(np.uint8)
    tex = base_tex.copy()
    # Add an artificial specular glare hotspot in center of OpenMVS texture
    tex[96:160, 96:160] = 240
    tex_img = Image.fromarray(tex, mode="RGB")

    verts = np.array(
        [[-1.0, -1.0, 0.0], [1.0, -1.0, 0.0], [1.0, 1.0, 0.0], [-1.0, 1.0, 0.0]],
        dtype=np.float32,
    )
    faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int32)
    uvs = np.array([[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]], dtype=np.float32)
    mesh = trimesh.Trimesh(
        vertices=verts,
        faces=faces,
        visual=trimesh.visual.TextureVisuals(uv=uvs, image=tex_img),
        process=False,
    )
    obj_path = tmp_path / "quad.obj"
    mesh.export(obj_path)

    cam = CameraModel(1, "PINHOLE", 256, 256, [220.0, 220.0, 128.0, 128.0])
    poses = {}
    train_rgb = {}
    train_masks = {}
    fg_mask = np.full((256, 256), 255, dtype=np.uint8)
    from app.worker.render import render_camera_view

    gt_mesh = trimesh.Trimesh(
        vertices=verts,
        faces=faces,
        visual=trimesh.visual.TextureVisuals(uv=uvs, image=Image.fromarray(base_tex, mode="RGB")),
        process=False,
    )
    for i, dx in enumerate([-0.6, -0.3, -0.1, 0.1, 0.3, 0.6]):
        name = f"A_{i:04d}.jpg"
        pose = _make_pose(i + 1, name, np.array([dx, 0.0, -3.5]), np.zeros(3))
        poses[i + 1] = pose
        r_gt, _ = render_camera_view(gt_mesh, pose.R, pose.tvec, 220.0, 220.0, 128.0, 128.0, 256, 256)
        train_rgb[name] = r_gt
        train_masks[name] = fg_mask.copy()

    model = SparseModel(cameras={1: cam}, images=poses, points3d={1: Point3D(1, np.zeros(3), np.zeros(3, dtype=np.uint8), 0.1, [])})
    level_uv_texture_multiview(obj_path, model, train_rgb, train_masks, work_res=256)
    tex_out = tmp_path / "material_0.png"
    assert tex_out.exists()
    out_arr = np.asarray(Image.open(tex_out))
    # Glare peak at center (240) should be pulled down significantly toward true base_tex (~128)
    assert out_arr[128, 128].mean() < 215.0


def test_clean_foreground_mask_drops_border_furniture():
    from app.worker.segment import clean_foreground_mask

    alpha = np.zeros((300, 300), dtype=np.uint8)
    # Centered item
    alpha[70:150, 90:210] = 255
    # Disconnected large chair/table touching bottom border just below item
    alpha[165:300, 60:240] = 255
    cleaned = clean_foreground_mask(alpha)
    assert cleaned[110, 150] == 255
    assert cleaned[240, 150] == 0


def test_is_stationary_camera_wraparound_and_orbit(tmp_path: Path):
    from app.worker.preprocess import FrameInfo
    from app.worker.recon import _is_stationary_camera

    frames = [
        FrameInfo(
            src_path=tmp_path / f"A_{i:03d}.jpg",
            out_path=tmp_path / f"A_{i:04d}.jpg",
            session="A",
            sharpness=80.0,
            brightness=128.0,
            width=1920,
            height=1440,
        )
        for i in range(6)
    ]

    assert _is_stationary_camera(frames, None) is False

    # Wrap-around near +/-180 deg (e.g. -178 to +179 = 3 deg span) -> stationary
    poses_180 = {f"A_{i:03d}.jpg": {"az": -178.0 if i % 2 == 0 else 179.0} for i in range(6)}
    assert _is_stationary_camera(frames, poses_180) is True

    # Wrap-around near 0/360 deg (358 to 2 = 4 deg span) -> stationary
    poses_360 = {f"A_{i:03d}.jpg": {"az": 358.0 if i % 2 == 0 else 2.0} for i in range(6)}
    assert _is_stationary_camera(frames, poses_360) is True

    # Full 330 deg orbit -> not stationary
    poses_orbit = {f"A_{i:03d}.jpg": {"az": float(i * 60)} for i in range(6)}
    assert _is_stationary_camera(frames, poses_orbit) is False
