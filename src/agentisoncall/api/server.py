"""HTTP API + a small web UI for the on-call engineer.

    pip install -e .[api]
    uvicorn agentisoncall.api.server:app --port 8080
"""
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..agent.loop import Investigation
from ..config import settings
from ..models import get_model
from ..rag.store import get_store
from ..safety.audit import AuditLog
from ..telemetry.base import SnapshotBackend
from ..tools.registry import ToolRegistry

app = FastAPI(title="AgentIsOnCall")
_kb = get_store(settings)
_audit = AuditLog(settings.audit_path, settings.database_url)
_invs: dict[str, dict] = {}
_lock = threading.Lock()
STATIC = Path(__file__).parent / "static"


def _snapshot_dirs():
    return [settings.snapshots_dir, settings.data_dir / "synthetic"]


def _find_snapshot(sid):
    for d in _snapshot_dirs():
        p = d / f"{sid}.json"
        if p.exists():
            return p
    raise HTTPException(404, f"snapshot {sid} not found")


class StartReq(BaseModel):
    snapshot_id: str | None = None
    live: bool = False
    model: str = "large"


class ChatReq(BaseModel):
    question: str


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/snapshots")
def snapshots():
    out = []
    for d in _snapshot_dirs():
        if d.exists():
            out += sorted(p.stem for p in d.glob("*.json"))
    return out


@app.post("/api/investigations")
def start(req: StartReq):
    if req.live:
        from ..telemetry.live import LiveBackend
        backend = LiveBackend()
    elif req.snapshot_id:
        backend = SnapshotBackend.load(_find_snapshot(req.snapshot_id))
    else:
        raise HTTPException(400, "give snapshot_id or live=true")
    try:
        model = get_model(req.model)
    except Exception as e:
        raise HTTPException(400, f"model unavailable: {e}")
    inv = Investigation(model, ToolRegistry(backend, kb=_kb, max_chars=settings.max_obs_chars), audit=_audit,
                        max_steps=settings.max_steps, max_seconds=settings.max_seconds)
    res = inv.run(backend.alert())
    label = getattr(backend, "snap", {}).get("label")
    with _lock:
        _invs[inv.id] = {"inv": inv, "alert": backend.alert(), "label": label, "backend": backend,
                         "live": req.live, "outcome": res["outcome"], "fix_result": None}
    return _view(inv.id, res)


def _view(iid, res=None):
    e = _invs[iid]
    inv = e["inv"]
    res = res or inv.result(0)
    from ..remediation.policy import UnsafeFix, propose
    try:
        fix = propose(inv.final, e.get("outcome") or {})
    except UnsafeFix:
        fix = None
    return {"id": iid, "alert": e["alert"], "final": inv.final, "stop_reason": res["stop_reason"],
            "outcome": e.get("outcome"), "live": e.get("live"), "fix_result": e.get("fix_result"),
            "proposed_fix": {**fix.to_dict(), "description": fix.describe()} if fix else None,
            "steps": res["steps"], "tool_calls": res["tool_calls"], "observations": res["observations"],
            "messages": res["messages"], "label": e["label"]}


@app.get("/api/investigations/{iid}")
def get(iid: str):
    if iid not in _invs:
        raise HTTPException(404)
    return _view(iid)


@app.post("/api/investigations/{iid}/chat")
def chat(iid: str, req: ChatReq):
    if iid not in _invs:
        raise HTTPException(404)
    answer = _invs[iid]["inv"].followup(req.question)
    return {"answer": answer, **_view(iid)}


class FixDecision(BaseModel):
    approve: bool


@app.post("/api/investigations/{iid}/fix")
def decide_fix(iid: str, req: FixDecision):
    """Engineer approves or rejects the proposed fix. Only live investigations can change the cluster."""
    from ..remediation.executor import Executor
    from ..remediation.policy import UnsafeFix, propose
    if iid not in _invs:
        raise HTTPException(404)
    e = _invs[iid]
    try:
        fix = propose(e["inv"].final, e.get("outcome") or {})
    except UnsafeFix as err:
        raise HTTPException(400, f"fix blocked by allow-list: {err}")
    if not fix:
        raise HTTPException(400, "no safe fix for this investigation")
    if req.approve and not e.get("live"):
        raise HTTPException(400, "fixes can only be applied to a live cluster investigation")
    b = e["backend"]
    ex = Executor(probe_fn=lambda: (b.refresh(), b.probes())[1], audit=_audit, investigation_id=iid)
    rec = ex.run(fix, lambda f: req.approve)
    e["fix_result"] = rec
    return _view(iid)


# ======================= Incident console =======================
from .console import IncidentManager  # noqa: E402

_console = IncidentManager(model_factory=get_model, kb=_kb, audit=_audit,
                           backend_factory=lambda: __import__("agentisoncall.telemetry.live", fromlist=["LiveBackend"]).LiveBackend())


class WatchReq(BaseModel):
    model: str = "large"
    interval: int = 15


class ReplayReq(BaseModel):
    snapshot_id: str
    model: str = "large"


@app.get("/console")
def console_page():
    return FileResponse(STATIC / "console.html")


@app.get("/api/incidents")
def incidents():
    return {"incidents": _console.list(), "watch": _console.watch_state}


@app.get("/api/incidents/{iid}")
def incident(iid: str):
    if iid not in _console.incidents:
        raise HTTPException(404)
    return _console.public(_console.incidents[iid])


@app.post("/api/incidents/{iid}/approve")
def incident_approve(iid: str):
    try:
        return _console.public(_console.approve(iid))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/incidents/{iid}/reject")
def incident_reject(iid: str):
    try:
        return _console.public(_console.reject(iid))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/incidents/replay")
def incident_replay(req: ReplayReq):
    return _console.public(_console.replay(_find_snapshot(req.snapshot_id), req.model))


@app.post("/api/watch/start")
def watch_start(req: WatchReq):
    return _console.start_watch(req.model, req.interval)


@app.post("/api/watch/stop")
def watch_stop():
    return _console.stop_watch()
