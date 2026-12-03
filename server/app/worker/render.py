from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np
from PIL import Image, ImageOps
import trimesh

from app.worker.colmap_io import CameraModel, ImagePose


@dataclass
class TexturedSubmesh:
    vertices: np.ndarray  # (N, 3) float32
    faces: np.ndarray  # (F, 3) int32
    uvs: np.ndarray  # (N, 2) float32
    colors: np.ndarray  # (N, 3) uint8 fallback
    texture: np.ndarray | None  # (H, W, 3) uint8, flipped for OpenGL v=0 bottom


def _extract_submeshes(scene_or_mesh: trimesh.Scene | trimesh.Trimesh) -> list[TexturedSubmesh]:
    if isinstance(scene_or_mesh, trimesh.Trimesh):
        geoms = [("mesh", scene_or_mesh)]
    else:
        # Apply scene graph transforms into world coordinates
        dumped = scene_or_mesh.dump(concatenate=False)
        geoms = [(f"g_{i}", g) for i, g in enumerate(dumped) if isinstance(g, trimesh.Trimesh)]

    out: list[TexturedSubmesh] = []
    for _, mesh in geoms:
        if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
            continue
        verts = np.asarray(mesh.vertices, dtype=np.float32)
        faces = np.asarray(mesh.faces, dtype=np.int32)
        tex_arr: np.ndarray | None = None
        uvs = np.zeros((len(verts), 2), dtype=np.float32)
        colors = np.full((len(verts), 3), 180, dtype=np.uint8)

        vis = mesh.visual
        if hasattr(vis, "uv") and vis.uv is not None and len(vis.uv) == len(verts):
            uvs = np.asarray(vis.uv, dtype=np.float32)
            mat = getattr(vis, "material", None)
            img = getattr(mat, "image", None) or getattr(mat, "baseColorTexture", None)
            if img is not None:
                if not isinstance(img, Image.Image):
                    img = Image.fromarray(np.asarray(img))
                tex_arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
        elif hasattr(vis, "vertex_colors") and vis.vertex_colors is not None and len(vis.vertex_colors) == len(verts):
            colors = np.asarray(vis.vertex_colors[:, :3], dtype=np.uint8)

        out.append(
            TexturedSubmesh(
                vertices=verts,
                faces=faces,
                uvs=uvs,
                colors=colors,
                texture=tex_arr,
            )
        )
    return out


def _colmap_projection_matrix(
    fx: float, fy: float, cx: float, cy: float, width: int, height: int, near: float = 0.02, far: float = 200.0
) -> np.ndarray:
    """建立與 COLMAP PINHOLE 針孔相機完全對齊的 OpenGL clip 矩陣（4x4 column-major 轉置前 row-major）。"""
    proj = np.zeros((4, 4), dtype=np.float32)
    proj[0, 0] = 2.0 * fx / float(width)
    proj[0, 2] = (2.0 * cx - float(width)) / float(width)
    proj[1, 1] = -2.0 * fy / float(height)
    proj[1, 2] = (float(height) - 2.0 * cy) / float(height)
    proj[2, 2] = (far + near) / (far - near)
    proj[2, 3] = -(2.0 * far * near) / (far - near)
    proj[3, 2] = 1.0
    return proj


