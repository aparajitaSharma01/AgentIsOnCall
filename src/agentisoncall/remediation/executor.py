"""Apply an approved fix, verify recovery on the user-facing probes, undo if it fails.

Every step is written to the audit log. The executor uses its own kubeconfig
(AGENTISONCALL_REMEDIATOR_KUBECONFIG, bound to testbed/rbac-remediator.yaml:
patch/scale deployments only), separate from the agent's read-only identity.
"""
import json
import subprocess
import time

from ..config import settings
from ..telemetry.alerting import LATENCY_MS_THRESHOLD
from .policy import Fix, validate


def kubectl_writer(kubeconfig=None, namespace=None):
    kc = kubeconfig if kubeconfig is not None else settings.remediator_kubeconfig
    ns = namespace or settings.namespace

    def run(*args):
        cmd = ["kubectl", *args, "-n", ns] + (["--kubeconfig", kc] if kc else [])
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if r.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args)}: {r.stderr.strip()[:300]}")
        return r.stdout
    return run


def probes_healthy(probes: dict, since: float, min_samples: int = 2):
    """All user journeys have >= min_samples fresh samples, all successful and fast."""
    bad, waiting = [], []
    for ep, series in probes.items():
        fresh = [p for p in series if p[0] >= since]
        if len(fresh) < min_samples:
            waiting.append(ep)
        elif not all(p[1] == 1 and p[2] < LATENCY_MS_THRESHOLD for p in fresh[-min_samples:]):
            bad.append(ep)
    return (not bad and not waiting and bool(probes)), {"failing": bad, "waiting": waiting}


class Executor:
    def __init__(self, kubectl=None, probe_fn=None, audit=None, investigation_id="manual",
                 sleep=time.sleep, clock=time.time, verify_timeout=240, interval=15, settle=10):
        self.k = kubectl or kubectl_writer()
        self.probe_fn = probe_fn
        self.audit = audit
        self.iid = investigation_id
        self.sleep, self.clock = sleep, clock
        self.verify_timeout, self.interval, self.settle = verify_timeout, interval, settle

    def _log(self, kind, **kw):
        if self.audit:
            self.audit.write(self.iid, kind, **kw)

    def snapshot(self, svc):
        d = json.loads(self.k("get", "deployment", svc, "-o", "json"))
        return {"replicas": d["spec"].get("replicas", 1), "template": d["spec"]["template"]}

    def apply(self, fix: Fix):
        validate(fix)
        if fix.action == "scale":
            self.k("scale", f"deployment/{fix.service}", f"--replicas={fix.replicas}")
        elif fix.action == "rollback":
            self.k("annotate", "deployment", fix.service, "kubernetes.io/change-cause=agentisoncall: rollback", "--overwrite")
            self.k("rollout", "undo", f"deployment/{fix.service}")
        elif fix.action == "restart":
            self.k("rollout", "restart", f"deployment/{fix.service}")

    def undo(self, fix: Fix, before: dict):
        patch = {"spec": {"replicas": before["replicas"], "template": before["template"]}}
        self.k("patch", "deployment", fix.service, "--type", "merge", "-p", json.dumps(patch))

    def verify(self, since):
        deadline = self.clock() + self.verify_timeout
        detail = {}
        while self.clock() < deadline:
            self.sleep(self.interval)
            ok, detail = probes_healthy(self.probe_fn(), since)
            if ok:
                return True, detail
        return False, detail

    def run(self, fix: Fix, approve) -> dict:
        """approve(fix) -> bool is the human decision (a prompt in the CLI)."""
        rec = {"fix": fix.to_dict(), "proposed_at": self.clock()}
        self._log("fix_proposed", fix=fix.to_dict())
        if not approve(fix):
            self._log("fix_declined", fix=fix.to_dict())
            return {**rec, "result": "declined"}
        before = self.snapshot(fix.service)
        t = self.clock()
        self._log("fix_approved", fix=fix.to_dict())
        self.apply(fix)
        self._log("fix_applied", fix=fix.to_dict())
        ok, detail = self.verify(since=t + self.settle)
        rec.update(applied_at=t, verify=detail)
        if ok:
            rec.update(result="recovered", recovery_s=round(self.clock() - t, 1))
            self._log("fix_verified", fix=fix.to_dict(), seconds=rec["recovery_s"])
            return rec
        self.undo(fix, before)
        self._log("fix_undone", fix=fix.to_dict(), detail=detail)
        return {**rec, "result": "rolled_back"}
