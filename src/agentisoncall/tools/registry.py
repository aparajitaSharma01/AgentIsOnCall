"""The agent's read-only tools.

Each tool takes validated arguments, reads from a TelemetryBackend (live or
snapshot), and returns compact text. Times are shown relative to "now"
(e.g. t-3m05s) so the model reasons about ordering instead of epoch numbers.
Every output is redacted and truncated before the model sees it.
"""
import json
import re
import statistics

from ..safety.redact import redact
from ..taxonomy import DEPENDENCIES, normalize_service
from ..telemetry.base import METRICS

TOOL_SPECS = [
    {"name": "cluster_overview", "description": "Health summary of every service: ready/desired replicas, restarts, pod states, recent warning events.",
     "params": {}},
    {"name": "probe_status", "description": "User-facing synthetic probe results per endpoint (home, product, add_to_cart, view_cart, checkout): success rate and latency before vs during the alert.",
     "params": {}},
    {"name": "get_pods", "description": "Pods of one service with phase, readiness, restart count, current state/reason and last termination reason.",
     "params": {"service": {"type": "string", "required": True}}},
    {"name": "get_events", "description": "Recent Kubernetes events (scheduling, pulls, probe failures, back-offs, scaling) for one service.",
     "params": {"service": {"type": "string", "required": True}, "limit": {"type": "integer", "default": 15}}},
    {"name": "get_deployment", "description": "Current deployment spec of one service: replicas, image, command, env vars, resource requests/limits, readiness probe.",
     "params": {"service": {"type": "string", "required": True}}},
    {"name": "recent_changes", "description": "Deployment history: rollouts in the last N minutes across all services (or one), with field-level diffs and change causes.",
     "params": {"minutes": {"type": "integer", "default": 60}, "service": {"type": "string"}}},
    {"name": "query_metric", "description": "One metric for one service, summarized before vs after the alert started. Metrics: " +
     ", ".join(f"{k} ({v})" for k, v in METRICS.items()),
     "params": {"service": {"type": "string", "required": True}, "metric": {"type": "string", "required": True, "enum": list(METRICS)}}},
    {"name": "search_logs", "description": "Search recent log lines of one service. Optional substring filter and level (error, warn, any). Identical lines are collapsed with a count. Set previous=true to include logs from crashed (previous) containers.",
     "params": {"service": {"type": "string", "required": True}, "contains": {"type": "string", "default": ""},
                "level": {"type": "string", "default": "any", "enum": ["any", "warn", "error"]},
                "limit": {"type": "integer", "default": 20}, "previous": {"type": "boolean", "default": True}}},
    {"name": "service_dependencies", "description": "Which services this service calls, and which services call it.",
     "params": {"service": {"type": "string", "required": True}}},
    {"name": "search_knowledge_base", "description": "Search runbooks and past postmortems for guidance. Use a short description of the symptom or suspected cause.",
     "params": {"query": {"type": "string", "required": True}, "k": {"type": "integer", "default": 3}}},
]
SPEC_BY_NAME = {t["name"]: t for t in TOOL_SPECS}


class ToolError(Exception):
    pass


def rel(t, now):
    if t is None:
        return "t?"
    d = int(round(now - t))
    sign = "-" if d >= 0 else "+"
    d = abs(d)
    return f"t{sign}{d // 60}m{d % 60:02d}s"


