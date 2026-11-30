"""Generate labeled incidents end to end on the testbed.

For each scheduled (fault, service, seed):
  1. wait until the app is healthy (all deployments available, probes green)
  2. optionally vary background load (also leaves a realistic unrelated rollout)
  3. inject the fault
  4. wait until the probe-based alert fires (discard if it never does)
  5. let symptoms develop, then capture a snapshot with the ground-truth label
  6. revert and wait for recovery

Roughly 4-5 minutes per incident; run it overnight (`agentisoncall campaign`).
"""
import json
import random
import subprocess
import time

from ..config import settings
from ..telemetry import alerting
from ..telemetry.capture import capture, save
from ..telemetry.live import LiveBackend
from . import injector


def _healthy(backend: LiveBackend) -> bool:
    out = injector.kubectl("get", "deployments", "-o", "json")
    for d in json.loads(out)["items"]:
        want = d["spec"].get("replicas", 1)
        if want and d.get("status", {}).get("availableReplicas", 0) < want:
            return False
    backend.refresh()
    return alerting.detect(backend.probes(), backend.now()) is None


def wait_healthy(backend, timeout=600, log=print):
    t = time.time()
    while time.time() - t < timeout:
        try:
            if _healthy(backend):
                return True
        except Exception as e:
            log(f"  health check error: {e}")
        time.sleep(15)
    return False


def schedule(n: int, seed: int = 0):
    rng = random.Random(seed)
    pairs = [(f, s) for f, svcs in injector.APPLICABLE.items() for s in svcs]
    out = []
    while len(out) < n:
        rng.shuffle(pairs)
        out += [(f, s, rng.randint(0, 10**6)) for f, s in pairs]
    return out[:n]


def run(n: int, seed: int = 0, settle_s: int = 45, alert_timeout_s: int = 240, log=print):
    out_dir = settings.snapshots_dir
    admin = LiveBackend(kubeconfig="")          # admin view for health checks
    reader = LiveBackend()                      # read-only view for capture (same as the agent)
    rng = random.Random(seed)
    stats = {"captured": 0, "no_symptom": 0, "errors": 0}
    for i, (fault, svc, s) in enumerate(schedule(n, seed)):
        iid = f"inc-{time.strftime('%Y%m%d-%H%M%S')}-{fault}-{svc}"
        log(f"[{i + 1}/{n}] {iid}")
        if not wait_healthy(admin, log=log):
            log("  cluster not healthy after 10 min; stopping campaign")
            break
        if rng.random() < 0.3:  # load variation
            users = rng.choice([5, 10, 20, 40])
            subprocess.run(["kubectl", "set", "env", "deployment/loadgenerator", f"USERS={users}", "-n", settings.namespace],
                           capture_output=True)
            time.sleep(60)
        label = None
        try:
            label = injector.inject(fault, svc, seed=s)
            t_inj = time.time()
            alert = None
            while time.time() - t_inj < alert_timeout_s:
                time.sleep(15)
                reader.refresh()
                alert = alerting.detect(reader.probes(), reader.now())
                if alert:
                    break
            if not alert:
                log("  no user-visible symptom; discarding")
                stats["no_symptom"] += 1
                continue
            time.sleep(settle_s)
            label["injected_at"] = t_inj
            snap = capture(iid, label=label, backend=reader, alert=alert)
            save(snap, out_dir)
            stats["captured"] += 1
            log(f"  captured ({alert['title']})")
        except Exception as e:
            stats["errors"] += 1
            log(f"  error: {e}")
        finally:
            if label:
                try:
                    injector.revert(label)
                except Exception as e:
                    log(f"  revert failed: {e} -- fix manually before continuing")
                    raise
    log(json.dumps(stats))
    return stats
