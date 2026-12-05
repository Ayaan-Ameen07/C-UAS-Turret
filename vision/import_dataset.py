"""Import a public drone dataset into the pipeline as standalone "clips".

Source: Seraphim Drone Detection Dataset (Hugging Face), single-class YOLO
format, CC BY 4.0. https://huggingface.co/datasets/lgrzybowski/seraphim-drone-detection-dataset

Why this exists:
  Our own pipeline turns VIDEO clips into frames. A public dataset is already
  STILL IMAGES with YOLO labels, so there is no video to extract. This script
  downloads one or more zip batches, SUBSAMPLES a chosen number of images, and
  lands them into data/frames + data/labels.

Data hygiene — train and test come from DIFFERENT batches:
  The Seraphim set is curated from 23 open-source datasets, so NEAR-DUPLICATE
  images can exist. If a duplicate landed in both train and test, the test score
  would be a lie. To reduce that risk we pull TRAIN+VAL images from the dataset's
  `train/` batches and TEST images from the separate `test/` batch, and we tag
  each image's clip id with its origin:
    - train/val images -> clip id `seraphim-tr-NNNNNN`
    - test images       -> clip id `seraphim-te-NNNNNN`
  split.py (run with --respect-source) then keeps `-te-` clips in test and
  splits only the `-tr-` clips into train/val. Cross-batch duplication can't be
  fully ruled out on a curated public set, so this is a reduction, not a
  guarantee — the honest test set is still our own Arducam hangar footage.

This is a STEPPING STONE, not the shipped model.

  python import_dataset.py                                  # 4000 train, 400 test
  python import_dataset.py --n-train 2000 --n-test 300 --seed 7
"""
from __future__ import annotations

import argparse
import csv
import random
import shutil
import tempfile
import zipfile
from pathlib import Path

from src.vision.config import load_config

REPO_ID = "lgrzybowski/seraphim-drone-detection-dataset"
# The train split publishes 4 image batches (~7.8 GB) but only ONE label batch
# (train/labels/batch_001.zip). We keep only image/label PAIRS, so by default we
# pull just train image batch_001 — it's the batch the labels are known to cover,
# it's ~2 GB, and it holds far more than a few thousand images. Pulling batches
# 2-4 risks downloading GBs of images whose labels aren't published. Use
# --train-batches N to try more batches if a future label batch appears.
ALL_TRAIN_IMG_ZIPS = [f"train/images/batch_{i:03d}.zip" for i in range(1, 5)]
TRAIN_LBL_ZIP = "train/labels/batch_001.zip"
TEST_IMG_ZIP = "test/images/batch_001.zip"
TEST_LBL_ZIP = "test/labels/batch_001.zip"
LICENSE = "CC BY 4.0"
PREFIX = "seraphim"


def _extract_zip(zip_path: Path, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest)


def _download_zips(repo_files: list[str], tmp: Path) -> Path:
    """Download + extract one or more repo zips into a single folder. Returns it."""
    from huggingface_hub import hf_hub_download

    dest = tmp / "ex"
    dest.mkdir(parents=True, exist_ok=True)
    for rf in repo_files:
        print(f"  downloading {rf} ...")
        local = hf_hub_download(REPO_ID, rf, repo_type="dataset", local_dir=tmp)
        _extract_zip(Path(local), dest)
    return dest


def _index_labels(lbl_dir: Path) -> dict[str, Path]:
    """Map label stem -> label path, regardless of nested extract layout."""
    return {p.stem: p for p in lbl_dir.rglob("*.txt")}


def _pick_paired(img_dir: Path, lbl_dir: Path, n: int, rng: random.Random) -> list[tuple[Path, Path]]:
    """Return up to n (image, label) pairs, randomly chosen and reproducible."""
    all_imgs = sorted(img_dir.rglob("*.jpg"))
    labels = _index_labels(lbl_dir)
    paired = [(im, labels[im.stem]) for im in all_imgs if im.stem in labels]
    print(f"  {len(all_imgs)} images, {len(labels)} labels, {len(paired)} matched pairs.")
    rng.shuffle(paired)
    if n > len(paired):
        print(f"  NOTE: asked for {n} but only {len(paired)} pairs available; using all.")
    return paired[:n]


def _copy_group(pairs, tag: str, frames_dir: Path, labels_dir: Path) -> list[tuple]:
    """Copy pairs into frames/labels with a source-tagged clip id. One frame per clip."""
    rows = []
    for i, (src_img, src_lbl) in enumerate(pairs):
        clip_id = f"{PREFIX}-{tag}-{i:06d}"
        name = f"{clip_id}_000000"
        shutil.copy2(src_img, frames_dir / f"{name}.jpg")
        shutil.copy2(src_lbl, labels_dir / f"{name}.txt")
        rows.append((clip_id, f"{name}.jpg", src_img.name, tag))
    return rows


