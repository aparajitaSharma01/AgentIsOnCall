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
        _invs[inv.id] = {"inv": inv, "alert": backend.alert(), "label": label}
    return _view(inv.id, res)


def _view(iid, res=None):
    e = _invs[iid]
    inv = e["inv"]
    res = res or inv.result(0)
    return {"id": iid, "alert": e["alert"], "final": inv.final, "stop_reason": res["stop_reason"],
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
