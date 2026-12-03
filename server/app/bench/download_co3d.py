from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
import shutil
from urllib.request import urlretrieve
import zipfile

DEFAULT_TEXTURED = [
    "backpack",
    "handbag",
    "baseballglove",
    "keyboard",
    "hairdryer",
    "frisbee",
    "toybus",
    "toyplane",
    "sandwich",
    "pizza",
]
DEFAULT_TRANSPARENT = ["bottle", "wineglass", "umbrella"]
STRESS_ITEMS = ["bicycle"]
FALLBACK_TEXTURED = ["cellphone", "banana", "couch"]


def download_category(cat: str, out_root: Path, cache_dir: Path) -> Path:
    """從 CO3Dv2 singlesequence 下載並『僅解壓單一完整序列的 images/*.jpg』，嚴禁讀取資料集自帶 mask/depth/pose。"""
    cat_dir = out_root / cat
    existing = sorted(cat_dir.glob("*.jpg"))
    if len(existing) >= 40:
        return cat_dir

    cache_dir.mkdir(parents=True, exist_ok=True)
    zip_path = cache_dir / f"{cat}_001_singlesequence.zip"
    if not zip_path.exists():
        url = f"https://dl.fbaipublicfiles.com/co3dv2_231130/{cat}_001_singlesequence.zip"
        print(f"[download] {cat}: {url}")
        urlretrieve(url, zip_path)

    by_seq: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.replace("\\", "/").split("/")
            # Expected: <cat>/<seq_id>/images/<frame>.jpg
            if len(parts) >= 4 and parts[-2] == "images" and parts[-1].lower().endswith(".jpg"):
                seq_key = "/".join(parts[:-2])
                by_seq[seq_key].append(info)

        if not by_seq:
            raise RuntimeError(f"CO3Dv2 {cat} zip 中找不到 images/*.jpg")

        # Pick first sequence with >= 60 frames, or largest sequence
        chosen_seq = None
        for seq_key, items in sorted(by_seq.items()):
            if len(items) >= 60:
                chosen_seq = seq_key
                break
        if chosen_seq is None:
            chosen_seq = max(by_seq.keys(), key=lambda k: len(by_seq[k]))

        chosen_items = sorted(by_seq[chosen_seq], key=lambda i: i.filename)
        if cat_dir.exists():
            shutil.rmtree(cat_dir)
        cat_dir.mkdir(parents=True, exist_ok=True)

        for idx, info in enumerate(chosen_items):
            dst = cat_dir / f"A_{idx:04d}.jpg"
            with zf.open(info, "r") as src, dst.open("wb") as out_f:
                shutil.copyfileobj(src, out_f)

    print(f"[extracted] {cat}: seq={chosen_seq}, frames={len(chosen_items)} -> {cat_dir}")
    return cat_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="下載 CO3Dv2 大眾手機單序列原始照片")
    parser.add_argument("--out", default=r"C:\lostfound-data\bench")
    parser.add_argument(
        "--categories",
        default=",".join(DEFAULT_TEXTURED + DEFAULT_TRANSPARENT),
    )
    args = parser.parse_args()

    out_root = Path(args.out)
    cache_dir = out_root / "_zips"
    cats = [c.strip() for c in args.categories.split(",") if c.strip()]
    for c in cats:
        download_category(c, out_root, cache_dir)


if __name__ == "__main__":
    main()
