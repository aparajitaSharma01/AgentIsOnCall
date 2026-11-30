"""Train/test split that tests generalization, not memorization.

Whole (category, service) pairs are held out: for every category roughly a
third of its services appear ONLY in the test set ("unseen" variants). The
remaining pairs are split per incident (70/30) into train and "seen" test.
"""
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def _h(s):
    return int(hashlib.sha256(s.encode()).hexdigest(), 16)


def make_splits(snapshot_dir: Path, holdout_frac=1 / 3, test_frac=0.3) -> dict:
    labels = {}
    for f in sorted(Path(snapshot_dir).glob("*.json")):
        snap = json.loads(f.read_text())
        if snap.get("label"):
            labels[snap["incident_id"]] = snap["label"]
    by_cat = defaultdict(set)
    for lab in labels.values():
        by_cat[lab["category"]].add(lab["service"])
    held = set()
    for cat, svcs in by_cat.items():
        svcs = sorted(svcs, key=lambda s: _h(cat + s))
        n = int(len(svcs) * holdout_frac) if len(svcs) >= 3 else (1 if len(svcs) == 2 else 0)
        held |= {(cat, s) for s in svcs[:n]}
    out = {}
    for iid, lab in labels.items():
        if (lab["category"], lab["service"]) in held:
            out[iid] = {"split": "test", "variant": "unseen"}
        elif (_h(iid) % 1000) / 1000 < test_frac:
            out[iid] = {"split": "test", "variant": "seen"}
        else:
            out[iid] = {"split": "train", "variant": "seen"}
    return out


def load_split(snapshot_dir: Path, splits_path: Path, split: str):
    splits = json.loads(Path(splits_path).read_text())
    files = []
    for iid, meta in sorted(splits.items()):
        if split in ("all", meta["split"]):
            p = Path(snapshot_dir) / f"{iid}.json"
            if p.exists():
                files.append((p, meta))
    return files
