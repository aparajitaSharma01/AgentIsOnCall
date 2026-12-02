"""Decide what happens after an investigation: one of three outcomes.

* diagnosed     - the top root cause is backed by at least one verified quote
                  and stated with confidence >= MIN_CONFIDENCE: propose a fix.
* needs_review  - the agent answered, but its evidence did not verify or it is
                  unsure: hand the findings to a human instead of acting.
* escalated     - the agent ran out of budget or could not produce an answer:
                  page the on-call engineer with a summary of what was checked.
"""
from ..eval.score import evidence_valid

MIN_CONFIDENCE = 0.5


def _conf(rc):
    try:
        return float(rc.get("confidence", 1.0))
    except (TypeError, ValueError):
        return 1.0


def classify(result: dict) -> dict:
    final = result.get("final") or {}
    rcs = final.get("root_causes") or []
    if not rcs:
        return {"outcome": "escalated", "reason": f"no diagnosis ({result.get('stop_reason')})"}
    top = rcs[0]
    obs = result.get("observations", {})
    verified = [e for e in (top.get("evidence") or []) if isinstance(e, dict) and evidence_valid(e, obs)]
    if not verified:
        return {"outcome": "needs_review", "reason": "no quote for the top cause matched tool output"}
    if _conf(top) < MIN_CONFIDENCE:
        return {"outcome": "needs_review", "reason": f"low confidence ({_conf(top):.2f})"}
    return {"outcome": "diagnosed", "reason": f"{len(verified)} verified quote(s)"}


def human_summary(result: dict, max_calls: int = 15) -> str:
    """Short hand-off note for an engineer when the agent does not act."""
    oc = result.get("outcome") or classify(result)
    lines = [f"Outcome: {oc['outcome']} - {oc['reason']}"]
    final = result.get("final") or {}
    for i, rc in enumerate((final.get("root_causes") or [])[:3], 1):
        lines.append(f"  suspect {i}: {rc.get('service')} / {rc.get('category')} (confidence {rc.get('confidence')})")
    calls = result.get("tool_calls", [])[:max_calls]
    if calls:
        lines.append("Checked: " + ", ".join(
            f"{c['tool']}({', '.join(f'{k}={v}' for k, v in c['args'].items())})" for c in calls))
    return "\n".join(lines)
