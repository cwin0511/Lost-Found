from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import time

import cv2
import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)


@dataclass
class FrameInfo:
    src_path: Path
    out_path: Path
    session: str
    sharpness: float
    brightness: float
    width: int
    height: int


_SESSION_PREFIX_RE = re.compile(r"^([A-Za-z0-9-]+?)_\d+")


def _infer_session(path: Path) -> str:
    m = _SESSION_PREFIX_RE.match(path.stem)
    if m:
        return m.group(1)
    return "A"


def normalize_and_select_frames(
    input_images: list[Path],
    output_dir: Path,
    max_edge: int = 1600,
    target_per_session: int = 72,
    session_override: str | None = None,
) -> list[FrameInfo]:
    """正規化消費級手機照片（EXIF 轉正、等比例縮放至長邊 <= max_edge）並依清晰度智慧抽幀。"""
    started = time.perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    if not input_images:
        return []

    by_session: dict[str, list[Path]] = {}
    for p in sorted(input_images):
        sess = session_override or _infer_session(p)
        by_session.setdefault(sess, []).append(p)

    selected_records: list[tuple[str, Path, float, float]] = []
    for sess, paths in sorted(by_session.items()):
        scored: list[tuple[Path, float, float]] = []
        for p in paths:
            try:
                with Image.open(p) as im:
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    arr = np.asarray(im)
            except Exception:
                continue
            h, w = arr.shape[:2]
            scale = min(1.0, 800.0 / max(h, w))
            if scale < 1.0:
                small = cv2.resize(
                    arr,
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            else:
                small = arr
            gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            brightness = float(gray.mean())
            scored.append((p, sharpness, brightness))

        if not scored:
            continue

        non_blank = [
            s
            for s in scored
            if 8.0 <= s[2] <= 250.0 and s[1] >= 1.0
        ]
        if not non_blank:
            continue

        med_sharp = float(np.median([s[1] for s in non_blank]))
        clean = [
            s
            for s in non_blank
            if s[1] >= med_sharp * 0.15 and 12.0 <= s[2] <= 248.0
        ]
        if len(clean) < max(8, len(non_blank) // 2):
            clean = non_blank

        if len(clean) > 80:
            k = min(target_per_session, len(clean))
            edges = np.linspace(0, len(clean), k + 1, dtype=int)
            picked: list[tuple[Path, float, float]] = []
            for bi in range(k):
                bucket = clean[edges[bi] : edges[bi + 1]]
                if not bucket:
                    continue
                best = max(bucket, key=lambda x: (x[1], -abs(x[2] - 128.0)))
                picked.append(best)
        else:
            picked = clean

        for p, sharp, bright in picked:
            selected_records.append((sess, p, sharp, bright))

    scoring_ms = (time.perf_counter() - started) * 1000
    write_started = time.perf_counter()
    results: list[FrameInfo] = []
    for idx, (sess, src_path, sharp, bright) in enumerate(selected_records):
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            if max(w, h) > max_edge:
                scale = max_edge / float(max(w, h))
                nw = max(1, int(round(w * scale)))
                nh = max(1, int(round(h * scale)))
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                w, h = nw, nh
            out_name = f"{sess}_{idx:04d}.jpg"
            out_path = output_dir / out_name
            im.save(out_path, format="JPEG", quality=95)
        results.append(
            FrameInfo(
                src_path=src_path,
                out_path=out_path,
                session=sess,
                sharpness=sharp,
                brightness=bright,
                width=w,
                height=h,
            )
        )
    write_ms = (time.perf_counter() - write_started) * 1000
    logger.info(
        "Frame preprocessing timing input=%d selected=%d decode_score_ms=%.2f output_ms=%.2f total_ms=%.2f",
        len(input_images),
        len(results),
        scoring_ms,
        write_ms,
        (time.perf_counter() - started) * 1000,
    )
    return results
