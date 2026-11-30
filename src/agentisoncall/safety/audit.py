"""Append-only audit log of every model step and tool call (JSONL; optional Postgres)."""
import json
import threading
import time
from pathlib import Path

_lock = threading.Lock()


class AuditLog:
    def __init__(self, path: Path | None, database_url: str = ""):
        self.path = Path(path) if path else None
        self.db = None
        if database_url:
            try:
                import psycopg
                self.db = psycopg.connect(database_url, autocommit=True)
                self.db.execute("CREATE TABLE IF NOT EXISTS audit (id bigserial primary key, ts double precision, "
                                "investigation text, kind text, payload jsonb)")
            except Exception:
                self.db = None

    def write(self, investigation: str, kind: str, **payload):
        rec = {"ts": time.time(), "investigation": investigation, "kind": kind, **payload}
        if self.path:
            with _lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a") as f:
                    f.write(json.dumps(rec, default=str) + "\n")
        if self.db:
            self.db.execute("INSERT INTO audit (ts, investigation, kind, payload) VALUES (%s,%s,%s,%s)",
                            (rec["ts"], investigation, kind, json.dumps(payload, default=str)))
