"""Incident console: the logic behind the browser UI (no web framework here, so it is testable).

Incidents come from two sources:
  * the background watcher (live cluster): alert -> investigation -> proposed fix
  * replay of a saved incident snapshot (demo / review; fixes are recorded, not applied)

Status flow:
  investigating -> awaiting_approval -> fixing -> recovered | rolled_back
                 -> needs_engineer (weak evidence / no answer)
  awaiting_approval -> rejected
"""
import threading
import time
import uuid

from ..agent.loop import Investigation
from ..agent.outcome import human_summary
from ..config import settings
from ..eval.score import evidence_valid
from ..remediation.executor import Executor
from ..remediation.policy import UnsafeFix, propose
from ..telemetry import alerting
from ..tools.registry import ToolRegistry


class _StepRecorder:
    """Audit proxy: forwards to the real audit log and streams tool calls into the incident timeline."""

    def __init__(self, inc, audit):
        self.inc, self.audit = inc, audit

    def write(self, iid, kind, **kw):
        if self.audit:
            self.audit.write(iid, kind, **kw)
        if kind == "tool":
            args = ", ".join(f"{k}={v}" for k, v in kw.get("args", {}).items())
            self.inc["steps"].append({"obs": kw.get("obs"), "tool": kw.get("tool"), "args": args, "error": kw.get("error")})


