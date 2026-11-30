"""Trajectory distillation: turn successful large-model investigations into
chat-format SFT data for the small model.

Kept: train-split runs whose top-1 root cause is correct AND backed by at
least one verified evidence quote, with no format errors. Observation
messages are capped at the same size the tools use at inference time.
"""
import json
from pathlib import Path

from ..config import settings
from .store import read

# Same cap the tools apply at inference time, so train and test inputs match.
OBS_CHARS = settings.max_obs_chars + 200


def _trim(content: str) -> str:
    if len(content) <= OBS_CHARS:
        return content
    return content[:OBS_CHARS] + "\n... [truncated]"


def to_example(rec: dict) -> dict:
    msgs = [{"role": "system", "content": rec["system"]}]
    for m in rec["messages"]:
        msgs.append({"role": m["role"], "content": _trim(m["content"]) if m["role"] == "user" else m["content"]})
    return {"messages": msgs, "meta": {"incident_id": rec["incident_id"], "label": rec["label"]}}


def export(traj_files, out_path: Path, require_split="train") -> dict:
    kept, seen, stats = [], set(), {"total": 0, "kept": 0, "wrong": 0, "ungrounded": 0, "format": 0, "other_split": 0}
    for f in traj_files:
        for rec in read(f):
            stats["total"] += 1
            s = rec.get("score", {})
            if require_split and rec.get("split") != require_split:
                stats["other_split"] += 1
                continue
            if not s.get("top1"):
                stats["wrong"] += 1
                continue
            if not s.get("grounded"):
                stats["ungrounded"] += 1
                continue
            if rec.get("format_errors"):
                stats["format"] += 1
                continue
            key = (rec["incident_id"], rec.get("sample", 0))
            if key in seen:
                continue
            seen.add(key)
            kept.append(to_example(rec))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("".join(json.dumps(e) + "\n" for e in kept))
    stats["kept"] = len(kept)
    return stats