def _render_moderngl(
    submeshes: list[TexturedSubmesh],
    R: np.ndarray,
    t: np.ndarray,
    fx: float,
    fy: float,
    cx: float,
    cy: float,
    width: int,
    height: int,
    bg_rgb: tuple[int, int, int] = (0, 0, 0),
) -> tuple[np.ndarray, np.ndarray]:
    import moderngl

    ctx = moderngl.create_standalone_context()
    try:
        color_tex = ctx.texture((width, height), 4, dtype="f1")
        depth_rb = ctx.depth_renderbuffer((width, height))
        fbo = ctx.framebuffer(color_attachments=[color_tex], depth_attachment=depth_rb)
        fbo.use()
        ctx.enable(moderngl.DEPTH_TEST)
        ctx.disable(moderngl.CULL_FACE)
        ctx.clear(bg_rgb[0] / 255.0, bg_rgb[1] / 255.0, bg_rgb[2] / 255.0, 0.0)

        prog = ctx.program(
            vertex_shader="""
            #version 330
            uniform mat4 u_mvp;
            in vec3 in_pos;
            in vec2 in_uv;
            in vec3 in_col;
            out vec2 v_uv;
            out vec3 v_col;
            void main() {
                gl_Position = u_mvp * vec4(in_pos, 1.0);
                v_uv = in_uv;
                v_col = in_col;
            }
            """,
            fragment_shader="""
            #version 330
            uniform int u_has_tex;
            uniform sampler2D u_tex;
            in vec2 v_uv;
            in vec3 v_col;
            out vec4 f_color;
            void main() {
                if (u_has_tex == 1) {
                    vec3 c = texture(u_tex, v_uv).rgb;
                    f_color = vec4(c, 1.0);
                } else {
                    f_color = vec4(v_col, 1.0);
                }
            }
            """,
        )

        view = np.eye(4, dtype=np.float32)
        view[:3, :3] = R.astype(np.float32)
        view[:3, 3] = t.astype(np.float32)
        proj = _colmap_projection_matrix(fx, fy, cx, cy, width, height)
        mvp = proj @ view
        prog["u_mvp"].write(mvp.T.astype(np.float32).tobytes())

        for sm in submeshes:
            idx = sm.faces.reshape(-1)
            pos_v = sm.vertices[idx]
            uv_v = sm.uvs[idx]
            col_v = (sm.colors[idx].astype(np.float32)) / 255.0
            vbo_data = np.hstack([pos_v, uv_v, col_v]).astype(np.float32)
            vbo = ctx.buffer(vbo_data.tobytes())
            vao = ctx.vertex_array(prog, [(vbo, "3f 2f 3f", "in_pos", "in_uv", "in_col")])

            tex_obj = None
            if sm.texture is not None:
                th, tw = sm.texture.shape[:2]
                # Flip vertically because PIL top=0 while OpenGL/trimesh UV v=0 is bottom
                tex_gl = np.ascontiguousarray(sm.texture[::-1, :, :])
                tex_obj = ctx.texture((tw, th), 3, tex_gl.tobytes())
                tex_obj.filter = (moderngl.LINEAR, moderngl.LINEAR)
                tex_obj.use(location=0)
                prog["u_has_tex"].value = 1
                prog["u_tex"].value = 0
            else:
                prog["u_has_tex"].value = 0

            vao.render(moderngl.TRIANGLES)
            vao.release()
            vbo.release()
            if tex_obj is not None:
                tex_obj.release()

        raw = fbo.read(components=4, dtype="f1")
        rgba = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4))
        rgba = rgba[::-1, :, :].copy()  # OpenGL bottom-up -> top-down image
        rgb = rgba[:, :, :3]
        mask = (rgba[:, :, 3] > 127).astype(np.uint8) * 255
        fbo.release()
        color_tex.release()
        depth_rb.release()
        prog.release()
        return rgb, mask
    finally:
        ctx.release()


