"""Robustly pull the protocol JSON object out of a model reply."""
import json
import re

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


class ParseError(ValueError):
    pass


def extract_json(text: str) -> dict:
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    dec = json.JSONDecoder()
    for c in candidates:
        for i, ch in enumerate(c):
            if ch != "{":
                continue
            try:
                obj, _ = dec.raw_decode(c[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    raise ParseError("no JSON object found")


def parse_step(text: str, followup: bool = False) -> dict:
    """Return {"kind": "action"|"final"|"answer", ...} or raise ParseError."""
    obj = extract_json(text)
    thought = str(obj.get("thought", ""))
    if "final" in obj:
        fin = obj["final"]
        if not isinstance(fin, dict) or not isinstance(fin.get("root_causes"), list) or not fin["root_causes"]:
            raise ParseError('"final" must contain a non-empty "root_causes" list')
        for rc in fin["root_causes"]:
            if not isinstance(rc, dict) or "service" not in rc or "category" not in rc:
                raise ParseError('each root cause needs "service" and "category"')
            rc.setdefault("evidence", [])
        return {"kind": "final", "thought": thought, "final": fin}
    if followup and "answer" in obj:
        return {"kind": "answer", "thought": thought, "answer": str(obj["answer"])}
    if "action" in obj:
        args = obj.get("args") or {}
        if not isinstance(args, dict):
            raise ParseError('"args" must be an object')
        return {"kind": "action", "thought": thought, "action": str(obj["action"]), "args": args}
    raise ParseError('reply must contain "action" or "final"' + (' or "answer"' if followup else ""))
