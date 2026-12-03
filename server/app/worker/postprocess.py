from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import struct
from typing import Iterable

import cv2
import numpy as np
from PIL import Image
import pymeshlab
from skimage.measure import marching_cubes
import trimesh

from app.worker.colmap_io import CameraModel, ImagePose, SparseModel, estimate_ray_intersection_center


def filter_mesh_by_train_masks(
    mesh: trimesh.Trimesh,
    train_poses: Iterable[ImagePose],
    cameras: dict[int, CameraModel],
    train_masks: dict[str, np.ndarray],
    dilate_px: int = 4,
    max_outside_frac: float = 0.15,
) -> trimesh.Trimesh:
    """僅使用 train_views 遮罩剔除落在前景外部的背景／桌面殘留面片。"""
    if len(mesh.faces) == 0:
        return mesh

    poses = [p for p in train_poses if p.name in train_masks]
    if not poses:
        return mesh

    dilated_masks: dict[str, np.ndarray] = {}
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1))
    for p in poses:
        m = (train_masks[p.name] > 127).astype(np.uint8)
        if dilate_px > 0:
            m = cv2.dilate(m, kernel)
        dilated_masks[p.name] = m > 0

    centroids = mesh.triangles_center.astype(np.float64)
    n_faces = len(centroids)
    vis_count = np.zeros(n_faces, dtype=np.int32)
    out_count = np.zeros(n_faces, dtype=np.int32)

    for p in poses:
        cam = cameras[p.camera_id]
        fx, fy, cx, cy = cam.intrinsics_pinhole
        cam_pts = (p.R @ centroids.T).T + p.tvec[None, :]
        z = cam_pts[:, 2]
        in_front = z > 0.05
        u = np.round(fx * (cam_pts[:, 0] / np.where(in_front, z, 1.0)) + cx).astype(np.int32)
        v = np.round(fy * (cam_pts[:, 1] / np.where(in_front, z, 1.0)) + cy).astype(np.int32)
        in_bounds = in_front & (u >= 0) & (u < cam.width) & (v >= 0) & (v < cam.height)
        if not in_bounds.any():
            continue
        vis_count[in_bounds] += 1
        fg = dilated_masks[p.name][v[in_bounds], u[in_bounds]]
        out_idx = np.where(in_bounds)[0][~fg]
        out_count[out_idx] += 1

    bad = (vis_count >= 2) & ((out_count / np.maximum(vis_count, 1)) > max_outside_frac)
    keep_mask = ~bad
    if keep_mask.sum() < 10:
        return mesh

    filtered = mesh.submesh([keep_mask], append=True)
    if not isinstance(filtered, trimesh.Trimesh) or len(filtered.faces) == 0:
        return mesh

    comps = filtered.split(only_watertight=False)
    if len(comps) > 1:
        comps.sort(key=lambda c: len(c.faces), reverse=True)
        max_f = len(comps[0].faces)
        kept = [c for c in comps if len(c.faces) >= max(50, int(max_f * 0.15))]
        if kept:
            filtered = trimesh.util.concatenate(kept)
    return filtered


def _project_mesh_mask(
    vertices: np.ndarray,
    faces: np.ndarray,
    pose: ImagePose,
    cam: CameraModel,
    scale_factor: float = 0.25,
) -> np.ndarray:
    """快速光柵化網格在訓練視角上的輪廓遮罩，用於檢查是否有低紋理破洞。"""
    from app.worker.render import TexturedSubmesh, render_camera_view

    w = max(64, int(round(cam.width * scale_factor)))
    h = max(64, int(round(cam.height * scale_factor)))
    fx, fy, cx, cy = cam.intrinsics_pinhole
    sm = TexturedSubmesh(
        vertices=vertices.astype(np.float32),
        faces=faces.astype(np.int32),
        uvs=np.zeros((len(vertices), 2), dtype=np.float32),
        colors=np.full((len(vertices), 3), 200, dtype=np.uint8),
        texture=None,
    )
    _, mask = render_camera_view(
        [sm],
        pose.R,
        pose.tvec,
        fx * scale_factor,
        fy * scale_factor,
        cx * scale_factor,
        cy * scale_factor,
        w,
        h,
    )
    return mask > 127