def _render_cpu_fallback(
    submeshes: list[TexturedSubmesh],
    R: np.ndarray,
    t: np.ndarray,
    fx: float,
    fy: float,
    cx: float,
    cy: float,
    width: int,
    height: int,
    bg_rgb: tuple[int, int, int] = (0, 0, 0),
) -> tuple[np.ndarray, np.ndarray]:
    """純 CPU 離屏備援渲染器（以重心插值深度與貼圖）。"""
    rgb_buf = np.full((height, width, 3), bg_rgb, dtype=np.uint8)
    mask_buf = np.zeros((height, width), dtype=np.uint8)
    z_buf = np.full((height, width), np.inf, dtype=np.float32)

    for sm in submeshes:
        cam_pts = (R @ sm.vertices.T).T + t[None, :]
        zs = cam_pts[:, 2]
        us = fx * (cam_pts[:, 0] / np.maximum(zs, 1e-6)) + cx
        vs = fy * (cam_pts[:, 1] / np.maximum(zs, 1e-6)) + cy

        for f in sm.faces:
            z0, z1, z2 = zs[f]
            if z0 <= 0.02 or z1 <= 0.02 or z2 <= 0.02:
                continue
            pts2d = np.array([[us[f[0]], vs[f[0]]], [us[f[1]], vs[f[1]]], [us[f[2]], vs[f[2]]]], dtype=np.float32)
            x0 = max(0, int(np.floor(pts2d[:, 0].min())))
            x1 = min(width - 1, int(np.ceil(pts2d[:, 0].max())))
            y0 = max(0, int(np.floor(pts2d[:, 1].min())))
            y1 = min(height - 1, int(np.ceil(pts2d[:, 1].max())))
            if x1 < x0 or y1 < y0:
                continue

            denom = (pts2d[1, 1] - pts2d[2, 1]) * (pts2d[0, 0] - pts2d[2, 0]) + (
                pts2d[2, 0] - pts2d[1, 0]
            ) * (pts2d[0, 1] - pts2d[2, 1])
            if abs(denom) < 1e-6:
                continue

            gx, gy = np.meshgrid(np.arange(x0, x1 + 1), np.arange(y0, y1 + 1))
            w0 = ((pts2d[1, 1] - pts2d[2, 1]) * (gx - pts2d[2, 0]) + (pts2d[2, 0] - pts2d[1, 0]) * (gy - pts2d[2, 1])) / denom
            w1 = ((pts2d[2, 1] - pts2d[0, 1]) * (gx - pts2d[2, 0]) + (pts2d[0, 0] - pts2d[2, 0]) * (gy - pts2d[2, 1])) / denom
            w2 = 1.0 - w0 - w1
            inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not inside.any():
                continue

            z_interp = w0 * z0 + w1 * z1 + w2 * z2
            sub_z = z_buf[y0 : y1 + 1, x0 : x1 + 1]
            closer = inside & (z_interp < sub_z)
            if not closer.any():
                continue

            sub_z[closer] = z_interp[closer]
            mask_buf[y0 : y1 + 1, x0 : x1 + 1][closer] = 255
            if sm.texture is not None:
                th, tw = sm.texture.shape[:2]
                uv_f = sm.uvs[f]
                u_tex = w0[closer] * uv_f[0, 0] + w1[closer] * uv_f[1, 0] + w2[closer] * uv_f[2, 0]
                v_tex = w0[closer] * uv_f[0, 1] + w1[closer] * uv_f[1, 1] + w2[closer] * uv_f[2, 1]
                tx = np.clip(np.round(u_tex * (tw - 1)).astype(int), 0, tw - 1)
                ty = np.clip(np.round((1.0 - v_tex) * (th - 1)).astype(int), 0, th - 1)
                rgb_buf[y0 : y1 + 1, x0 : x1 + 1][closer] = sm.texture[ty, tx]
            else:
                col_f = sm.colors[f].astype(np.float32)
                c_pix = (
                    w0[closer, None] * col_f[0]
                    + w1[closer, None] * col_f[1]
                    + w2[closer, None] * col_f[2]
                )
                rgb_buf[y0 : y1 + 1, x0 : x1 + 1][closer] = np.clip(c_pix, 0, 255).astype(np.uint8)

    return rgb_buf, mask_buf


