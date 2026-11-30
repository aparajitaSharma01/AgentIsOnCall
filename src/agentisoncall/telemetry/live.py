"""Live telemetry backend: kubectl (read-only kubeconfig), Prometheus, optional Loki.

Only `get`/`logs` kubectl verbs are ever issued here. The kubeconfig in
AGENTISONCALL_AGENT_KUBECONFIG should be bound to the read-only ServiceAccount
from testbed/rbac.yaml, so even a bug here cannot mutate the cluster.
"""
import json
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from ..config import settings
from ..taxonomy import SERVICES
from . import alerting
from .base import TelemetryBackend

PROBE_ENDPOINTS = ["home", "product", "add_to_cart", "view_cart", "checkout"]


def _ts(s):
    if not s:
        return None
    s = s.rstrip("Z")
    if "." in s:
        head, frac = s.split(".", 1)
        s = f"{head}.{frac[:6]}"
        fmt = "%Y-%m-%dT%H:%M:%S.%f"
    else:
        fmt = "%Y-%m-%dT%H:%M:%S"
    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()


class LiveBackend(TelemetryBackend):
    def __init__(self, namespace=None, kubeconfig=None, prometheus_url=None, loki_url=None,
                 window_minutes=None):
        self.ns = namespace or settings.namespace
        self.kubeconfig = kubeconfig if kubeconfig is not None else settings.agent_kubeconfig
        self.prom = (prometheus_url or settings.prometheus_url).rstrip("/")
        self.loki = (loki_url if loki_url is not None else settings.loki_url).rstrip("/")
        self.window = (window_minutes or settings.window_minutes) * 60
        self._now = time.time()
        self._cache = {}

    # ---------- plumbing ----------
    def _kubectl(self, *args, ok_fail=False):
        verb = args[0]
        assert verb in ("get", "logs"), "live backend is read-only"
        cmd = ["kubectl", *args, "-n", self.ns]
        if self.kubeconfig:
            cmd += ["--kubeconfig", self.kubeconfig]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            if ok_fail:
                return ""
            raise RuntimeError(f"kubectl {' '.join(args)} failed: {r.stderr.strip()[:300]}")
        return r.stdout

    def _kjson(self, *args):
        key = ("k",) + args
        if key not in self._cache:
            self._cache[key] = json.loads(self._kubectl(*args, "-o", "json"))
        return self._cache[key]

    def _prom_range(self, query, step=30):
        end = self._now
        start = end - self.window
        qs = urllib.parse.urlencode({"query": query, "start": start, "end": end, "step": step})
        with urllib.request.urlopen(f"{self.prom}/api/v1/query_range?{qs}", timeout=20) as r:
            data = json.loads(r.read())
        return data.get("data", {}).get("result", [])

    def _prom_series(self, query, scale=1.0):
        res = self._prom_range(query)
        if not res:
            return []
        return [[float(t), round(float(v) * scale, 4)] for t, v in res[0]["values"] if v not in ("NaN", "+Inf")]

    def refresh(self):
        self._now = time.time()
        self._cache = {}

    # ---------- primitives ----------
    def now(self): return self._now
    def services(self): return list(SERVICES)

    def pods(self, svc):
        out = []
        for p in self._kjson("get", "pods", "-l", f"app={svc}")["items"]:
            st = p.get("status", {})
            cs = (st.get("containerStatuses") or [{}])
            c = cs[0]
            state_obj = c.get("state", {})
            state = next(iter(state_obj), "unknown")
            reason = state_obj.get(state, {}).get("reason", "")
            last = c.get("lastState", {}).get("terminated", {}).get("reason", "")
            out.append({
                "name": p["metadata"]["name"], "phase": st.get("phase", ""),
                "ready": all(x.get("ready") for x in cs) if c else False,
                "restarts": sum(x.get("restartCount", 0) for x in cs),
                "state": state, "reason": reason, "last_termination_reason": last,
            })
        return out

    def events(self, svc):
        evs = []
        for e in self._kjson("get", "events")["items"]:
            obj = e.get("involvedObject", {}).get("name", "")
            if obj != svc and not obj.startswith(svc + "-"):
                continue
            t = _ts(e.get("lastTimestamp") or e.get("eventTime") or e["metadata"].get("creationTimestamp"))
            if t and t < self._now - self.window:
                continue
            evs.append({"time": t, "type": e.get("type", ""), "reason": e.get("reason", ""),
                        "message": (e.get("message") or "")[:300], "object": obj,
                        "count": e.get("count") or 1})
        return sorted(evs, key=lambda x: x["time"] or 0)

    def deployment(self, svc):
        try:
            d = self._kjson("get", "deployment", svc)
        except RuntimeError:
            return {}
        c = d["spec"]["template"]["spec"]["containers"][0]
        env = {}
        for e in c.get("env", []):
            env[e["name"]] = e.get("value", "<from secret/configmap>")
        return {
            "replicas": d["spec"].get("replicas", 1),
            "ready_replicas": d.get("status", {}).get("readyReplicas", 0),
            "image": c.get("image"), "command": c.get("command"),
            "env": env, "resources": c.get("resources", {}),
            "readiness_probe": c.get("readinessProbe", {}),
        }

    def rollouts(self):
        by_dep = {}
        for rs in self._kjson("get", "replicasets")["items"]:
            owners = rs["metadata"].get("ownerReferences", [])
            dep = next((o["name"] for o in owners if o["kind"] == "Deployment"), None)
            if not dep:
                continue
            ann = rs["metadata"].get("annotations", {})
            c = rs["spec"]["template"]["spec"]["containers"][0]
            by_dep.setdefault(dep, []).append({
                "revision": int(ann.get("deployment.kubernetes.io/revision", 0)),
                "time": _ts(rs["metadata"]["creationTimestamp"]),
                "change_cause": ann.get("kubernetes.io/change-cause", ""),
                "spec": {"image": c.get("image"), "command": c.get("command"),
                         "env": {e["name"]: e.get("value") for e in c.get("env", [])},
                         "resources": c.get("resources", {}),
                         "readiness_probe": c.get("readinessProbe", {})},
            })
        out = []
        for dep, revs in by_dep.items():
            revs.sort(key=lambda r: r["revision"])
            for prev, cur in zip(revs, revs[1:]):
                if cur["time"] and cur["time"] < self._now - 4 * self.window:
                    continue
                out.append({"service": dep, "revision": cur["revision"], "time": cur["time"],
                            "change_cause": cur["change_cause"], "diff": spec_diff(prev["spec"], cur["spec"])})
        return sorted(out, key=lambda r: r["time"] or 0)

    def metric(self, svc, name):
        sel = (f'namespace="{self.ns}",pod=~"^{svc}-[a-z0-9]+-[a-z0-9]+$",'
               f'container!="",container!="POD"')
        q = {
            "cpu": (f"sum(rate(container_cpu_usage_seconds_total{{{sel}}}[1m]))", 1),
            "cpu_throttling": (f"sum(rate(container_cpu_cfs_throttled_periods_total{{{sel}}}[1m])) / "
                               f"sum(rate(container_cpu_cfs_periods_total{{{sel}}}[1m]))", 1),
            "memory": (f"sum(container_memory_working_set_bytes{{{sel}}})", 1 / 2**20),
            "memory_limit_ratio": (f"max(container_memory_working_set_bytes{{{sel}}} / "
                                   f"(container_spec_memory_limit_bytes{{{sel}}} > 0))", 1),
            "restarts": (f'sum(kube_pod_container_status_restarts_total{{namespace="{self.ns}",'
                         f'pod=~"^{svc}-[a-z0-9]+-[a-z0-9]+$"}})', 1),
            "ready_replicas": (f'sum(kube_deployment_status_replicas_available{{namespace="{self.ns}",'
                               f'deployment="{svc}"}})', 1),
        }[name]
        return self._prom_series(*q)

    def logs(self, svc):
        if self.loki:
            return self._loki_logs(svc)
        lines = []
        for p in self.pods(svc):
            for prev in (False, True):
                args = ["logs", p["name"], "--tail=150", "--timestamps"] + (["--previous"] if prev else [])
                for raw in self._kubectl(*args, ok_fail=True).splitlines():
                    ts, _, line = raw.partition(" ")
                    try:
                        t = _ts(ts)
                    except ValueError:
                        t, line = None, raw
                    lines.append({"time": t, "pod": p["name"], "line": line[:500], "previous": prev})
        return sorted(lines, key=lambda x: x["time"] or 0)

    def _loki_logs(self, svc):
        q = f'{{namespace="{self.ns}", pod=~"{svc}-.+"}}'
        qs = urllib.parse.urlencode({"query": q, "start": int((self._now - self.window) * 1e9),
                                     "end": int(self._now * 1e9), "limit": 300, "direction": "forward"})
        with urllib.request.urlopen(f"{self.loki}/loki/api/v1/query_range?{qs}", timeout=20) as r:
            data = json.loads(r.read())
        out = []
        for stream in data.get("data", {}).get("result", []):
            pod = stream["stream"].get("pod", "")
            for ns_ts, line in stream["values"]:
                out.append({"time": int(ns_ts) / 1e9, "pod": pod, "line": line[:500], "previous": False})
        return sorted(out, key=lambda x: x["time"])

    def probes(self):
        out = {}
        for ep in PROBE_ENDPOINTS:
            ok = self._prom_series(f'probe_success{{endpoint="{ep}"}}')
            lat = dict((t, v) for t, v in self._prom_series(f'probe_duration_seconds{{endpoint="{ep}"}}', 1000))
            out[ep] = [[t, int(v >= 0.5), round(lat.get(t, 0.0), 1)] for t, v in ok]
        return out

    def alert(self):
        a = alerting.detect(self.probes(), self._now)
        return a or {"title": "Manual investigation", "description": "No probe alert is firing.",
                     "endpoint": "", "started_at": self._now}


def spec_diff(old: dict, new: dict) -> dict:
    """Field-level diff of two container specs, e.g. {"env.REDIS_ADDR": ["a", "b"]}."""
    diff = {}
    for k in sorted(set(old) | set(new)):
        a, b = old.get(k), new.get(k)
        if k == "env":
            a, b = a or {}, b or {}
            for ek in sorted(set(a) | set(b)):
                if a.get(ek) != b.get(ek):
                    diff[f"env.{ek}"] = [a.get(ek), b.get(ek)]
        elif a != b:
            diff[k] = [a, b]
    return diff
