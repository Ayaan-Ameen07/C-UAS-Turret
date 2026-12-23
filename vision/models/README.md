# Trained models

Our own trained detectors (the real deliverable). Auto-downloaded pretrained
weights (`yolo11n.pt` etc.) stay gitignored; these do not.

**Current best: `drone-yolo11n-seraphim-v3.pt`**: trained with hard negatives,
it fires on far fewer no-drone images than v2.

## drone-yolo11n-seraphim-v3.pt  (current)

- **What:** YOLO11n fine-tuned to detect one class, `drone`, trained WITH hard
  negatives (sky images containing no drone).
- **Trained on:** the v2 data (4000 Seraphim train/val images, 400-image test set
  from a separate batch) **plus 996 hard negatives** from the DARA096 dataset
  (MIT): birds, insects, airplanes, helicopters and empty sky, from 70 videos,
  each with an empty label. Each video is one clip, so no video spans splits.
  `import_dataset.py --n-train 4000 --n-test 400 --seed 42`,
  `import_negatives.py --n 1000 --seed 42`, `split.py --respect-source`.
- **Settings:** 40 epochs, imgsz 960, batch 16, patience 20. Colab T4.
- **Test set:** 477 images: 400 drone images + 77 no-drone images.

| metric (same test set) | v2 | **v3** |
|---|---|---|
| false lock-ons @ conf 0.5 | 13 / 77 (16.9%) | **2 / 77 (2.6%)** |
| false lock-ons @ conf 0.7 | n/a | **0 / 77** |
| precision | 0.919 | **0.942** |
| recall | 0.742 | **0.754** |
| mAP@50 | 0.736 | **0.746** |
| mAP@50-95 | 0.471 | **0.480** |

Hard negatives cut false lock-ons by about 6.5x without costing any recall.

## drone-yolo11n-seraphim-v2.pt  (superseded)

- **What:** YOLO11n fine-tuned to detect one class, `drone`.
- **Trained on:** Seraphim set, **4000 train/val images** from the dataset's
  `train/` batches, with a **separate 400-image test set** from the `test/`
  batch, imported via `import_dataset.py --n-train 4000 --n-test 400 --seed 42`
  and `split.py --respect-source`. Train and test come from DIFFERENT batches to
  cut near-duplicate leakage.
- **Settings:** 40 epochs, imgsz 960, batch 16, patience 20. Trained on Colab GPU.
- **Test-set metrics (held-out, separate batch — the honest number):**
  - mAP@50: 0.738
  - mAP@50-95: 0.472
  - precision: **0.946**   recall: 0.742
- **Why mAP is lower than v1 but this is the better model:** v1's test set was
  carved from the SAME batch as its training data, so near-duplicates inflated
  its 0.893. v2 is measured on a separate batch, so 0.738 is real performance on
  unseen drones. Precision rose to 0.946 (false alarms ~5%, down from ~13%) —
  the metric that governs false laser fires. The more conservative recall (0.742)
  is an acceptable bias for a turret; the CV tracker covers missed frames.

## drone-yolo11n-seraphim-v1.pt  (superseded)

- **What:** YOLO11n fine-tuned to detect one class, `drone`.
- **Trained on:** Seraphim Drone Detection Dataset (public, CC BY 4.0),
  1200 images imported via `import_dataset.py --n 1200 --seed 42`, split by clip.
- **Settings:** 80 epochs, imgsz 960, batch 16, patience 20. Trained on Colab GPU.
- **Test-set metrics (held-out, never seen in training):**
  - mAP@50: **0.893**
  - mAP@50-95: 0.519
  - precision: **0.868**   recall: 0.816
- **Status:** stepping-stone / baseline. This is PUBLIC data. The shipped model
  must be trained on our own Arducam hangar footage (collected after
  Thanksgiving), with that footage as the held-out test set.

Use it:

```bash
python -m src.vision.evaluate   --weights models/drone-yolo11n-seraphim-v1.pt
python -m src.vision.live_detect --weights models/drone-yolo11n-seraphim-v1.pt
```
