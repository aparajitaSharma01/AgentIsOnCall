"""Trajectories: one JSON line per investigation, everything needed to score,
inspect or distill it later."""
import json
import threading
from pathlib import Path

_lock = threading.Lock()


def append(path: Path, record: dict):
    path = Path(path)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(record, default=str) + "\n")


def read(path: Path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
