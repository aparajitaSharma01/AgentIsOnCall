"""A deterministic, hand-written SRE policy that speaks the agent protocol.

Uses: (1) offline tests of the whole loop without any API, (2) a sanity
"heuristic" reference row in the eval table, showing how far simple rules get.
It is intentionally simple; it is not one of the four research setups.
"""
import json
import re

from .base import Completion, Model

_HDR = re.compile(r"^(obs-\d+) (?:ERROR )?= (\w+)\((.*?)\)$", re.M)
_OV = re.compile(r"^(\S+)\s+ready (\d+)/(\S+)\s+restarts (\d+)\s+pods: (.*?)\s+warning_events: (\d+)", re.M)


def _obs(messages):
    out = []
    for m in messages:
        if m["role"] != "user":
            continue
        h = _HDR.search(m["content"])
        if h:
            body = m["content"][h.end():].rsplit("\n\n[tool calls used", 1)[0].strip("\n")
            out.append({"obs": h.group(1), "tool": h.group(2), "args": h.group(3), "text": body})
    return out


def _line(text, *needles):
    for l in text.splitlines():
        if all(n.lower() in l.lower() for n in needles):
            return l.strip()[:200]
    return None


class RuleBasedModel(Model):
    name = "rules"

    def complete(self, system, messages):
        return Completion(json.dumps(self._decide(messages)))

    def _act(self, thought, action, **args):
        return {"thought": thought, "action": action, "args": args}

    def _final(self, service, category, ev, why, conf=0.7):
        return {"thought": why, "final": {
            "summary": f"{service} looks like the origin ({category}). {why}",
            "root_causes": [{"service": service, "category": category, "confidence": conf,
                             "explanation": why, "evidence": [e for e in ev if e.get("quote")]}],
            "recommended_actions": [f"Roll back or fix the latest change to {service}."]}}

    def _decide(self, messages):
        obs = _obs(messages)
        done = [(o["tool"], o["args"]) for o in obs]
        by = {}
        for o in obs:
            by.setdefault(o["tool"], []).append(o)
        if "cluster_overview" not in by:
            return self._act("Get a health overview first.", "cluster_overview")
        if "recent_changes" not in by:
            return self._act("Check what changed recently.", "recent_changes", minutes=60)
        ov = by["cluster_overview"][0]
        rc = by["recent_changes"][0]
        rows = [(m.group(1), int(m.group(2)), m.group(3), int(m.group(4)), m.group(5)) for m in _OV.finditer(ov["text"])]
        bad = [r for r in rows if r[1] == 0 or r[3] > 0 or r[4] not in ("Running",)]
        if bad:
            svc = bad[0][0]
            ov_line = _line(ov["text"], svc + " ")
            if ("get_pods", f"service={svc}") not in done:
                return self._act(f"{svc} is unhealthy; inspect its pods.", "get_pods", service=svc)
            pods = next(o for o in by["get_pods"] if o["args"] == f"service={svc}")
            if ("get_events", f"service={svc}, limit=15") not in done:
                return self._act(f"Read {svc} events.", "get_events", service=svc)
            evs = next(o for o in by["get_events"] if o["args"].startswith(f"service={svc}"))
            change = _line(rc["text"], svc + " rev")
            ev = [{"obs": ov["obs"], "quote": ov_line}]
            p = pods["text"]
            if "ImagePull" in p or "ErrImagePull" in p:
                return self._final(svc, "bad_image", ev + [{"obs": pods["obs"], "quote": _line(p, "ImagePull") or _line(p, "ErrImagePull")}],
                                   "The new image cannot be pulled.")
            if "OOMKilled" in p:
                return self._final(svc, "memory_exhaustion", ev + [{"obs": pods["obs"], "quote": _line(p, "OOMKilled")}],
                                   "Containers are OOMKilled.")
            if "CrashLoopBackOff" in p or "StartError" in p:
                return self._final(svc, "crash_on_start", ev + [{"obs": pods["obs"], "quote": _line(p, "CrashLoopBackOff")}],
                                   "The container cannot start.")
            if "no pods exist" in p:
                return self._final(svc, "no_capacity", ev + [{"obs": evs["obs"], "quote": _line(evs["text"], "Scaled down")}],
                                   "The deployment has zero replicas.")
            if "ready=False" in p and "Readiness probe failed" in evs["text"]:
                return self._final(svc, "probe_misconfig", ev + [{"obs": evs["obs"], "quote": _line(evs["text"], "Readiness probe failed")}],
                                   "Pods run but never pass readiness.")
            return self._final(svc, "crash_on_start", ev + [{"obs": rc["obs"], "quote": change}], "Unhealthy after a change.", 0.3)
        # Everything is up: suspect a functional change.
        for l in reversed(rc["text"].splitlines()):
            m = re.match(r"^t-(\d+)m\d+s (\S+) rev", l)
            if not m or int(m.group(1)) > 10:
                continue
            svc = m.group(2)
            if "_ADDR" in l:
                return self._final(svc, "config_error", [{"obs": rc["obs"], "quote": l[:200]}],
                                   "A dependency address was changed just before the alert.")
            if '"resources"' in l and "cpu" in l:
                key = ("query_metric", f"service={svc}, metric=cpu_throttling")
                if key not in done:
                    return self._act(f"{svc} CPU limits changed; check throttling.", "query_metric", service=svc, metric="cpu_throttling")
                q = next(o for o in by["query_metric"] if o["args"] == key[1])
                return self._final(svc, "cpu_starvation", [{"obs": rc["obs"], "quote": l[:200]},
                                                           {"obs": q["obs"], "quote": _line(q["text"], "during alert")}],
                                   "CPU limit was lowered and the service is throttled.")
        if "probe_status" not in by:
            return self._act("Nothing obvious; look at the symptom.", "probe_status")
        return self._final("frontend", "config_error", [{"obs": by["probe_status"][0]["obs"],
                                                         "quote": by["probe_status"][0]["text"].splitlines()[0]}],
                           "No clear signal; frontend is the symptom location.", 0.1)
