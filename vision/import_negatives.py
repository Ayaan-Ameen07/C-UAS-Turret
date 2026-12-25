"""Import HARD NEGATIVES: sky images with NO drone (birds, insects, planes, helis, empty sky).

Why: a detector that has only ever seen images WITH a drone learns "something in
the sky = drone". Images labeled "no drone here" (an empty YOLO label file)
teach it what NOT to fire at. For a laser turret, false lock-ons are the costly
error, so these matter.

Source: DARA096/drone-detection-dataset (Hugging Face), MIT license.
  https://huggingface.co/datasets/DARA096/drone-detection-dataset
  Its frames/no_drone_frames/ folder holds frames sampled from ground-to-sky
  videos of birds, insects, airplanes, helicopters and empty sky.

Data hygiene — one VIDEO = one clip:
  Frames from the same video are near-duplicates. Each source video becomes its
  own clip id (`neg-<category>-<video>`), so split.py keeps a whole video in ONE
  split (train, val, or test). We also sample frames spread evenly across each
  video and cap frames per video, so no single video dominates.

Labels: every negative gets an EMPTY .txt label = "no objects in this image".

  python import_negatives.py                  # ~1000 negatives, seed 42
  python import_negatives.py --n 2000 --per-video 40
  python import_negatives.py --categories birds_only airplanes
"""
from __future__ import annotations

import argparse
import csv
import random
import shutil
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.vision.config import load_config

REPO_ID = "DARA096/drone-detection-dataset"
ROOT = "frames/no_drone_frames/"
LICENSE = "MIT"
PREFIX = "neg"
CATEGORIES = ["birds_only", "birds_and_insects", "insects_only",
              "airplanes", "helicopters", "no_birds_and_insects"]


def _list_negative_videos(categories: list[str]) -> dict[tuple[str, str], list[str]]:
    """Map (category, video_folder) -> sorted list of RGB frame paths in the repo."""
    from huggingface_hub import HfApi

    files = HfApi().list_repo_files(REPO_ID, repo_type="dataset")
    videos: dict[tuple[str, str], list[str]] = defaultdict(list)
    for f in files:
        if not f.startswith(ROOT) or not f.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        if "/thermal/" in f:          # RGB only: our Arducam is an RGB camera
            continue
        rest = f[len(ROOT):].split("/")   # [category, ..., video_folder, frame.jpg]
        if len(rest) < 3 or rest[0] not in categories:
            continue
        video = "-".join(rest[1:-1])      # e.g. "rgb-10_frames" or "12_frames"
        videos[(rest[0], video)].append(f)
    for k in videos:
        videos[k].sort()
    return videos


def _spread(frames: list[str], k: int) -> list[str]:
    """Pick k frames spread evenly through a video (adjacent frames are near-duplicates)."""
    if k >= len(frames):
        return list(frames)
    step = len(frames) / k
    return [frames[int(i * step)] for i in range(k)]