class ToolRegistry:
    def __init__(self, backend, kb=None, max_chars=3500):
        self.b = backend
        self.kb = kb
        self.max_chars = max_chars

    # ---------------------------------------------------------------- dispatch
    def validate(self, name, args):
        if name not in SPEC_BY_NAME:
            raise ToolError(f"unknown tool '{name}'. Valid tools: {', '.join(SPEC_BY_NAME)}")
        spec = SPEC_BY_NAME[name]["params"]
        args = dict(args or {})
        for k in list(args):
            if k not in spec:
                args.pop(k)  # ignore extras rather than failing the whole step
        out = {}
        for p, ps in spec.items():
            if p not in args or args[p] in (None, ""):
                if ps.get("required"):
                    raise ToolError(f"missing required argument '{p}' for {name}")
                if "default" in ps:
                    out[p] = ps["default"]
                continue
            v = args[p]
            try:
                if ps["type"] == "integer":
                    v = max(1, min(int(v), 200))
                elif ps["type"] == "boolean":
                    v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
                else:
                    v = str(v)[:200]
            except (TypeError, ValueError):
                raise ToolError(f"argument '{p}' of {name} must be {ps['type']}")
            if p == "service":
                v = normalize_service(v)
                if v not in self.b.services():
                    raise ToolError(f"unknown service '{v}'. Valid: {', '.join(self.b.services())}")
            if "enum" in ps and v not in ps["enum"]:
                raise ToolError(f"'{p}' must be one of {ps['enum']}")
            out[p] = v
        return out

    def call(self, name, args):
        args = self.validate(name, args)
        text = getattr(self, f"_t_{name}")(**args)
        text = redact(text)
        if len(text) > self.max_chars:
            text = text[: self.max_chars] + f"\n... [truncated {len(text) - self.max_chars} chars]"
        return text, args

    # ---------------------------------------------------------------- tools
    def _t_cluster_overview(self):
        now = self.b.now()
        rows = []
        for s in self.b.services():
            d = self.b.deployment(s)
            pods = self.b.pods(s)
            states = ", ".join(sorted({(p["reason"] or p["phase"]) for p in pods})) or "no pods"
            warns = sum(1 for e in self.b.events(s) if e["type"] == "Warning")
            rows.append(f"{s:<22} ready {d.get('ready_replicas', 0)}/{d.get('replicas', '?')}  "
                        f"restarts {sum(p['restarts'] for p in pods):<3} pods: {states:<20} warning_events: {warns}")
        return f"now = t-0m00s\n" + "\n".join(rows)

    def _t_probe_status(self):
        now = self.b.now()
        a = self.b.alert()
        start = a.get("started_at", now - 120)
        lines = [f"alert: {a.get('title', '')} (started {rel(start, now)})"]
        for ep, series in self.b.probes().items():
            before = [p for p in series if p[0] < start]
            after = [p for p in series if p[0] >= start]

            def summ(xs):
                if not xs:
                    return "no data"
                ok = sum(p[1] for p in xs) / len(xs)
                lat = sorted(p[2] for p in xs)
                return f"success {ok:.0%}, p50 {lat[len(lat) // 2]:.0f}ms, max {lat[-1]:.0f}ms"
            lines.append(f"{ep:<12} before: {summ(before):<40} during: {summ(after)}")
        return "\n".join(lines)

    def _t_get_pods(self, service):
        pods = self.b.pods(service)
        if not pods:
            return f"{service}: no pods exist."
        return "\n".join(f"{p['name']}  phase={p['phase']} ready={p['ready']} restarts={p['restarts']} "
                         f"state={p['state']}{'(' + p['reason'] + ')' if p['reason'] else ''}"
                         f"{' last_termination=' + p['last_termination_reason'] if p['last_termination_reason'] else ''}"
                         for p in pods)

    def _t_get_events(self, service, limit=15):
        now = self.b.now()
        evs = self.b.events(service)[-limit:]
        if not evs:
            return f"{service}: no events in the window."
        return "\n".join(f"{rel(e['time'], now)} {e['type']:<7} {e['reason']:<17} {e['object']}: {e['message']}"
                         f"{' (x' + str(e['count']) + ')' if e.get('count', 1) > 1 else ''}" for e in evs)

    def _t_get_deployment(self, service):
        d = self.b.deployment(service)
        if not d:
            return f"{service}: no deployment found."
        return json.dumps(d, indent=1)

    def _t_recent_changes(self, minutes=60, service=None):
        now = self.b.now()
        rs = [r for r in self.b.rollouts() if (r["time"] or now) >= now - minutes * 60
              and (not service or r["service"] == service)]
        if not rs:
            return f"No rollouts in the last {minutes} minutes" + (f" for {service}." if service else ".")
        return "\n".join(f"{rel(r['time'], now)} {r['service']} rev {r['revision']} cause=\"{r['change_cause']}\" "
                         f"diff={json.dumps(r['diff'])}" for r in rs)

    def _t_query_metric(self, service, metric):
        now = self.b.now()
        series = self.b.metric(service, metric)
        if not series:
            return f"{service} {metric}: no data in the window (the container may not be running)."
        start = self.b.alert().get("started_at", now - 120)
        before = [v for t, v in series if t < start]
        after = [v for t, v in series if t >= start]

        def s(xs):
            return f"mean {statistics.fmean(xs):.3g}, max {max(xs):.3g}" if xs else "no data"
        last_t, last_v = series[-1]
        step = max(1, len(series) // 10)
        pts = " ".join(f"{rel(t, now)}={v:.3g}" for t, v in series[::step])
        return (f"{service} {metric} ({METRICS[metric]})\nbefore alert: {s(before)}\nduring alert: {s(after)}\n"
                f"last sample {rel(last_t, now)}: {last_v:.3g}\nsamples: {pts}")

    def _t_search_logs(self, service, contains="", level="any", limit=20, previous=True):
        now = self.b.now()
        lines = self.b.logs(service)
        if not previous:
            lines = [l for l in lines if not l.get("previous")]
        if contains:
            lines = [l for l in lines if contains.lower() in l["line"].lower()]
        if level != "any":
            lines = [l for l in lines if _level(l["line"]) in ({"error"} if level == "error" else {"error", "warn"})]
        if not lines:
            return f"{service}: no matching log lines in the window."
        groups = {}
        for l in lines:
            key = re.sub(r"\d+", "#", l["line"])
            g = groups.setdefault(key, {"n": 0, "first": l, "last": l})
            g["n"] += 1
            g["last"] = l
        ordered = sorted(groups.values(), key=lambda g: g["last"]["time"] or 0)[-limit:]
        out = [f"{len(lines)} matching lines, {len(groups)} distinct (showing {len(ordered)} most recent):"]
        for g in ordered:
            tag = " [previous container]" if g["last"].get("previous") else ""
            span = (f"{rel(g['first']['time'], now)}..{rel(g['last']['time'], now)} x{g['n']}" if g["n"] > 1
                    else rel(g["last"]["time"], now))
            out.append(f"{span}{tag} {g['last']['line'][:400]}")
        return "\n".join(out)

    def _t_service_dependencies(self, service):
        calls = DEPENDENCIES.get(service, [])
        callers = [c for c, d in DEPENDENCIES.items() if service in d]
        return f"{service} calls: {', '.join(calls) or 'nothing'}\n{service} is called by: {', '.join(callers) or 'nothing (entry point)'}"

    def _t_search_knowledge_base(self, query, k=3):
        if not self.kb:
            return "Knowledge base is not available."
        hits = self.kb.search(query, k=k)
        if not hits:
            return "No relevant documents."
        return "\n\n".join(f"[{h['source']} > {h['title']}] (score {h['score']:.2f})\n{h['text'][:900]}" for h in hits)


def _level(line: str) -> str:
    l = line.lower()
    if '"severity": "error"' in l or '"severity":"error"' in l or "fail:" in l or "exception" in l or "panic" in l or " error " in l:
        return "error"
    if "warn" in l:
        return "warn"
    return "info"


def tool_catalog_text() -> str:
    lines = []
    for t in TOOL_SPECS:
        ps = ", ".join(f"{p}{'' if v.get('required') else '?'}: {v['type']}" + (f" one of {v['enum']}" if "enum" in v else "")
                       for p, v in t["params"].items())
        lines.append(f"- {t['name']}({ps}): {t['description']}")
    return "\n".join(lines)
