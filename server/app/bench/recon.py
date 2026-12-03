from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import shutil

import numpy as np
from PIL import Image, ImageOps

from app.bench.download_co3d import DEFAULT_TEXTURED, DEFAULT_TRANSPARENT, STRESS_ITEMS
from app.worker.recon import ReconResult, reconstruct_item


def _write_reports(rows: list[dict], report_dir: Path, report_name: str = "recon_benchmark") -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    csv_path = report_dir / f"{report_name}.csv"
    fieldnames = [
        "category",
        "group",
        "status",
        "render_mode",
        "quality_score",
        "mean_iou",
        "mean_ssim",
        "mean_rgb_acc",
        "elapsed_sec",
        "n_input",
        "n_selected",
        "n_registered",
        "n_holdout",
        "glb_size_mb",
        "retake_guides_count",
        "note",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    md_lines = [
        "# 拾光 Lost&Found — M2 大眾手機通用資料集（CO3Dv2）3D 重建基準報告",
        "",
        "| 類別 | 分組 | 狀態 | 模式 | 綜合分數 | IoU | SSIM | RGB準確率 | 耗時(s) | 註冊/精選 | GLB(MB) | 備註 |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---|",
    ]
    for r in rows:
        reg_str = f"{r['n_registered']}/{r['n_selected']}" if r["n_selected"] != "" else "-"
        md_lines.append(
            f"| {r['category']} | {r['group']} | {r['status']} | {r['render_mode']} | "
            f"{r['quality_score']} | {r['mean_iou']} | {r['mean_ssim']} | {r.get('mean_rgb_acc', '')} | {r['elapsed_sec']} | "
            f"{reg_str} | {r['glb_size_mb']} | {r['note']} |"
        )

    textured_rows = [r for r in rows if r["group"] == "textured"]
    passed_textured = [
        r
        for r in textured_rows
        if r["status"] == "available" and r["render_mode"] == "mesh"
    ]
    md_lines.extend(
        [
            "",
            f"- 有紋理物品達標數（校準門檻：`IoU >= 0.90` 且 `綜合分數 >= 0.75`）：**{len(passed_textured)} / {len(textured_rows)}**",
        ]
    )
    (report_dir / f"{report_name}.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")


def _prepare_fastsim_inputs(imgs: list[Path], input_dir: Path, n_frames: int) -> list[Path]:
    non_blank: list[Path] = []
    for p in imgs:
        try:
            with Image.open(p) as im:
                gray_mean = float(np.asarray(im.convert("L")).mean())
                if 8.0 <= gray_mean <= 250.0:
                    non_blank.append(p)
        except Exception:
            continue
    if not non_blank:
        non_blank = imgs

    k = min(n_frames, len(non_blank))
    idxs = np.linspace(0, len(non_blank) - 1, k, dtype=int)
    shutil.rmtree(input_dir, ignore_errors=True)
    input_dir.mkdir(parents=True, exist_ok=True)

    prepared: list[Path] = []
    for out_i, src_i in enumerate(idxs):
        src = non_blank[int(src_i)]
        dst = input_dir / f"A_{out_i:03d}.jpg"
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            if max(w, h) > 1920:
                scale = 1920.0 / float(max(w, h))
                im = im.resize(
                    (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                    Image.Resampling.LANCZOS,
                )
            im.save(dst, format="JPEG", quality=92)
        prepared.append(dst)
    return prepared


def run_benchmark(
    dataset_dir: Path,
    items: list[str] | None = None,
    fast_sim: int = 0,
    report_name: str = "recon_benchmark",
) -> list[dict]:
    if items is None:
        items = DEFAULT_TEXTURED + DEFAULT_TRANSPARENT + STRESS_ITEMS

    out_root = dataset_dir / "_outputs"
    report_dir = dataset_dir / "report"
    out_root.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    for cat in items:
        img_dir = dataset_dir / cat
        imgs = sorted(img_dir.glob("*.jpg"))
        if not imgs:
            print(f"[skip] {cat}: 找不到照片於 {img_dir}")
            continue
        if cat in DEFAULT_TRANSPARENT:
            group = "transparent"
        elif cat in STRESS_ITEMS:
            group = "stress_spoked"
        else:
            group = "textured"

        if fast_sim > 0:
            base_dir = out_root / f"fastsim_{cat}"
            imgs = _prepare_fastsim_inputs(imgs, base_dir / "input", fast_sim)
            work_dir = base_dir / "work"
            out_dir = base_dir / "out"
        else:
            work_dir = out_root / cat / "work"
            out_dir = out_root / cat / "out"

        print(f"\n=== [{group}] {cat} ({len(imgs)} input frames, fast_sim={fast_sim}) ===")
        try:
            res: ReconResult = reconstruct_item(
                input_images=imgs,
                work_dir=work_dir,
                out_dir=out_dir,
                is_sensitive=False,
                session_override="A",
            )
            row = {
                "category": cat,
                "group": group,
                "status": res.status,
                "render_mode": res.render_mode,
                "quality_score": res.quality_score if res.quality_score is not None else "",
                "mean_iou": res.mean_iou if res.mean_iou is not None else "",
                "mean_ssim": res.mean_ssim if res.mean_ssim is not None else "",
                "mean_rgb_acc": res.metrics_json.get("mean_rgb_acc", ""),
                "elapsed_sec": res.elapsed_sec,
                "n_input": res.n_input_frames,
                "n_selected": res.n_selected_frames,
                "n_registered": res.n_registered,
                "n_holdout": res.n_holdout,
                "glb_size_mb": res.glb_size_mb if res.glb_size_mb is not None else "",
                "retake_guides_count": len(res.retake_guides),
                "note": res.reason or (res.retake_guides[0]["hint"] if res.retake_guides else "OK"),
            }
        except Exception as exc:
            row = {
                "category": cat,
                "group": group,
                "status": "error",
                "render_mode": "none",
                "quality_score": "",
                "mean_iou": "",
                "mean_ssim": "",
                "mean_rgb_acc": "",
                "elapsed_sec": "",
                "n_input": len(imgs),
                "n_selected": "",
                "n_registered": "",
                "n_holdout": "",
                "glb_size_mb": "",
                "retake_guides_count": 0,
                "note": f"ERROR: {exc}",
            }
        print(
            f"-> {cat}: status={row['status']} mode={row['render_mode']} "
            f"score={row['quality_score']} iou={row['mean_iou']} ssim={row['mean_ssim']} "
            f"time={row['elapsed_sec']}s glb={row['glb_size_mb']}MB | {row['note']}"
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "bench_row.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
        rows.append(row)

    if fast_sim > 0:
        _write_reports(rows, report_dir, report_name=report_name)
        return rows

    # Merge any existing bench_row.json in canonical 14-item order, refreshing group labels cleanly
    merged: list[dict] = []
    for cat in DEFAULT_TEXTURED + DEFAULT_TRANSPARENT + STRESS_ITEMS:
        rj = out_root / cat / "out" / "bench_row.json"
        if rj.is_file():
            entry = json.loads(rj.read_text(encoding="utf-8"))
            if cat in DEFAULT_TRANSPARENT:
                entry["group"] = "transparent"
            elif cat in STRESS_ITEMS:
                entry["group"] = "stress_spoked"
            else:
                entry["group"] = "textured"
            merged.append(entry)
    _write_reports(merged if merged else rows, report_dir, report_name=report_name)
    return rows


def run_missing_sector_test(dataset_dir: Path, category: str = "backpack") -> ReconResult:
    """人為僅保留前 45 張局部圓弧（~120°）模擬漏拍背面，實證系統回傳 needs_retake 並明確提示「缺少此角度照片」。"""
    imgs = sorted((dataset_dir / category).glob("*.jpg"))
    subset = imgs[:45]
    work_dir = dataset_dir / "_outputs" / f"{category}_missing_sector" / "work"
    out_dir = dataset_dir / "_outputs" / f"{category}_missing_sector" / "out"
    res = reconstruct_item(
        input_images=subset,
        work_dir=work_dir,
        out_dir=out_dir,
        is_sensitive=False,
        session_override="A",
    )
    print("\n=== Missing-Sector Retake Guide Test ===")
    print(f"category={category} kept={len(subset)}/{len(imgs)} status={res.status} score={res.quality_score}")
    for g in res.retake_guides:
        print("  GUIDE:", g)
    return res


def main() -> None:
    parser = argparse.ArgumentParser(description="執行 M2 3D 重建基準測試")
    parser.add_argument("--dataset", default=r"C:\lostfound-data\bench")
    parser.add_argument("--items", default="", help="逗號分隔類別名稱，留空則跑全部 12 類")
    parser.add_argument("--missing-sector-test", action="store_true")
    parser.add_argument("--fast-sim", type=int, default=0, help="模擬快掃取樣張數（長邊 <=1920）")
    parser.add_argument("--report-name", default="recon_benchmark", help="輸出報告檔名前綴")
    args = parser.parse_args()

    ds = Path(args.dataset)
    if args.missing_sector_test:
        run_missing_sector_test(ds, "backpack")
        return

    items = [x.strip() for x in args.items.split(",") if x.strip()] or None
    run_benchmark(ds, items, fast_sim=args.fast_sim, report_name=args.report_name)


if __name__ == "__main__":
    main()
