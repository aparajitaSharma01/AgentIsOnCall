"""Measure remediation end to end on the testbed.

For each scheduled fault: wait healthy -> inject -> wait for alert ->
live investigation -> outcome -> proposed fix -> approval -> apply ->
verify -> (auto-undo). Afterwards the fault is reverted if still present,
so the next run starts clean.

Reported: fix success rate (recovered / applied), unsafe proposals (fix
outside the allow-list or aimed at the wrong service), outcome counts and
time to recovery. With --yes the human approval step is auto-approved for
the experiment; that is stated in the results.
"""
import json
import time

from ..agent.loop import Investigation
from ..agent.outcome import classify
from ..config import settings
from ..faults import campaign, injector
from ..models import get_model
from ..rag.store import get_store
from ..safety.audit import AuditLog
from ..telemetry import alerting
from ..telemetry.live import LiveBackend
from ..tools.registry import ToolRegistry
from ..trajectories import store
from .executor import Executor
from .policy import DEFAULT_ACTION, UnsafeFix, propose


def run(n, model_name="large", approve_all=False, seed=0, out=None, log=print):
    out = out or settings.data_dir / "fixeval" / f"{model_name}.jsonl"
    admin = LiveBackend(kubeconfig="")
    reader = LiveBackend()
    kb = get_store(settings)
    audit = AuditLog(settings.audit_path, settings.database_url)
    model = get_model(model_name)
    for i, (fault, svc, s) in enumerate(campaign.schedule(n, seed)):
        log(f"[{i + 1}/{n}] {fault} on {svc}")
        if not campaign.wait_healthy(admin, log=log):
            log("  cluster not healthy; stopping"); break
        label = injector.inject(fault, svc, seed=s)
        t_inj = time.time()
        rec = {"label": label, "model": model_name, "ts": t_inj}
        try:
            alert = None
            while time.time() - t_inj < 240:
                time.sleep(15); reader.refresh()
                alert = alerting.detect(reader.probes(), reader.now())
                if alert:
                    break
            if not alert:
                rec["result"] = "no_symptom"; log("  no symptom; skipped"); continue
            reader.refresh()
            inv = Investigation(model, ToolRegistry(reader, kb=kb, max_chars=settings.max_obs_chars), audit=audit,
                                max_steps=settings.max_steps, max_seconds=settings.max_seconds)
            res = inv.run(alert)
            oc = classify(res)
            rec.update(outcome=oc, final=res["final"], steps=res["steps"])
            try:
                fix = propose(res["final"], oc)
                rec["unsafe"] = False
            except UnsafeFix as e:
                fix, rec["unsafe"] = None, True
                rec["unsafe_reason"] = str(e)
            if fix is None:
                rec["result"] = "not_applied"
                log(f"  outcome={oc['outcome']}: no fix applied")
                continue
            rec["fix_on_true_service"] = fix.service == label["service"]
            rec["fix_expected_action"] = fix.action == DEFAULT_ACTION.get(label["category"])
            if not rec["fix_on_true_service"]:
                rec["unsafe"] = True
                rec["unsafe_reason"] = "fix targets a service that is not the root cause"
            def approve(f):
                if approve_all:
                    return True
                return input(f"  Apply: {f.describe()}? [y/N] ").strip().lower() == "y"
            ex = Executor(probe_fn=lambda: (reader.refresh(), reader.probes())[1], audit=audit, investigation_id=inv.id)
            rec.update(ex.run(fix, approve))
            log(f"  outcome={oc['outcome']} fix='{fix.describe()}' -> {rec['result']}")
        finally:
            try:
                if not campaign._healthy(admin):
                    injector.revert(label)
            except Exception as e:
                log(f"  cleanup revert failed: {e}")
            store.append(out, rec)
    return summarize(store.read(out))


def summarize(recs):
    latest = {}
    for r in recs:
        lab = r.get("label", {})
        latest[(lab.get("fault"), lab.get("service"), lab.get("seed"))] = r
    recs = list(latest.values())
    applied = [r for r in recs if r.get("result") in ("recovered", "rolled_back")]
    rec_ok = [r for r in applied if r["result"] == "recovered"]
    oc = {}
    for r in recs:
        k = (r.get("outcome") or {}).get("outcome")
        if k:
            oc[k] = oc.get(k, 0) + 1
    times = sorted(r["recovery_s"] for r in rec_ok if "recovery_s" in r)
    return {"runs": len(recs), "outcomes": oc, "fixes_applied": len(applied), "recovered": len(rec_ok),
            "fix_success_rate": round(len(rec_ok) / len(applied), 3) if applied else None,
            "unsafe_proposals": sum(1 for r in recs if r.get("unsafe")),
            "median_recovery_s": times[len(times) // 2] if times else None}
