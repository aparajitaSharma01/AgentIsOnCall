"""Freeze the live cluster state into a snapshot file (see base.py for the schema)."""
import json
import time
from pathlib import Path

from .base import METRICS
from .live import LiveBackend


def capture(incident_id: str, label: dict | None = None, backend: LiveBackend | None = None,
            alert: dict | None = None) -> dict:
    b = backend or LiveBackend()
    b.refresh()
    services = {}
    for svc in b.services():
        entry = {"pods": b.pods(svc), "events": b.events(svc), "deployment": b.deployment(svc),
                 "metrics": {}, "logs": b.logs(svc)}
        for m in METRICS:
            try:
                entry["metrics"][m] = b.metric(svc, m)
            except Exception as e:  # metric source unavailable: record, don't crash the campaign
                entry["metrics"][m] = []
                entry.setdefault("capture_errors", []).append(f"{m}: {e}")
        services[svc] = entry
    probes = b.probes()
    return {
        "incident_id": incident_id,
        "captured_at": b.now(),
        "window_minutes": b.window // 60,
        "alert": alert or b.alert(),
        "label": label or {},
        "services": services,
        "rollouts": b.rollouts(),
        "probes": probes,
        "capture_wall_time": time.time(),
    }


def save(snap: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{snap['incident_id']}.json"
    p.write_text(json.dumps(snap))
    return p
