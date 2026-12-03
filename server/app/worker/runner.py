from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import httpx
import numpy as np
from PIL import Image
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Item, ItemFrame
from app.search.embeddings import get_embedder
from app.worker.features import _crop_foreground_on_neutral, extract_item_features
from app.worker.recon import _fallback_photo_mode, reconstruct_item
from app.worker.segment import blur_sensitive_image, segment_image


def _collect_item_inputs(item_id: str) -> tuple[bool, int, list[Path], dict[str, dict]]:
    settings = get_settings()
    engine = get_engine()
    with Session(engine) as db:
        item = db.get(Item, item_id)
        if item is None:
            raise RuntimeError(f"找不到物品：{item_id}")
        frames = db.exec(
            select(ItemFrame)
            .where(ItemFrame.item_id == item_id)
            .order_by(ItemFrame.session, ItemFrame.idx)
        ).all()

        frames_dir = settings.items_dir / item_id / "frames"
        paths: list[Path] = []
        poses: dict[str, dict] = {}
        for f in frames:
            p = frames_dir / f.filename
            if p.is_file():
                paths.append(p)
                if f.pose_json:
                    poses[f.filename] = f.pose_json
        return item.is_sensitive, item.retake_count, paths, poses


def process_one_job(client: httpx.Client, worker_id: str) -> bool:
    resp = client.post("/api/worker/jobs/next", json={"worker_id": worker_id})
    if resp.status_code == 204:
        return False
    resp.raise_for_status()
    job = resp.json()
    job_id = job["job_id"]
    item_id = job["item_id"]
    job_type = job.get("type", "process")

    settings = get_settings()
    work_dir = settings.DATA_DIR / "logs" / f"work_{item_id}"
    out_dir = settings.items_dir / item_id

    def _cb(step: str, pct: int) -> None:
        try:
            client.post(
                f"/api/worker/jobs/{job_id}/progress",
                json={"step": step, "progress": pct},
            )
        except Exception:
            pass

    try:
        is_sensitive, retake_count, paths, poses = _collect_item_inputs(item_id)
        if job_type == "publish_photo":
            _cb("photo_spin", 55)
            masks: dict[str, np.ndarray] = {}
            for p in paths[:36]:
                _, m = segment_image(p)
                masks[p.name] = m
            angles = {
                fn: (float(p["az"]), float(p.get("el", 15.0)))
                for fn, p in poses.items()
                if "az" in p
            }
            res = _fallback_photo_mode(
                paths,
                out_dir,
                masks,
                angles or None,
                time.perf_counter(),
                len(paths),
                min(len(paths), 36),
                0,
                "管理員核定以 360° 實拍照片上架",
            )
        else:
            res = reconstruct_item(
                input_images=paths,
                work_dir=work_dir,
                out_dir=out_dir,
                is_sensitive=is_sensitive,
                frame_poses=poses,
                retake_count=retake_count,
                progress_cb=_cb,
            )
        updates: dict = {
            "status": res.status,
            "render_mode": res.render_mode,
            "quality_score": res.quality_score,
            "dims_cm": res.dims_cm,
            "retake_guides": res.retake_guides,
            "metrics_json": res.metrics_json,
        }
        embeddings_payload: list[dict] = []
        if res.status in {"available", "needs_retake"} and paths:
            _cb("features_ai", 97)
            feat = extract_item_features(paths, is_sensitive_hint=is_sensitive)
            for fk in (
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
            ):
                if fk in feat:
                    updates[fk] = feat[fk]

            idxs = np.linspace(0, len(paths) - 1, min(8, len(paths)), dtype=int)
            crops: list[Image.Image] = []
            for i in idxs:
                p = paths[int(i)]
                rgb, m = segment_image(p)
                if updates.get("is_sensitive"):
                    rgb = blur_sensitive_image(rgb, m)
                crops.append(_crop_foreground_on_neutral(rgb, m, size=224))
            vecs = get_embedder().encode_images(crops)
            for vi, v in enumerate(vecs):
                embeddings_payload.append({"kind": f"view_{vi}", "vec": v.tolist()})
            mean_v = vecs.mean(axis=0)
            mean_v /= float(np.linalg.norm(mean_v)) + 1e-8
            embeddings_payload.append({"kind": "mean", "vec": mean_v.tolist()})

        client.post(
            f"/api/worker/jobs/{job_id}/result",
            json={
                "status": "done",
                "item_updates": updates,
                "embeddings": embeddings_payload,
            },
        ).raise_for_status()
    except Exception as exc:
        client.post(
            f"/api/worker/jobs/{job_id}/result",
            json={
                "status": "failed",
                "error": str(exc),
                "item_updates": {"status": "needs_retake"},
            },
        )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="拾光 Lost&Found 3D 重建 Worker")
    parser.add_argument("--once", action="store_true", help="處理完目前排隊工作後結束")
    parser.add_argument("--worker-id", default="worker-local")
    parser.add_argument("--poll-sec", type=float, default=3.0)
    args = parser.parse_args()

    settings = get_settings()
    base_url = settings.LAN_URL or f"https://127.0.0.1:{settings.PORT}"
    headers = {"X-Worker-Token": settings.WORKER_TOKEN}

    with httpx.Client(base_url=base_url, headers=headers, verify=False, timeout=30.0) as client:
        while True:
            did_work = process_one_job(client, args.worker_id)
            if args.once:
                break
            if not did_work:
                time.sleep(args.poll_sec)


if __name__ == "__main__":
    main()
