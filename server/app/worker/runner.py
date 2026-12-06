from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import httpx
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Item, ItemFrame
from app.worker.photo import process_photo_item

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
        if not paths:
            img_exts = {".jpg", ".jpeg", ".png", ".webp"}
            slug = item_id.removeprefix("sample-")
            for cand_dir in (
                settings.DATA_DIR / "sample_photos" / slug,
                settings.DATA_DIR / "sample_photos" / item_id,
            ):
                if cand_dir.is_dir():
                    paths = sorted(p for p in cand_dir.iterdir() if p.is_file() and p.suffix.lower() in img_exts)[:4]
                    if paths:
                        break
            if not paths:
                item_dir = settings.items_dir / item_id
                if item_dir.is_dir():
                    paths = sorted(item_dir.glob("photo_00*.png"))[:4]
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
        if job_type not in {"photo", "publish_photo", "process"}:
            raise ValueError(f"不支援的工作類型：{job_type}")
        is_sensitive, _, paths, _ = _collect_item_inputs(item_id)
        _cb("photo_processing", 35)
        photo_result = process_photo_item(paths, out_dir, is_sensitive)
        _cb("photo_ready", 95)

        client.post(
            f"/api/worker/jobs/{job_id}/result",
            json={
                "status": "done",
                "item_updates": photo_result.updates,
                "embeddings": photo_result.embeddings,
            },
        ).raise_for_status()
    except Exception as exc:
        client.post(
            f"/api/worker/jobs/{job_id}/result",
            json={
                "status": "failed",
                "error": str(exc),
                "item_updates": {"status": "failed"},
            },
        )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="拾光 Lost&Found 照片處理 Worker")
    parser.add_argument("--once", action="store_true", help="處理完目前排隊工作後結束")
    parser.add_argument("--worker-id", default="worker-local")
    parser.add_argument("--poll-sec", type=float, default=3.0)
    args = parser.parse_args()

    settings = get_settings()
    base_url = settings.LAN_URL or f"https://127.0.0.1:{settings.PORT}"
    headers = {"X-Worker-Token": settings.WORKER_TOKEN}

    with httpx.Client(base_url=base_url, headers=headers, verify=False, timeout=30.0) as client:
        while True:
            try:
                did_work = process_one_job(client, args.worker_id)
            except httpx.RequestError as exc:
                if args.once:
                    raise
                print(f"[worker] waiting for server ({exc}); retrying in {args.poll_sec}s...")
                time.sleep(args.poll_sec)
                continue
            if args.once:
                break
            if not did_work:
                time.sleep(args.poll_sec)


if __name__ == "__main__":
    main()
