"""Telemetry backends.

Every tool the agent can call is implemented on top of these few primitives.
Two backends implement them:

* SnapshotBackend - reads a frozen JSON snapshot of the cluster taken right
  after a fault was injected. All four evaluation setups see *identical*
  evidence, runs are cheap and reproducible, and evaluation can run anywhere
  (e.g. inside Colab next to vLLM) with no cluster.
* LiveBackend (live.py) - queries kubectl / Prometheus / Loki directly.

`capture.py` uses the live backend to write snapshots.

Snapshot schema (all times are epoch seconds):
{
  "incident_id": str, "captured_at": float, "window_minutes": int,
  "alert": {"title", "description", "started_at", "endpoint"},
  "label": {"service", "category", "fault"},      # hidden from the agent
  "services": { name: {
      "pods": [{"name","phase","ready","restarts","state","reason","last_termination_reason"}],
      "events": [{"time","type","reason","message","object"}],
      "deployment": {"replicas","ready_replicas","image","env":{},"resources":{},"readiness_probe":{}},
      "metrics": {metric_name: [[t, v], ...]},
      "logs": [{"time","pod","line","previous": bool}] } },
  "rollouts": [{"service","revision","time","change_cause","diff":{field:[old,new]}}],
  "probes": { endpoint: [[t, ok(0/1), latency_ms], ...] }
}
"""
import json
from pathlib import Path

METRICS = {
    "cpu": "CPU usage in cores (sum over pods)",
    "cpu_throttling": "Fraction of CPU periods throttled (0-1)",
    "memory": "Working-set memory in MiB (sum over pods)",
    "memory_limit_ratio": "Working-set memory / memory limit (max over pods, 0-1+)",
    "restarts": "Total container restarts (cumulative counter)",
    "ready_replicas": "Number of ready replicas",
}


class TelemetryBackend:
    def now(self) -> float: raise NotImplementedError
    def services(self) -> list: raise NotImplementedError
    def pods(self, svc) -> list: raise NotImplementedError
    def events(self, svc) -> list: raise NotImplementedError
    def deployment(self, svc) -> dict: raise NotImplementedError
    def rollouts(self) -> list: raise NotImplementedError
    def metric(self, svc, name) -> list: raise NotImplementedError
    def logs(self, svc) -> list: raise NotImplementedError
    def probes(self) -> dict: raise NotImplementedError
    def alert(self) -> dict: raise NotImplementedError


class SnapshotBackend(TelemetryBackend):
    def __init__(self, snap: dict):
        self.snap = snap

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text()))

    def _svc(self, svc):
        return self.snap.get("services", {}).get(svc, {})

    def now(self): return float(self.snap["captured_at"])
    def services(self): return list(self.snap.get("services", {}).keys())
    def pods(self, svc): return self._svc(svc).get("pods", [])
    def events(self, svc): return self._svc(svc).get("events", [])
    def deployment(self, svc): return self._svc(svc).get("deployment", {})
    def rollouts(self): return self.snap.get("rollouts", [])
    def metric(self, svc, name): return self._svc(svc).get("metrics", {}).get(name, [])
    def logs(self, svc): return self._svc(svc).get("logs", [])
    def probes(self): return self.snap.get("probes", {})
    def alert(self): return self.snap.get("alert", {})


def public_view(snap: dict) -> dict:
    """Snapshot with the ground-truth label removed (what a model may see)."""
    return {k: v for k, v in snap.items() if k != "label"}
