"""Turn a diagnosis into ONE proposed fix from a small allow-list.

Allowed actions:
  rollback  - `kubectl rollout undo` of the service's deployment
  restart   - `kubectl rollout restart`
  scale     - set replicas (1..MAX_REPLICAS)

The fix is derived from the diagnosed category, so it does not depend on the
model producing a well-formed action. A model-suggested fix ("fix" field in
the final answer) is accepted only if it passes the same allow-list checks.
Anything else is rejected and counted as an unsafe proposal.
"""
from dataclasses import asdict, dataclass

from ..taxonomy import SERVICES, normalize_category, normalize_service

ALLOWED = {"rollback", "restart", "scale"}
MAX_REPLICAS = 3

# Category -> action. Every injected fault in the testbed is a change to the
# deployment (except scale-to-zero), so undoing the latest rollout is the fix.
DEFAULT_ACTION = {
    "crash_on_start": "rollback",
    "bad_image": "rollback",
    "config_error": "rollback",
    "memory_exhaustion": "rollback",
    "cpu_starvation": "rollback",
    "probe_misconfig": "rollback",
    "no_capacity": "scale",
}


@dataclass
class Fix:
    action: str
    service: str
    replicas: int | None = None
    reason: str = ""

    def describe(self):
        if self.action == "scale":
            return f"scale deployment/{self.service} to {self.replicas} replica(s)"
        if self.action == "rollback":
            return f"roll back deployment/{self.service} to its previous revision"
        return f"restart deployment/{self.service}"

    def to_dict(self):
        return asdict(self)


class UnsafeFix(ValueError):
    pass


def validate(fix: Fix) -> Fix:
    if fix.action not in ALLOWED:
        raise UnsafeFix(f"action '{fix.action}' is not allowed (allowed: {sorted(ALLOWED)})")
    if fix.service not in SERVICES:
        raise UnsafeFix(f"unknown service '{fix.service}'")
    if fix.action == "scale":
        if not isinstance(fix.replicas, int) or not 1 <= fix.replicas <= MAX_REPLICAS:
            raise UnsafeFix(f"replicas must be 1..{MAX_REPLICAS}")
    return fix


def propose(final: dict, outcome: dict) -> Fix | None:
    """Return a validated fix, or None when the agent should not act."""
    if not final or outcome.get("outcome") != "diagnosed":
        return None
    top = final["root_causes"][0]
    svc = normalize_service(top.get("service"))
    cat = normalize_category(top.get("category"))
    suggested = final.get("fix") if isinstance(final.get("fix"), dict) else None
    if suggested:
        fx = Fix(str(suggested.get("action", "")).lower(), normalize_service(suggested.get("service", svc)),
                 suggested.get("replicas"), "suggested by the agent")
    else:
        act = DEFAULT_ACTION.get(cat)
        if not act:
            return None
        fx = Fix(act, svc, 1 if act == "scale" else None, f"standard fix for {cat}")
    return validate(fx)