def _plan(videos, n_total: int, per_video: int, categories: list[str],
          rng: random.Random) -> list[tuple[str, str, str]]:
    """Choose frames: an equal quota per category, spread over that category's videos.

    Returns a list of (category, video, repo_path).
    """
    by_cat: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for (cat, vid), frames in videos.items():
        by_cat[cat].append((vid, frames))

    present = [c for c in categories if c in by_cat]
    quota = max(1, n_total // max(1, len(present)))
    chosen: list[tuple[str, str, str]] = []
    for cat in present:
        vids = by_cat[cat]
        rng.shuffle(vids)
        # Spread the category quota evenly across its videos, capped per video.
        per = max(1, min(per_video, -(-quota // len(vids))))  # ceil division
        picked: list[tuple[str, str, str]] = []
        for vid, frames in vids:
            for f in _spread(frames, per):
                picked.append((cat, vid, f))
        rng.shuffle(picked)
        chosen += picked[:quota]
    return chosen


def _clear_existing(frames_dir: Path, labels_dir: Path) -> None:
    n = 0
    for d, pat in ((frames_dir, f"{PREFIX}-*.jpg"), (labels_dir, f"{PREFIX}-*.txt")):
        for f in d.glob(pat):
            f.unlink()
            n += 1
    if n:
        print(f"Cleared {n} existing {PREFIX}-* file(s) before re-import.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config")
    p.add_argument("--n", type=int, default=1000, help="total negatives to import")
    p.add_argument("--per-video", type=int, default=40,
                   help="max frames taken from any one video")
    p.add_argument("--categories", nargs="+", default=CATEGORIES, choices=CATEGORIES)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=16, help="parallel downloads")
    args = p.parse_args(argv)

    from huggingface_hub import hf_hub_download

    cfg = load_config(args.config)
    frames_dir: Path = cfg["paths"]["frames"]
    labels_dir: Path = cfg["paths"]["labels"]
    frames_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)
    _clear_existing(frames_dir, labels_dir)

    print(f"Listing negative videos in {REPO_ID} ...")
    videos = _list_negative_videos(args.categories)
    if not videos:
        print("No negative frames found (repo layout may have changed).")
        return 1
    per_cat = defaultdict(int)
    for (cat, _vid) in videos:
        per_cat[cat] += 1
    for cat in args.categories:
        print(f"  {cat:22} {per_cat.get(cat, 0):>3} videos")

    rng = random.Random(args.seed)
    plan = _plan(videos, args.n, args.per_video, args.categories, rng)
    print(f"Downloading {len(plan)} negative frames ({args.workers} parallel) ...")

    # Name each frame <clip>_<index> so split.py's clip_id_of() recovers the video.
    jobs = []
    counters: dict[str, int] = defaultdict(int)
    for cat, vid, repo_path in plan:
        clip_id = f"{PREFIX}-{cat}-{vid}"
        idx = counters[clip_id]
        counters[clip_id] += 1
        jobs.append((clip_id, f"{clip_id}_{idx:06d}", repo_path))

    cache = cfg["_vision_root"] / ".hf_negatives_cache"

    def fetch(job):
        clip_id, name, repo_path = job
        local = hf_hub_download(REPO_ID, repo_path, repo_type="dataset", local_dir=cache)
        ext = Path(repo_path).suffix.lower()
        shutil.copy2(local, frames_dir / f"{name}{ext if ext == '.jpg' else '.jpg'}")
        (labels_dir / f"{name}.txt").write_text("")   # EMPTY label = no drone
        return job

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for _ in ex.map(fetch, jobs):
            done += 1
            if done % 200 == 0:
                print(f"  {done}/{len(jobs)}")
    shutil.rmtree(cache, ignore_errors=True)

    # Provenance -> clips.csv (one row per frame, like the Seraphim importer).
    log_path: Path = cfg["paths"]["clip_log"]
    header = ["clip_id", "filename", "date", "drone", "lighting",
              "distance", "background", "notes"]
    exists = log_path.exists() and log_path.stat().st_size > 0
    with open(log_path, "a", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(header)
        for clip_id, name, repo_path in jobs:
            w.writerow([clip_id, f"{name}.jpg", "imported", "none (hard negative)",
                        "", "", "", f"src={repo_path} license={LICENSE}"])

    notice = frames_dir.parent / "IMPORTED_NEGATIVES_NOTICE.md"
    notice.write_text(
        "# Imported hard-negative attribution\n\n"
        f"Frames under data/frames/ named `{PREFIX}-*` are from the\n"
        f"DARA096 Drone Detection Dataset ({LICENSE} license), folder\n"
        f"`{ROOT}` (birds, insects, airplanes, helicopters, empty sky).\n"
        f"Source: https://huggingface.co/datasets/{REPO_ID}\n"
        "Each has an EMPTY label (no drone) so the detector learns what NOT to fire at.\n"
    )

    n_clips = len(counters)
    print(f"\nDone. Imported {len(jobs)} negatives from {n_clips} videos "
          f"(each video = one clip) into {frames_dir}")
    print("Next: python -m src.vision.split --respect-source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