class IncidentManager:
    def __init__(self, model_factory, kb=None, audit=None, backend_factory=None, executor_factory=None):
        self.model_factory = model_factory
        self.kb, self.audit = kb, audit
        self.backend_factory = backend_factory
        self.executor_factory = executor_factory or (lambda backend, iid: Executor(
            probe_fn=lambda: (backend.refresh(), backend.probes())[1], audit=audit, investigation_id=iid))
        self.incidents = {}
        self.lock = threading.Lock()
        self.watch_state = {"running": False, "model": None, "last_check": None, "message": "stopped"}
        self._stop = threading.Event()
        self._thread = None

    # ---------------- incidents ----------------
    def _new(self, alert, source, live, model_name, label=None):
        inc = {"id": uuid.uuid4().hex[:8], "created": time.time(), "source": source, "live": live, "model": model_name,
               "alert": alert, "label": label, "status": "investigating", "steps": [], "final": None,
               "outcome": None, "evidence": [], "proposed_fix": None, "fix_result": None, "handoff": None,
               "events": [{"t": time.time(), "text": f"Alert: {alert.get('title', '')}"}], "_backend": None}
        with self.lock:
            self.incidents[inc["id"]] = inc
        return inc

    def _event(self, inc, text):
        inc["events"].append({"t": time.time(), "text": text})

    def investigate(self, inc, backend, model):
        inc["_backend"] = backend
        self._event(inc, "Investigation started")
        inv = Investigation(model, ToolRegistry(backend, kb=self.kb, max_chars=settings.max_obs_chars),
                            audit=_StepRecorder(inc, self.audit), max_steps=settings.max_steps,
                            max_seconds=settings.max_seconds, investigation_id=inc["id"])
        res = inv.run(inc["alert"])
        obs = res["observations"]
        for s in inc["steps"]:
            s["output"] = (obs.get(s["obs"]) or "")[:600]
        inc["final"], inc["outcome"] = res["final"], res["outcome"]
        top = ((res["final"] or {}).get("root_causes") or [{}])[0]
        inc["evidence"] = [{"obs": e.get("obs"), "quote": e.get("quote"), "verified": evidence_valid(e, obs)}
                           for e in (top.get("evidence") or []) if isinstance(e, dict)]
        self._event(inc, f"Outcome: {res['outcome']['outcome']} ({res['outcome']['reason']})")
        if res["outcome"]["outcome"] != "diagnosed":
            inc["status"], inc["handoff"] = "needs_engineer", human_summary(res)
            return inc
        try:
            fix = propose(res["final"], res["outcome"])
        except UnsafeFix as e:
            fix = None
            self._event(inc, f"Fix blocked by allow-list: {e}")
        if not fix:
            inc["status"] = "needs_engineer"
            inc["handoff"] = "No safe automatic fix for this diagnosis."
            return inc
        inc["proposed_fix"] = {**fix.to_dict(), "description": fix.describe()}
        inc["status"] = "awaiting_approval"
        self._event(inc, f"Proposed fix: {fix.describe()}")
        return inc

    def approve(self, iid):
        inc = self.incidents[iid]
        if inc["status"] != "awaiting_approval":
            raise ValueError(f"incident is {inc['status']}, not awaiting approval")
        self._event(inc, "Engineer approved the fix")
        if not inc["live"]:
            inc["status"] = "approved_replay"
            self._event(inc, "Replay: approval recorded, nothing applied")
            return inc
        inc["status"] = "fixing"
        threading.Thread(target=self._apply, args=(inc,), daemon=True).start()
        return inc

    def _apply(self, inc):
        from ..remediation.policy import Fix
        f = inc["proposed_fix"]
        fix = Fix(f["action"], f["service"], f.get("replicas"), f.get("reason", ""))
        try:
            rec = self.executor_factory(inc["_backend"], inc["id"]).run(fix, lambda _f: True)
            inc["fix_result"] = {k: rec.get(k) for k in ("result", "recovery_s")}
            inc["status"] = rec["result"]
            self._event(inc, {"recovered": f"Recovered in {rec.get('recovery_s')} s",
                              "rolled_back": "Did not recover; fix undone automatically"}.get(rec["result"], rec["result"]))
        except Exception as e:
            inc["status"] = "fix_failed"
            self._event(inc, f"Fix failed: {e}")

    def reject(self, iid):
        inc = self.incidents[iid]
        if inc["status"] != "awaiting_approval":
            raise ValueError(f"incident is {inc['status']}, not awaiting approval")
        inc["status"] = "rejected"
        self._event(inc, "Engineer rejected the fix; nothing was changed")
        return inc

    def replay(self, snapshot_path, model_name):
        from ..telemetry.base import SnapshotBackend
        b = SnapshotBackend.load(snapshot_path)
        inc = self._new(b.alert(), "replay", False, model_name, label=b.snap.get("label") or None)
        threading.Thread(target=self._safe_investigate, args=(inc, b, model_name), daemon=True).start()
        return inc

    def _safe_investigate(self, inc, backend, model_name):
        try:
            self.investigate(inc, backend, self.model_factory(model_name))
        except Exception as e:
            inc["status"] = "error"
            self._event(inc, f"Investigation failed: {e}")

    # ---------------- watcher ----------------
    def start_watch(self, model_name, interval=15):
        if self.watch_state["running"]:
            return self.watch_state
        self._stop.clear()
        self.watch_state.update(running=True, model=model_name, message="watching")
        self._thread = threading.Thread(target=self._watch_loop, args=(model_name, interval), daemon=True)
        self._thread.start()
        return self.watch_state

    def stop_watch(self):
        self._stop.set()
        self.watch_state.update(running=False, message="stopped")
        return self.watch_state

    def _active(self):
        return any(i["live"] and i["status"] in ("investigating", "awaiting_approval", "fixing") for i in self.incidents.values())

    def _watch_loop(self, model_name, interval):
        backend = self.backend_factory()
        model = self.model_factory(model_name)
        handled_until_clear = False
        while not self._stop.is_set():
            try:
                backend.refresh()
                alert = alerting.detect(backend.probes(), backend.now())
                self.watch_state["last_check"] = time.time()
                if not alert:
                    handled_until_clear = False
                    self.watch_state["message"] = "all clear"
                elif not handled_until_clear and not self._active():
                    self.watch_state["message"] = "investigating"
                    inc = self._new(alert, "watcher", True, model_name)
                    self._safe_investigate(inc, backend, model_name)
                    handled_until_clear = True
                else:
                    self.watch_state["message"] = "incident open"
            except Exception as e:
                self.watch_state["message"] = f"error: {e}"[:200]
            self._stop.wait(interval)

    # ---------------- views ----------------
    @staticmethod
    def public(inc, full=True):
        d = {k: v for k, v in inc.items() if not k.startswith("_")}
        if not full:
            top = ((inc.get("final") or {}).get("root_causes") or [{}])[0]
            d = {k: d[k] for k in ("id", "created", "source", "live", "status", "model")}
            d.update(title=inc["alert"].get("title", ""), service=top.get("service"), category=top.get("category"))
        return d

    def list(self):
        return [self.public(i, full=False) for i in sorted(self.incidents.values(), key=lambda i: -i["created"])]