def _clear_existing(frames_dir: Path, labels_dir: Path) -> None:
    """Remove prior seraphim-* imports so a re-run doesn't mix old and new sets."""
    n = 0
    for d, pat in ((frames_dir, f"{PREFIX}-*.jpg"), (labels_dir, f"{PREFIX}-*.txt")):
        for f in d.glob(pat):
            f.unlink()
            n += 1
    if n:
        print(f"Cleared {n} existing seraphim-* file(s) before re-import.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config")
    p.add_argument("--n-train", type=int, default=4000,
                   help="train+val images to import from the train/ batches")
    p.add_argument("--n-test", type=int, default=400,
                   help="test images to import from the separate test/ batch")
    p.add_argument("--seed", type=int, default=42, help="subsample seed (reproducible)")
    p.add_argument("--train-batches", type=int, default=1, choices=range(1, 5),
                   help="how many train/ image batches to download (default 1; "
                        "only batch_001 has published labels, so more batches "
                        "mostly add unpaired images = wasted download)")
    args = p.parse_args(argv)

    cfg = load_config(args.config)
    frames_dir: Path = cfg["paths"]["frames"]
    labels_dir: Path = cfg["paths"]["labels"]
    frames_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    _clear_existing(frames_dir, labels_dir)
    rng = random.Random(args.seed)

    all_rows: list[tuple] = []

    # TRAIN+VAL source: the train/ batches (pull enough batches to cover n-train).
    train_img_zips = ALL_TRAIN_IMG_ZIPS[: args.train_batches]
    with tempfile.TemporaryDirectory(prefix="seraphim_tr_") as td:
        tmp = Path(td)
        print(f"TRAIN source: {len(train_img_zips)} image batch(es) from train/")
        img_dir = _download_zips(train_img_zips, tmp)
        lbl_dir = _download_zips([TRAIN_LBL_ZIP], tmp)
        pairs = _pick_paired(img_dir, lbl_dir, args.n_train, rng)
        print(f"Importing {len(pairs)} TRAIN/VAL images (tag 'tr') ...")
        all_rows += _copy_group(pairs, "tr", frames_dir, labels_dir)

    # TEST source: the separate test/ batch (held out from a different batch).
    with tempfile.TemporaryDirectory(prefix="seraphim_te_") as td:
        tmp = Path(td)
        print("TEST source: test/ batch (separate from train)")
        img_dir = _download_zips([TEST_IMG_ZIP], tmp)
        lbl_dir = _download_zips([TEST_LBL_ZIP], tmp)
        pairs = _pick_paired(img_dir, lbl_dir, args.n_test, rng)
        print(f"Importing {len(pairs)} TEST images (tag 'te') ...")
        all_rows += _copy_group(pairs, "te", frames_dir, labels_dir)

    # Log provenance to clips.csv so the import is traceable.
    log_path: Path = cfg["paths"]["clip_log"]
    header = ["clip_id", "filename", "date", "drone", "lighting",
              "distance", "background", "notes"]
    exists = log_path.exists() and log_path.stat().st_size > 0
    with open(log_path, "a", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(header)
        for clip_id, filename, src_name, tag in all_rows:
            split_hint = "test(held-out batch)" if tag == "te" else "train/val"
            w.writerow([clip_id, filename, "imported", "public:seraphim",
                        "", "", split_hint, f"src={src_name} license={LICENSE}"])

    # Attribution NOTICE (CC BY 4.0 requires crediting the source).
    notice = frames_dir.parent / "IMPORTED_DATA_NOTICE.md"
    notice.write_text(
        "# Imported data attribution\n\n"
        f"Some frames under data/frames/ named `{PREFIX}-*` are from the\n"
        f"Seraphim Drone Detection Dataset by Lukasz Grzybowski (Seraphim\n"
        f"Defence Systems), {LICENSE}.\n"
        f"Source: https://huggingface.co/datasets/{REPO_ID}\n\n"
        "Hygiene: `-tr-` clips come from the dataset's train/ batches, `-te-`\n"
        "clips from the separate test/ batch, to reduce train/test duplication.\n"
        "These are a STEPPING STONE for proving the pipeline. The shipped model\n"
        "must be trained on our own Arducam footage (project requirement).\n"
    )

    n_tr = sum(1 for r in all_rows if r[3] == "tr")
    n_te = sum(1 for r in all_rows if r[3] == "te")
    print(f"\nDone. Imported {n_tr} train/val + {n_te} test image/label pairs "
          f"into {frames_dir}")
    print(f"Provenance logged to {log_path}")
    print(f"Attribution written to {notice}")
    print("\nNext: python -m src.vision.split --respect-source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
