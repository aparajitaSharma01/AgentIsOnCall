"""Score one investigation against the injected ground truth."""
import re

from ..taxonomy import normalize_category, normalize_service


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def evidence_valid(item, observations) -> bool:
    """A quote counts only if it appears verbatim (modulo whitespace/case) in the cited observation."""
    q = _norm(item.get("quote"))
    obs = observations.get(str(item.get("obs", "")).strip())
    if obs is None or len(q) < 8:
        return False
    return q.strip('"\'') in _norm(obs)


def score(result: dict, label: dict) -> dict:
    final = result.get("final") or {}
    rcs = final.get("root_causes") or []
    want = (normalize_service(label["service"]), normalize_category(label["category"]))
    ranked = [(normalize_service(rc.get("service")), normalize_category(rc.get("category"))) for rc in rcs[:3]]
    obs = result.get("observations", {})
    ev_items = [e for rc in rcs[:3] for e in (rc.get("evidence") or []) if isinstance(e, dict)]
    ev_ok = [evidence_valid(e, obs) for e in ev_items]
    top_ev = [evidence_valid(e, obs) for e in (rcs[0].get("evidence") or [] if rcs else []) if isinstance(e, dict)]
    return {
        "answered": bool(rcs),
        "top1": bool(ranked) and ranked[0] == want,
        "top3": want in ranked,
        "service_top1": bool(ranked) and ranked[0][0] == want[0],
        "category_top1": bool(ranked) and ranked[0][1] == want[1],
        "evidence_items": len(ev_items),
        "evidence_valid_rate": (sum(ev_ok) / len(ev_ok)) if ev_ok else 0.0,
        "grounded": bool(top_ev) and any(top_ev),   # top-1 cause backed by at least one verified quote
        "steps": result.get("steps", 0),
        "wall_time_s": result.get("wall_time_s", 0.0),
        "model_time_s": result.get("model_time_s", 0.0),
        "input_tokens": result.get("tokens", {}).get("input", 0),
        "output_tokens": result.get("tokens", {}).get("output", 0),
        "stop_reason": result.get("stop_reason"),
    }
