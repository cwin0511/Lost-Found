from pathlib import Path
import numpy as np
from PIL import Image
import trimesh

from app.worker.render import render_camera_view


def test_pinhole_renderer_cube_iou_and_texture(tmp_path: Path):
    # Create a textured 2x2x2 cube centered at origin with distinct colored quadrants
    tex = np.zeros((128, 128, 3), dtype=np.uint8)
    tex[:64, :64] = [220, 40, 40]    # top-left red
    tex[:64, 64:] = [40, 200, 40]    # top-right green
    tex[64:, :64] = [40, 80, 220]    # bottom-left blue
    tex[64:, 64:] = [230, 200, 40]   # bottom-right yellow
    tex_img = Image.fromarray(tex, mode="RGB")

    # Build a single front-facing quad at Z = 0, X in [-1, 1], Y in [-1, 1] (top Y=-1 -> v=1, bottom Y=+1 -> v=0)
    verts = np.array(
        [
            [-1.0, -1.0, 0.0],  # top-left in COLMAP (-Y is up) -> UV (0, 1)
            [1.0, -1.0, 0.0],   # top-right -> UV (1, 1)
            [1.0, 1.0, 0.0],    # bottom-right -> UV (1, 0)
            [-1.0, 1.0, 0.0],   # bottom-left -> UV (0, 0)
        ],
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
    glb_path = tmp_path / "quad.glb"
    mesh.export(glb_path)
    loaded = trimesh.load(glb_path)

    # Camera at world (0, 0, -4) looking toward +Z (COLMAP identity R, t=[0, 0, 4])
    R = np.eye(3, dtype=np.float64)
    t = np.array([0.0, 0.0, 4.0], dtype=np.float64)
    w, h = 400, 300
    fx = fy = 300.0
    cx, cy = 210.0, 140.0  # off-center principal point to test exact offset!

    rgb, mask = render_camera_view(loaded, R, t, fx, fy, cx, cy, w, h)
    rgb_cpu, mask_cpu = render_camera_view(loaded, R, t, fx, fy, cx, cy, w, h, force_cpu=True)

    # Analytical projected bounds: X/Z in [-0.25, 0.25], Y/Z in [-0.25, 0.25]
    u_min = int(round(fx * (-0.25) + cx))
    u_max = int(round(fx * (0.25) + cx))
    v_min = int(round(fy * (-0.25) + cy))
    v_max = int(round(fy * (0.25) + cy))

    gt_mask = np.zeros((h, w), dtype=np.uint8)
    gt_mask[v_min:v_max, u_min:u_max] = 255

    for m_test in (mask, mask_cpu):
        pm = m_test > 127
        gm = gt_mask > 127
        iou = float((pm & gm).sum()) / float((pm | gm).sum())
        assert iou > 0.98, f"Expected IoU > 0.98, got {iou}"

    # Verify texture quadrant colors match without Y-flip bug!
    # Top-left quadrant of quad should be red (~[220,40,40]), bottom-right should be yellow (~[230,200,40])
    for r_img in (rgb, rgb_cpu):
        tl = r_img[v_min + 15, u_min + 15]
        br = r_img[v_max - 15, u_max - 15]
        assert tl[0] > 180 and tl[1] < 80 and tl[2] < 80, f"Top-left expected red, got {tl}"
        assert br[0] > 180 and br[1] > 160 and br[2] < 80, f"Bottom-right expected yellow, got {br}"


def test_export_glb_under_limit_jpeg_preserves_resolution(tmp_path: Path):
    from app.worker.postprocess import export_glb_under_limit
    from app.worker.render import _extract_submeshes

    # Create 2048x2048 high-res noisy texture (PNG would be large, JPEG keeps it compact <= 5MB at full 2048px!)
    rng = np.random.default_rng(7)
    tex = rng.integers(30, 220, size=(2048, 2048, 3), dtype=np.uint8)
    tex[:1024, :1024] = [220, 40, 40]
    tex[1024:, 1024:] = [230, 200, 40]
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
    obj_path = tmp_path / "hi.obj"
    mesh.export(obj_path)

    glb_out = tmp_path / "hi.glb"
    export_glb_under_limit(obj_path, glb_out, max_mb=5.0)
    assert glb_out.stat().st_size <= 5 * 1024 * 1024

    loaded = trimesh.load(glb_out)
    sms = _extract_submeshes(loaded)
    assert sms[0].texture is not None
    assert sms[0].texture.shape[0] >= 2048
    rgb, _ = render_camera_view(
        sms, np.eye(3), np.array([0.0, 0.0, 4.0]), 300.0, 300.0, 200.0, 150.0, 400, 300
    )
    assert rgb[100, 150][0] > 180 and rgb[100, 150][1] < 80
    assert rgb[200, 250][0] > 180 and rgb[200, 250][1] > 160

