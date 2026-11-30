"""Run setups over snapshot incidents, score them, and store trajectories."""
import json
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..agent.baseline import run_baseline
from ..agent.loop import Investigation
from ..models import get_model
from ..rag.store import get_store
from ..safety.audit import AuditLog
from ..telemetry.base import SnapshotBackend
from ..tools.registry import ToolRegistry
from ..trajectories import store
from .score import score

SETUPS = {
    "baseline": ("large", "baseline"),
    "agent-large": ("large", "agent"),
    "agent-small": ("small", "agent"),
    "agent-small-ft": ("small-ft", "agent"),
    "agent-rules": ("rules", "agent"),
}


def run_one(snapshot_path, setup, settings, model=None, kb=None, audit=None, meta=None, sample=0,
            temperature=0.0, use_kb=True):
    snap = json.loads(Path(snapshot_path).read_text())
    model_name, mode = SETUPS[setup]
    model = model or get_model(model_name, temperature=temperature)
    backend = SnapshotBackend(snap)
    reg = ToolRegistry(backend, kb=kb if use_kb else None, max_chars=settings.max_obs_chars)
    alert = backend.alert()
    if mode == "baseline":
        res = run_baseline(model, reg, alert)
    else:
        inv = Investigation(model, reg, audit=audit, max_steps=settings.max_steps, max_seconds=settings.max_seconds,
                            investigation_id=f"{setup}:{snap['incident_id']}:{sample}")
        res = inv.run(alert)
    rec = {"setup": setup, "model": getattr(model, "name", model_name), "incident_id": snap["incident_id"],
           "label": snap.get("label", {}), "alert": alert, "sample": sample, "temperature": temperature,
           **(meta or {}), **res, "ts": time.time()}
    rec["score"] = score(res, snap["label"]) if snap.get("label") else {}
    return rec


def run_many(files, setup, settings, out_path, workers=4, samples=1, temperature=0.0, use_kb=True, log=print):
    kb = get_store(settings) if use_kb else None
    audit = AuditLog(settings.audit_path, settings.database_url)
    model_name, _ = SETUPS[setup]
    model = get_model(model_name, temperature=temperature)
    done = {(r["incident_id"], r.get("sample", 0)) for r in store.read(out_path)}  # resume support
    jobs = [(p, meta, k) for p, meta in files for k in range(samples) if (p.stem, k) not in done]
    log(f"[{setup}] {len(jobs)} runs to do ({len(done)} already in {out_path})")
    results = []

    def work(job):
        p, meta, k = job
        return run_one(p, setup, settings, model=model, kb=kb, audit=audit, meta=meta, sample=k,
                       temperature=temperature, use_kb=use_kb)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, j): j for j in jobs}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                rec = f.result()
            except Exception:
                log(f"[{setup}] {futs[f][0].stem} FAILED\n{traceback.format_exc(limit=3)}")
                continue
            store.append(out_path, rec)
            results.append(rec)
            s = rec["score"]
            log(f"[{setup}] {i}/{len(jobs)} {rec['incident_id']}: top1={s.get('top1')} grounded={s.get('grounded')} "
                f"steps={s.get('steps')} t={s.get('wall_time_s')}s")
    return results