def render_camera_view(
    mesh_or_submeshes: trimesh.Scene | trimesh.Trimesh | list[TexturedSubmesh],
    R: np.ndarray,
    t: np.ndarray,
    fx: float,
    fy: float,
    cx: float,
    cy: float,
    width: int,
    height: int,
    bg_rgb: tuple[int, int, int] = (0, 0, 0),
    force_cpu: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """依 COLMAP 針孔參數與外參 (R, t) 離屏渲染 unlit 影像與二值前景遮罩 (0|255)。"""
    submeshes = (
        mesh_or_submeshes
        if isinstance(mesh_or_submeshes, list)
        else _extract_submeshes(mesh_or_submeshes)
    )
    if not force_cpu:
        try:
            return _render_moderngl(
                submeshes, R, t, fx, fy, cx, cy, width, height, bg_rgb=bg_rgb
            )
        except Exception:
            pass
    return _render_cpu_fallback(
        submeshes, R, t, fx, fy, cx, cy, width, height, bg_rgb=bg_rgb
    )


def render_colmap_views(
    glb_path: Path,
    poses: Iterable[ImagePose],
    cameras: dict[int, CameraModel],
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    scene_or_mesh = trimesh.load(glb_path)
    submeshes = _extract_submeshes(scene_or_mesh)
    results: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for pose in poses:
        cam = cameras[pose.camera_id]
        fx, fy, cx, cy = cam.intrinsics_pinhole
        rgb, mask = render_camera_view(
            submeshes,
            pose.R,
            pose.tvec,
            fx,
            fy,
            cx,
            cy,
            cam.width,
            cam.height,
        )
        results[pose.name] = (rgb, mask)
    return results


def _look_at_rt(eye: np.ndarray, target: np.ndarray, up_hint: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """回傳 COLMAP 相機外參 (R, t)：+Z 指向 target，+Y 朝下。"""
    forward = target - eye
    forward /= np.linalg.norm(forward) + 1e-12
    right = np.cross(forward, up_hint)
    if np.linalg.norm(right) < 1e-6:
        right = np.cross(forward, np.array([1.0, 0.0, 0.0]))
    right /= np.linalg.norm(right) + 1e-12
    down = np.cross(forward, right)
    down /= np.linalg.norm(down) + 1e-12
    R = np.vstack([right, down, forward])
    t = -R @ eye
    return R, t


def generate_mesh_previews(
    glb_path: Path,
    spin_webp_path: Path,
    thumb_jpg_path: Path,
    up_vec: np.ndarray | None = None,
    n_frames: int = 36,
    size: int = 512,
) -> None:
    """從 GLB 模型渲染 36 幀平順旋轉預覽 spin.webp 與靜態縮圖 thumb.jpg。"""
    scene_or_mesh = trimesh.load(glb_path)
    submeshes = _extract_submeshes(scene_or_mesh)
    if not submeshes:
        return

    all_v = np.vstack([sm.vertices for sm in submeshes])
    center = 0.5 * (all_v.min(axis=0) + all_v.max(axis=0))
    radius = float(np.linalg.norm(all_v - center, axis=1).max()) + 1e-6

    up = np.array([0.0, 1.0, 0.0], dtype=np.float64) if up_vec is None else up_vec / (np.linalg.norm(up_vec) + 1e-12)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    if abs(np.dot(ref, up)) > 0.9:
        ref = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    east = np.cross(ref, up)
    east /= np.linalg.norm(east) + 1e-12
    north = np.cross(up, east)

    fx = fy = float(size) * 1.25
    cx = cy = float(size) * 0.5
    dist = radius * 2.75
    elev = np.radians(20.0)

    frames: list[Image.Image] = []
    for i in range(n_frames):
        theta = 2.0 * np.pi * (i / float(n_frames))
        dir_vec = (
            np.cos(elev) * (np.cos(theta) * north + np.sin(theta) * east)
            + np.sin(elev) * up
        )
        eye = center + dir_vec * dist
        R, t = _look_at_rt(eye, center, up)
        rgb, mask = render_camera_view(
            submeshes, R, t, fx, fy, cx, cy, size, size, bg_rgb=(245, 247, 248)
        )
        # Soft drop shadow underneath foreground
        canvas = np.full((size, size, 3), (244, 246, 248), dtype=np.uint8)
        fg = mask > 127
        if fg.any():
            ys, xs = np.where(fg)
            cy_s = min(size - 20, int(ys.max()) + 8)
            cx_s = int(xs.mean())
            rx = max(24, int((xs.max() - xs.min()) * 0.42))
            ry = max(8, int(rx * 0.22))
            shadow = np.zeros((size, size), dtype=np.float32)
            cv2.ellipse(shadow, (cx_s, cy_s), (rx, ry), 0, 0, 360, 0.22, -1)
            shadow = cv2.GaussianBlur(shadow, (31, 31), 9)
            canvas = (canvas.astype(np.float32) * (1.0 - shadow[:, :, None])).astype(np.uint8)
            canvas[fg] = rgb[fg]
        frames.append(Image.fromarray(canvas, mode="RGB"))

    spin_webp_path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        spin_webp_path,
        format="WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=85,
        loop=0,
        quality=82,
    )
    frames[0].save(thumb_jpg_path, format="JPEG", quality=90)


def generate_photo_spin_preview(
    image_paths: list[Path],
    masks: dict[str, np.ndarray] | None,
    angles_deg: dict[str, tuple[float, float]] | None,
    photo_spin_path: Path,
    thumb_jpg_path: Path,
    n_frames: int = 36,
    size: int = 512,
) -> None:
    """照片旋轉退回模式：依方位角排序並以前景重心穩定裁切為 360° 動圖。"""
    if not image_paths:
        return

    def _sort_key(p: Path) -> tuple[float, float, str]:
        if angles_deg and p.name in angles_deg:
            az, el = angles_deg[p.name]
            # Prefer near-horizon frames first by sorting primarily on azimuth bucket & closeness to 15 deg el
            return (az, abs(el - 15.0), p.name)
        return (0.0, 0.0, p.name)

    ordered = sorted(image_paths, key=_sort_key)
    if len(ordered) > n_frames:
        idxs = np.linspace(0, len(ordered) - 1, n_frames, dtype=int)
        ordered = [ordered[i] for i in idxs]

    frames: list[Image.Image] = []
    for p in ordered:
        with Image.open(p) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        h, w = rgb.shape[:2]
        m = masks.get(p.name) if masks else None
        if m is not None and (m > 127).any():
            ys, xs = np.where(m > 127)
            y0, y1 = int(ys.min()), int(ys.max())
            x0, x1 = int(xs.min()), int(xs.max())
            box_side = int(max(y1 - y0, x1 - x0) * 1.25)
            cy = (y0 + y1) // 2
            cx = (x0 + x1) // 2
            half = max(32, box_side // 2)
            crop = np.full((2 * half, 2 * half, 3), 245, dtype=np.uint8)
            sx0, sx1 = max(0, cx - half), min(w, cx + half)
            sy0, sy1 = max(0, cy - half), min(h, cy + half)
            dx0, dy0 = sx0 - (cx - half), sy0 - (cy - half)
            fg_crop = rgb.copy()
            fg_crop[m <= 127] = 245
            crop[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] = fg_crop[sy0:sy1, sx0:sx1]
            pil_out = Image.fromarray(crop, mode="RGB").resize((size, size), Image.Resampling.LANCZOS)
        else:
            side = min(h, w)
            y0, x0 = (h - side) // 2, (w - side) // 2
            pil_out = Image.fromarray(rgb[y0 : y0 + side, x0 : x0 + side], mode="RGB").resize(
                (size, size), Image.Resampling.LANCZOS
            )
        frames.append(pil_out)

    photo_spin_path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        photo_spin_path,
        format="WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
        quality=82,
    )
    frames[0].save(thumb_jpg_path, format="JPEG", quality=90)


def generate_quick_photo_preview(
    image_paths: list[Path],
    output_path: Path,
    max_frames: int = 20,
    cell_size: int = 256,
) -> int:
    if not image_paths:
        raise ValueError("快速預覽至少需要一張照片")

    indexes = np.linspace(0, len(image_paths) - 1, min(max_frames, len(image_paths)), dtype=int)
    selected_paths = [image_paths[int(i)] for i in indexes]
    columns = 4
    rows = (len(selected_paths) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * cell_size, rows * cell_size), (244, 244, 244))
    rendered = 0

    for path in selected_paths:
        try:
            with Image.open(path) as source:
                frame = ImageOps.exif_transpose(source).convert("RGB")
            frame.thumbnail((cell_size - 8, cell_size - 8), Image.Resampling.LANCZOS)
        except (OSError, ValueError):
            continue

        x = (rendered % columns) * cell_size + (cell_size - frame.width) // 2
        y = (rendered // columns) * cell_size + (cell_size - frame.height) // 2
        sheet.paste(frame, (x, y))
        rendered += 1

    if rendered == 0:
        raise ValueError("快速預覽沒有可用照片")

    rows = (rendered + columns - 1) // columns
    if rows < sheet.height // cell_size:
        sheet = sheet.crop((0, 0, sheet.width, rows * cell_size))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = BytesIO()
    sheet.save(encoded, format="JPEG", quality=76, optimize=True)
    temp_path = output_path.with_name(f"{output_path.stem}.tmp.jpg")
    temp_path.write_bytes(encoded.getvalue())
    temp_path.replace(output_path)
    return rendered
