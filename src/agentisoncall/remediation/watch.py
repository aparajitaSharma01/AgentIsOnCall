"""Always-on mode: detect -> investigate -> propose fix -> engineer approves -> apply -> verify.

    aioc watch --model large              # asks the engineer in the terminal
    aioc watch --model large --approve never   # diagnose only, never change anything

The watcher polls the user-facing probes. When an alert fires it runs one
investigation, picks an outcome, and for a confident diagnosis proposes a single
allow-listed fix. Nothing changes without approval. After handling an incident it
waits until the alert clears before looking for the next one.
"""
import time

from ..agent.loop import Investigation
from ..agent.outcome import human_summary
from ..config import settings
from ..telemetry import alerting
from ..tools.registry import ToolRegistry
from .executor import Executor
from .policy import UnsafeFix, propose


def handle_alert(alert, backend, model, kb=None, audit=None, approve=lambda fix: False, executor=None, log=print):
    """One incident end to end. Returns a record of what happened."""
    inv = Investigation(model, ToolRegistry(backend, kb=kb, max_chars=settings.max_obs_chars), audit=audit,
                        max_steps=settings.max_steps, max_seconds=settings.max_seconds)
    res = inv.run(alert)
    oc = res["outcome"]
    rec = {"investigation_id": inv.id, "alert": alert, "outcome": oc, "final": res["final"], "steps": res["steps"]}
    fin = res["final"] or {}
    if fin.get("root_causes"):
        top = fin["root_causes"][0]
        log(f"Diagnosis: {top.get('service')} / {top.get('category')} (confidence {top.get('confidence')})")
        if fin.get("summary"):
            log(f"  {fin['summary']}")
    log(f"Outcome: {oc['outcome']} ({oc['reason']})")
    if oc["outcome"] != "diagnosed":
        log("Handing off to the on-call engineer:\n" + human_summary(res))
        rec["result"] = "handed_off"
        return rec
    try:
        fix = propose(res["final"], oc)
    except UnsafeFix as e:
        log(f"Proposed fix blocked by the allow-list: {e}")
        rec["result"] = "blocked"
        return rec
    if fix is None:
        log("No safe automatic fix for this diagnosis; handing off.")
        rec["result"] = "handed_off"
        return rec
    log(f"Proposed fix: {fix.describe()}")
    ex = executor or Executor(probe_fn=lambda: (backend.refresh(), backend.probes())[1], audit=audit,
                              investigation_id=inv.id)
    rec.update(ex.run(fix, approve))
    log({"recovered": f"Recovered in {rec.get('recovery_s')} s.",
         "rolled_back": "Did not recover; the fix was undone automatically.",
         "declined": "Engineer declined; nothing was changed."}[rec["result"]])
    return rec


def watch(model_name="large", approve_mode="prompt", interval=15, max_incidents=None, log=print):
    from ..models import get_model
    from ..rag.store import get_store
    from ..safety.audit import AuditLog
    from ..telemetry.live import LiveBackend
    from ..trajectories import store
    backend = LiveBackend()
    kb = get_store(settings)
    audit = AuditLog(settings.audit_path, settings.database_url)
    model = get_model(model_name)

    def approve(fix):
        if approve_mode == "auto":
            log("Auto-approved."); return True
        if approve_mode == "never":
            return False
        return input(f"Engineer approval needed: {fix.describe()}. Apply? [y/N] ").strip().lower() == "y"

    log(f"Watching user probes every {interval}s (Ctrl+C to stop)...")
    handled = 0
    while max_incidents is None or handled < max_incidents:
        backend.refresh()
        alert = alerting.detect(backend.probes(), backend.now())
        if not alert:
            time.sleep(interval)
            continue
        log(f"\nALERT {time.strftime('%H:%M:%S')}: {alert['title']} - {alert['description']}")
        rec = handle_alert(alert, backend, model, kb=kb, audit=audit, approve=approve, log=log)
        store.append(settings.data_dir / "watch" / "incidents.jsonl", rec)
        handled += 1
        log("Waiting for the alert to clear...")
        t = time.time()
        while time.time() - t < 1800:
            time.sleep(interval)
            backend.refresh()
            if not alerting.detect(backend.probes(), backend.now()):
                log("All clear.")
                break
    return handled