def compute_train_mask_iou(
    mesh: trimesh.Trimesh,
    train_poses: list[ImagePose],
    cameras: dict[int, CameraModel],
    train_masks: dict[str, np.ndarray],
    sample_n: int = 8,
) -> float:
    poses = [p for p in train_poses if p.name in train_masks]
    if not poses or len(mesh.faces) == 0:
        return 0.0
    idxs = np.linspace(0, len(poses) - 1, min(sample_n, len(poses)), dtype=int)
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    ious: list[float] = []
    for i in idxs:
        p = poses[i]
        cam = cameras[p.camera_id]
        pm = _project_mesh_mask(verts, faces, p, cam, scale_factor=0.25)
        gt = cv2.resize(
            train_masks[p.name],
            (pm.shape[1], pm.shape[0]),
            interpolation=cv2.INTER_NEAREST,
        ) > 127
        inter = int((pm & gt).sum())
        union = int((pm | gt).sum())
        ious.append(float(inter) / float(union) if union > 0 else 0.0)
    return float(np.mean(ious)) if ious else 0.0


def carve_visual_hull_mesh(
    train_poses: list[ImagePose],
    cameras: dict[int, CameraModel],
    train_masks: dict[str, np.ndarray],
    anchor_points: np.ndarray,
    grid_res: int = 192,
) -> trimesh.Trimesh | None:
    """僅用 train_views 遮罩建立 3D Visual Hull 空間雕刻流形網格（64^3 粗定界 -> 192^3 精雕），避免局部 SIFT 截斷光滑車身。"""
    poses = [p for p in train_poses if p.name in train_masks]
    if len(poses) < 6 or len(anchor_points) < 10:
        return None

    lo = np.percentile(anchor_points, 1, axis=0)
    hi = np.percentile(anchor_points, 99, axis=0)
    span = np.maximum(hi - lo, 0.2)
    ray_center = estimate_ray_intersection_center(poses, cameras, train_masks)
    obj_center = ray_center if ray_center is not None else np.median(anchor_points, axis=0)
    cam_dist = float(np.median([np.linalg.norm(p.camera_center - obj_center) for p in poses]))
    wide_min = np.minimum(lo - span * 0.5, obj_center - cam_dist * 0.85)
    wide_max = np.maximum(hi + span * 0.5, obj_center + cam_dist * 0.85)

    raw_masks = {p.name: (train_masks[p.name] > 127) for p in poses}

    def _carve_grid(bmin: np.ndarray, bmax: np.ndarray, res: int) -> np.ndarray:
        xs = np.linspace(bmin[0], bmax[0], res, dtype=np.float32)
        ys = np.linspace(bmin[1], bmax[1], res, dtype=np.float32)
        zs = np.linspace(bmin[2], bmax[2], res, dtype=np.float32)
        gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
        pts = np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1)

        vis_cnt = np.zeros(len(pts), dtype=np.int16)
        out_cnt = np.zeros(len(pts), dtype=np.int16)
        batch = 500_000
        for p in poses:
            cam = cameras[p.camera_id]
            fx, fy, cx, cy = cam.intrinsics_pinhole
            R = p.R.astype(np.float32)
            t = p.tvec.astype(np.float32)
            m = raw_masks[p.name]
            for s in range(0, len(pts), batch):
                sub = pts[s : s + batch]
                c = (R @ sub.T).T + t[None, :]
                z = c[:, 2]
                ok_z = z > 0.05
                u = np.round(fx * (c[:, 0] / np.where(ok_z, z, 1.0)) + cx).astype(np.int32)
                v = np.round(fy * (c[:, 1] / np.where(ok_z, z, 1.0)) + cy).astype(np.int32)
                in_b = ok_z & (u >= 0) & (u < cam.width) & (v >= 0) & (v < cam.height)
                if not in_b.any():
                    continue
                vis_cnt[s : s + batch][in_b] += 1
                fg = m[v[in_b], u[in_b]]
                out_idx = np.where(in_b)[0][~fg]
                out_cnt[s : s + batch][out_idx] += 1

        occ = (vis_cnt >= max(4, len(poses) // 3)) & (
            out_cnt <= np.maximum(2, np.round(vis_cnt * 0.06).astype(np.int16))
        )
        return occ.reshape((res, res, res)), pts

    # Stage 1: 64^3 wide coarse bounding search
    coarse_res = 64
    coarse_occ, coarse_pts = _carve_grid(wide_min, wide_max, coarse_res)
    occ_pts = coarse_pts[coarse_occ.ravel()]
    if len(occ_pts) >= 8:
        coarse_step = (wide_max - wide_min) / float(coarse_res - 1)
        bmin = occ_pts.min(axis=0) - 2.0 * coarse_step
        bmax = occ_pts.max(axis=0) + 2.0 * coarse_step
    else:
        bmin = lo - span * 0.35
        bmax = hi + span * 0.35

    # Stage 2: fine grid carving inside exact tight bounding box
    fine_occ, _ = _carve_grid(bmin, bmax, grid_res)
    vol = fine_occ.astype(np.float32)
    if vol.sum() < 27:
        return None

    vol_pad = np.pad(vol, 1, mode="constant", constant_values=0.0)
    vol_pad = cv2.GaussianBlur(vol_pad.reshape(grid_res + 2, -1), (3, 3), 0.7).reshape(
        grid_res + 2, grid_res + 2, grid_res + 2
    )
    verts, faces, _, _ = marching_cubes(vol_pad, level=0.48)
    # marching_cubes emits inward normals on 1-inside / 0-outside volumes; flip triangle winding
    faces = faces[:, [0, 2, 1]]
    verts = verts - 1.0
    step = (bmax - bmin) / float(grid_res - 1)
    verts = bmin[None, :] + verts * step[None, :]
    vh_mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    comps = vh_mesh.split(only_watertight=False)
    if comps:
        comps.sort(key=lambda c: len(c.faces), reverse=True)
        vh_mesh = comps[0]
    try:
        trimesh.smoothing.filter_taubin(vh_mesh, iterations=6)
    except Exception:
        pass
    if len(vh_mesh.faces) > 0:
        outward_dot = float(
            np.sum(
                vh_mesh.face_normals
                * (vh_mesh.triangles_center - vh_mesh.vertices.mean(axis=0)),
                axis=1,
            ).mean()
        )
        if outward_dot < 0.0:
            vh_mesh.invert()
    return vh_mesh


def supplement_missing_silhouette(
    mvs_mesh: trimesh.Trimesh,
    vh_mesh: trimesh.Trimesh,
    train_poses: list[ImagePose],
    cameras: dict[int, CameraModel],
    train_masks: dict[str, np.ndarray],
) -> trimesh.Trimesh:
    """只以 Visual Hull 補齊 MVS 網格在訓練視角漏失的部位（如黑色提把或輪子），絕不雙層重疊。"""
    train_iou = compute_train_mask_iou(mvs_mesh, train_poses, cameras, train_masks)
    if train_iou < 0.86:
        return vh_mesh
    if train_iou >= 0.93:
        return mvs_mesh

    poses = [p for p in train_poses if p.name in train_masks]
    if not poses:
        return mvs_mesh
    idxs = np.linspace(0, len(poses) - 1, min(16, len(poses)), dtype=int)
    verts_mvs = np.asarray(mvs_mesh.vertices, dtype=np.float32)
    faces_mvs = np.asarray(mvs_mesh.faces, dtype=np.int32)

    missing_masks: dict[str, np.ndarray] = {}
    for i in idxs:
        p = poses[i]
        cam = cameras[p.camera_id]
        mvs_cov = _project_mesh_mask(verts_mvs, faces_mvs, p, cam, scale_factor=0.25)
        gt = cv2.resize(
            train_masks[p.name],
            (mvs_cov.shape[1], mvs_cov.shape[0]),
            interpolation=cv2.INTER_NEAREST,
        ) > 127
        missing_masks[p.name] = gt & (~mvs_cov)

    centroids = vh_mesh.triangles_center.astype(np.float64)
    n_f = len(centroids)
    vis_cnt = np.zeros(n_f, dtype=np.int32)
    miss_cnt = np.zeros(n_f, dtype=np.int32)
    for i in idxs:
        p = poses[i]
        cam = cameras[p.camera_id]
        mm = missing_masks[p.name]
        mh, mw = mm.shape
        fx, fy, cx, cy = cam.intrinsics_pinhole
        sc_x = mw / float(cam.width)
        sc_y = mh / float(cam.height)
        cp = (p.R @ centroids.T).T + p.tvec[None, :]
        z = cp[:, 2]
        ok = z > 0.05
        u = np.round((fx * (cp[:, 0] / np.where(ok, z, 1.0)) + cx) * sc_x).astype(np.int32)
        v = np.round((fy * (cp[:, 1] / np.where(ok, z, 1.0)) + cy) * sc_y).astype(np.int32)
        in_b = ok & (u >= 0) & (u < mw) & (v >= 0) & (v < mh)
        if not in_b.any():
            continue
        vis_cnt[in_b] += 1
        hits = mm[v[in_b], u[in_b]]
        miss_cnt[np.where(in_b)[0][hits]] += 1

    keep_vh = (vis_cnt >= 2) & ((miss_cnt / np.maximum(vis_cnt, 1)) >= 0.20)
    if keep_vh.sum() < 20:
        return mvs_mesh
    vh_patch = vh_mesh.submesh([keep_vh], append=True)
    if not isinstance(vh_patch, trimesh.Trimesh) or len(vh_patch.faces) == 0:
        return mvs_mesh
    return trimesh.util.concatenate([mvs_mesh, vh_patch])


def clean_and_decimate_mesh(
    raw_mesh: trimesh.Trimesh,
    out_ply_path: Path,
    target_faces: int = 35000,
) -> Path:
    """使用 PyMeshLab 清理重複頂點、退化面與非流形邊後減面，確保 TextureMesh 穩定打包。"""
    out_ply_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_in = out_ply_path.parent / "_raw_tmp.ply"
    raw_mesh.export(tmp_in)

    ms = pymeshlab.MeshSet()
    ms.load_new_mesh(str(tmp_in))
    ms.meshing_remove_duplicate_vertices()
    ms.meshing_remove_duplicate_faces()
    ms.meshing_remove_null_faces()
    ms.meshing_remove_unreferenced_vertices()
    try:
        ms.meshing_repair_non_manifold_edges()
        ms.meshing_repair_non_manifold_vertices()
    except Exception:
        pass
    try:
        ms.meshing_remove_connected_component_by_face_number(
            mincomponentsize=max(30, int(ms.current_mesh().face_number() * 0.015))
        )
    except Exception:
        pass
    try:
        ms.apply_coord_taubin_smoothing(stepsmoothnum=4)
    except Exception:
        pass
    if ms.current_mesh().face_number() > target_faces:
        ms.meshing_decimation_quadric_edge_collapse(
            targetfacenum=target_faces,
            preservenormal=True,
            preserveboundary=False,
        )
    ms.meshing_remove_null_faces()
    ms.meshing_remove_duplicate_faces()
    ms.meshing_remove_unreferenced_vertices()
    try:
        ms.meshing_repair_non_manifold_edges()
        ms.meshing_repair_non_manifold_vertices()
    except Exception:
        pass
    ms.save_current_mesh(str(out_ply_path), binary=True)
    tmp_in.unlink(missing_ok=True)
    return out_ply_path


def _repack_glb_textures_as_jpeg(glb_bytes: bytes, quality: int = 90) -> bytes:
    """將 GLB 內嵌的 PNG 貼圖轉為 glTF 2.0 原生 image/jpeg，避免 2048/3072px 貼圖因 PNG 過大被降採樣。"""
    magic, version, total_len = struct.unpack_from("<III", glb_bytes, 0)
    if magic != 0x46546C67 or version != 2:
        return glb_bytes

    pos = 12
    json_bytes = b""
    bin_bytes = b""
    while pos + 8 <= len(glb_bytes):
        chunk_len, chunk_type = struct.unpack_from("<II", glb_bytes, pos)
        chunk_data = glb_bytes[pos + 8 : pos + 8 + chunk_len]
        if chunk_type == 0x4E4F534A:  # JSON
            json_bytes = chunk_data
        elif chunk_type == 0x004E4942:  # BIN
            bin_bytes = chunk_data
        pos += 8 + chunk_len

    if not json_bytes or not bin_bytes:
        return glb_bytes

    gltf = json.loads(json_bytes.decode("utf-8"))
    images = gltf.get("images") or []
    buffer_views = gltf.get("bufferViews") or []
    if not images or not buffer_views:
        return glb_bytes

    # Map bufferView index -> replacement bytes
    bv_replacements: dict[int, bytes] = {}
    for img_desc in images:
        bv_idx = img_desc.get("bufferView")
        if bv_idx is None:
            continue
        bv = buffer_views[bv_idx]
        offset = bv.get("byteOffset", 0)
        length = bv["byteLength"]
        raw_img = bin_bytes[offset : offset + length]
        with Image.open(BytesIO(raw_img)) as im:
            buf = BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=quality)
            bv_replacements[bv_idx] = buf.getvalue()
        img_desc["mimeType"] = "image/jpeg"

    if not bv_replacements:
        return glb_bytes

    # Rebuild BIN buffer preserving 4-byte alignment for every bufferView
    new_bin = bytearray()
    for idx, bv in enumerate(buffer_views):
        if idx in bv_replacements:
            chunk = bv_replacements[idx]
        else:
            old_off = bv.get("byteOffset", 0)
            old_len = bv["byteLength"]
            chunk = bin_bytes[old_off : old_off + old_len]
        while len(new_bin) % 4 != 0:
            new_bin.append(0)
        bv["byteOffset"] = len(new_bin)
        bv["byteLength"] = len(chunk)
        new_bin.extend(chunk)
    while len(new_bin) % 4 != 0:
        new_bin.append(0)

    if gltf.get("buffers"):
        gltf["buffers"][0]["byteLength"] = len(new_bin)

    new_json = bytearray(json.dumps(gltf, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    while len(new_json) % 4 != 0:
        new_json.append(0x20)

    new_total = 12 + 8 + len(new_json) + 8 + len(new_bin)
    out = bytearray()
    out.extend(struct.pack("<III", 0x46546C67, 2, new_total))
    out.extend(struct.pack("<II", len(new_json), 0x4E4F534A))
    out.extend(new_json)
    out.extend(struct.pack("<II", len(new_bin), 0x004E4942))
    out.extend(new_bin)
    return bytes(out)


def export_glb_under_limit(
    obj_path: Path,
    out_glb_path: Path,
    max_mb: float = 5.0,
) -> Path:
    """將 TextureMesh 輸出的 OBJ + 貼圖轉為單一 GLB（內嵌 JPEG 貼圖），保留高解析度並確保 <= max_mb。"""
    out_glb_path.parent.mkdir(parents=True, exist_ok=True)
    scene_or_mesh = trimesh.load(obj_path, process=False)
    max_bytes = int(max_mb * 1024 * 1024)

    def _collect_materials(obj: trimesh.Scene | trimesh.Trimesh) -> list:
        mats = []
        if isinstance(obj, trimesh.Trimesh):
            m = getattr(obj.visual, "material", None)
            if m is not None:
                mats.append(m)
        elif isinstance(obj, trimesh.Scene):
            for g in obj.geometry.values():
                m = getattr(g.visual, "material", None)
                if m is not None:
                    mats.append(m)
        return mats

    mats = _collect_materials(scene_or_mesh)
    orig_imgs = [
        getattr(m, "image", None).copy() if getattr(m, "image", None) is not None else None
        for m in mats
    ]

    for tex_edge in (3072, 2048, 1536, 1024):
        for m, orig in zip(mats, orig_imgs):
            if orig is None:
                continue
            im = orig.convert("RGB")
            if max(im.size) > tex_edge:
                im.thumbnail((tex_edge, tex_edge), Image.Resampling.LANCZOS)
            m.image = im
        raw_glb = scene_or_mesh.export(file_type="glb")
        packed_glb = _repack_glb_textures_as_jpeg(raw_glb, quality=90)
        if len(packed_glb) <= max_bytes or tex_edge == 1024:
            out_glb_path.write_bytes(packed_glb)
            return out_glb_path

    raw_glb = scene_or_mesh.export(file_type="glb")
    out_glb_path.write_bytes(_repack_glb_textures_as_jpeg(raw_glb, quality=85))
    return out_glb_path


def level_uv_texture_multiview(
    obj_path: Path,
    train_model: SparseModel,
    train_rgb: dict[str, np.ndarray],
    train_masks: dict[str, np.ndarray],
    work_res: int = 1024,
) -> None:
    """僅使用 train_views 對 TextureMesh 貼圖做低頻多視角穩健反光/接縫校正，保留高頻細節並嚴格隔離 holdout。"""
    import moderngl
    from app.worker.render import _colmap_projection_matrix

    if not obj_path.exists():
        return
    mtl_path = obj_path.with_suffix(".mtl")
    if not mtl_path.exists():
        for ln in obj_path.read_text(encoding="utf-8", errors="ignore").splitlines()[:20]:
            if ln.strip().lower().startswith("mtllib "):
                cand_mtl = obj_path.parent / ln.strip().split(None, 1)[1].strip()
                if cand_mtl.is_file():
                    mtl_path = cand_mtl
                    break
    tex_path: Path | None = None
    if mtl_path.exists():
        for ln in mtl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = ln.strip()
            if s.lower().startswith("map_kd "):
                cand = obj_path.parent / s.split(None, 1)[1].strip()
                if cand.is_file():
                    tex_path = cand
                    break
    if tex_path is None:
        cands = sorted(obj_path.parent.glob(f"{obj_path.stem}*map_Kd*"))
        if cands:
            tex_path = cands[0]
    if tex_path is None:
        return

    loaded = trimesh.load(obj_path, process=False)
    mesh: trimesh.Trimesh | None = None
    if isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    elif isinstance(loaded, trimesh.Scene):
        for g in loaded.geometry.values():
            if isinstance(g, trimesh.Trimesh):
                mesh = g
                break
    if mesh is None or len(mesh.faces) == 0 or not hasattr(mesh.visual, "uv") or mesh.visual.uv is None:
        return

    uvs = np.asarray(mesh.visual.uv, dtype=np.float32)
    if len(uvs) != len(mesh.vertices):
        return

    with Image.open(tex_path) as tim:
        orig_tex = np.asarray(tim.convert("RGB"), dtype=np.uint8)
    orig_h, orig_w = orig_tex.shape[:2]

    verts = np.asarray(mesh.vertices, dtype=np.float32)
    norms = np.asarray(mesh.vertex_normals, dtype=np.float32)
    idx = np.asarray(mesh.faces, dtype=np.int32).reshape(-1)
    vbo_atlas = np.hstack([uvs[idx], verts[idx], norms[idx]]).astype(np.float32)
    vbo_depth = verts[idx].astype(np.float32)

    poses = [p for p in train_model.images.values() if p.name in train_rgb and p.name in train_masks]
    if len(poses) < 6:
        return

    ctx = moderngl.create_standalone_context()
    try:
        # 1. Rasterize UV -> world position & world normal
        pos_tex = ctx.texture((work_res, work_res), 4, dtype="f4")
        nrm_tex = ctx.texture((work_res, work_res), 4, dtype="f4")
        uv_fbo = ctx.framebuffer(color_attachments=[pos_tex, nrm_tex])
        uv_fbo.use()
        ctx.disable(moderngl.DEPTH_TEST)
        ctx.disable(moderngl.CULL_FACE)
        ctx.clear(0.0, 0.0, 0.0, 0.0)

        atlas_prog = ctx.program(
            vertex_shader="""
            #version 330
            in vec2 in_uv;
            in vec3 in_pos;
            in vec3 in_nrm;
            out vec3 v_pos;
            out vec3 v_nrm;
            void main() {
                gl_Position = vec4(in_uv.x * 2.0 - 1.0, in_uv.y * 2.0 - 1.0, 0.0, 1.0);
                v_pos = in_pos;
                v_nrm = in_nrm;
            }
            """,
            fragment_shader="""
            #version 330
            in vec3 v_pos;
            in vec3 v_nrm;
            layout(location=0) out vec4 o_pos;
            layout(location=1) out vec4 o_nrm;
            void main() {
                o_pos = vec4(v_pos, 1.0);
                o_nrm = vec4(normalize(v_nrm), 1.0);
            }
            """,
        )
        vbo_a = ctx.buffer(vbo_atlas.tobytes())
        vao_a = ctx.vertex_array(atlas_prog, [(vbo_a, "2f 3f 3f", "in_uv", "in_pos", "in_nrm")])
        vao_a.render(moderngl.TRIANGLES)
        vao_a.release()
        vbo_a.release()
        atlas_prog.release()

        pos_map = np.frombuffer(uv_fbo.read(attachment=0, components=4, dtype="f4"), dtype=np.float32).reshape((work_res, work_res, 4))[::-1].copy()
        nrm_map = np.frombuffer(uv_fbo.read(attachment=1, components=4, dtype="f4"), dtype=np.float32).reshape((work_res, work_res, 4))[::-1].copy()
        uv_fbo.release()
        pos_tex.release()
        nrm_tex.release()

        valid_uv = pos_map[:, :, 3] > 0.5
        if int(valid_uv.sum()) < 256:
            return
        vy, vx = np.where(valid_uv)
        pts_world = pos_map[vy, vx, :3]  # (K, 3)
        nrm_world = nrm_map[vy, vx, :3]  # (K, 3)

        # 2. Fast camera-space depth rendering program for occlusion test
        depth_prog = ctx.program(
            vertex_shader="""
            #version 330
            uniform mat4 u_mvp;
            uniform mat4 u_view;
            in vec3 in_pos;
            out float v_zcam;
            void main() {
                gl_Position = u_mvp * vec4(in_pos, 1.0);
                vec4 cp = u_view * vec4(in_pos, 1.0);
                v_zcam = cp.z;
            }
            """,
            fragment_shader="""
            #version 330
            in float v_zcam;
            out vec4 f_out;
            void main() {
                f_out = vec4(v_zcam, 0.0, 0.0, 1.0);
            }
            """,
        )
        vbo_d = ctx.buffer(vbo_depth.tobytes())
        vao_d = ctx.vertex_array(depth_prog, [(vbo_d, "3f", "in_pos")])

        k_pts = len(pts_world)
        erode_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        obj_center = np.median(pts_world, axis=0)
        cam_dist = float(np.median([np.linalg.norm(p.camera_center - obj_center) for p in poses]))
        depth_tol = 0.025 * max(cam_dist, 0.2)

        # Pass 1: collect sampled RGBs & angle weights
        sampled_rgb: list[np.ndarray] = []
        sampled_idx: list[np.ndarray] = []
        sampled_w: list[np.ndarray] = []

        sum_w = np.zeros(k_pts, dtype=np.float64)
        sum_rgb = np.zeros((k_pts, 3), dtype=np.float64)

        depth_cache: dict[tuple[int, int], tuple[Any, Any, Any]] = {}
        for p in poses:
            cam = train_model.cameras[p.camera_id]
            sc = min(0.30, 400.0 / float(max(cam.width, cam.height)))
            dw = max(64, int(round(cam.width * sc)))
            dh = max(64, int(round(cam.height * sc)))
            if (dw, dh) not in depth_cache:
                dt = ctx.texture((dw, dh), 1, dtype="f4")
                drb = ctx.depth_renderbuffer((dw, dh))
                dfbo = ctx.framebuffer(color_attachments=[dt], depth_attachment=drb)
                depth_cache[(dw, dh)] = (dfbo, dt, drb)
            dfbo, _, _ = depth_cache[(dw, dh)]
            dfbo.use()
            ctx.enable(moderngl.DEPTH_TEST)
            ctx.disable(moderngl.CULL_FACE)
            ctx.clear(1e6, 0.0, 0.0, 0.0)

            fx, fy, cx, cy = cam.intrinsics_pinhole
            view_m = np.eye(4, dtype=np.float32)
            view_m[:3, :3] = p.R.astype(np.float32)
            view_m[:3, 3] = p.tvec.astype(np.float32)
            proj_m = _colmap_projection_matrix(fx * sc, fy * sc, cx * sc, cy * sc, dw, dh)
            depth_prog["u_view"].write(view_m.T.astype(np.float32).tobytes())
            depth_prog["u_mvp"].write((proj_m @ view_m).T.astype(np.float32).tobytes())
            vao_d.render(moderngl.TRIANGLES)

            z_img = np.frombuffer(dfbo.read(attachment=0, components=1, dtype="f4"), dtype=np.float32).reshape((dh, dw))[::-1].copy()

            cam_pts = (p.R.astype(np.float32) @ pts_world.T).T + p.tvec.astype(np.float32)[None, :]
            zs = cam_pts[:, 2]
            ok_z = zs > 0.05
            us = fx * (cam_pts[:, 0] / np.where(ok_z, zs, 1.0)) + cx
            vs = fy * (cam_pts[:, 1] / np.where(ok_z, zs, 1.0)) + cy
            ui = np.round(us).astype(np.int32)
            vi = np.round(vs).astype(np.int32)
            in_b = ok_z & (ui >= 2) & (ui < cam.width - 2) & (vi >= 2) & (vi < cam.height - 2)
            if not in_b.any():
                continue

            idxs = np.where(in_b)[0]
            du = np.clip(np.round(us[idxs] * sc).astype(np.int32), 0, dw - 1)
            dv = np.clip(np.round(vs[idxs] * sc).astype(np.int32), 0, dh - 1)
            unocc = zs[idxs] <= (z_img[dv, du] + depth_tol)
            idxs = idxs[unocc]
            if len(idxs) == 0:
                continue

            mask_er = cv2.erode((train_masks[p.name] > 127).astype(np.uint8), erode_k) > 0
            ui_sub, vi_sub = ui[idxs], vi[idxs]
            in_fg = mask_er[vi_sub, ui_sub]
            idxs = idxs[in_fg]
            if len(idxs) == 0:
                continue

            view_vecs = p.camera_center.astype(np.float32)[None, :] - pts_world[idxs]
            view_norms = np.linalg.norm(view_vecs, axis=1, keepdims=True) + 1e-8
            view_dirs = view_vecs / view_norms
            cos_t = np.abs(np.sum(nrm_world[idxs] * view_dirs, axis=1))
            front = cos_t > 0.15
            idxs = idxs[front]
            cos_t = cos_t[front]
            if len(idxs) == 0:
                continue

            w = (cos_t.astype(np.float64)) ** 4
            rgb_vals = train_rgb[p.name][vi[idxs], ui[idxs]].astype(np.float32)

            np.add.at(sum_w, idxs, w)
            np.add.at(sum_rgb, idxs, rgb_vals * w[:, None])
            sampled_idx.append(idxs)
            sampled_rgb.append(rgb_vals)
            sampled_w.append(w)

        for dfbo, dt, drb in depth_cache.values():
            dfbo.release()
            dt.release()
            drb.release()
        vao_d.release()
        vbo_d.release()
        depth_prog.release()
    finally:
        ctx.release()

    if not sampled_idx:
        return

    cov_k = sum_w > 1e-6
    mu = np.zeros((k_pts, 3), dtype=np.float32)
    mu[cov_k] = (sum_rgb[cov_k] / sum_w[cov_k, None]).astype(np.float32)

    # Pass 2: 2-iteration Cauchy IRLS robust mean suppresses specular highlights
    for _ in range(2):
        r_sum_w = np.zeros(k_pts, dtype=np.float64)
        r_sum_rgb = np.zeros((k_pts, 3), dtype=np.float64)
        for idxs, rgb_vals, w in zip(sampled_idx, sampled_rgb, sampled_w):
            diff2 = np.sum(((rgb_vals - mu[idxs]) / 28.0) ** 2, axis=1)
            w_rob = w / (1.0 + diff2)
            np.add.at(r_sum_w, idxs, w_rob)
            np.add.at(r_sum_rgb, idxs, rgb_vals * w_rob[:, None])
        ok_r = r_sum_w > 1e-8
        mu[ok_r] = (r_sum_rgb[ok_r] / r_sum_w[ok_r, None]).astype(np.float32)

    # Check UV alignment sanity against original texture before applying residual
    orig_small = np.asarray(
        Image.fromarray(orig_tex, mode="RGB").resize((work_res, work_res), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )
    orig_vals = orig_small[vy[cov_k], vx[cov_k]]
    corr = float(np.corrcoef(orig_vals.mean(axis=1), mu[cov_k].mean(axis=1))[0, 1]) if int(cov_k.sum()) > 100 else 0.0
    if not np.isfinite(corr) or corr < 0.15:
        return

    mv_img = orig_small.copy()
    mv_img[vy[cov_k], vx[cov_k]] = mu[cov_k]
    cov_map = np.zeros((work_res, work_res), dtype=np.float32)
    cov_map[vy[cov_k], vx[cov_k]] = 1.0

    diff_map = (mv_img - orig_small) * cov_map[:, :, None]
    blur_diff = cv2.GaussianBlur(diff_map, (0, 0), sigmaX=9.0)
    blur_cov = cv2.GaussianBlur(cov_map, (0, 0), sigmaX=9.0)
    smooth_delta = np.zeros_like(blur_diff)
    active = blur_cov >= 0.05
    smooth_delta[active] = blur_diff[active] / np.maximum(blur_cov[active][:, None], 0.15)
    smooth_delta = np.clip(smooth_delta, -40.0, 40.0)

    if (orig_w, orig_h) != (work_res, work_res):
        delta_full = cv2.resize(smooth_delta, (orig_w, orig_h), interpolation=cv2.INTER_LINEAR)
    else:
        delta_full = smooth_delta

    corrected = np.clip(orig_tex.astype(np.float32) + delta_full, 0.0, 255.0).astype(np.uint8)
    save_kw: dict[str, Any] = {"quality": 95} if tex_path.suffix.lower() in {".jpg", ".jpeg"} else {}
    Image.fromarray(corrected, mode="RGB").save(tex_path, **save_kw)
