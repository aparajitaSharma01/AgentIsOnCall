"""Setup 1: a plain LLM with the alert and a data dump, no tools, one shot.

The dump contains what an engineer would paste into a chatbot: the overview,
probe results, recent changes, and per service the pods, latest events,
warning/error logs and CPU-throttling / memory-pressure summaries. It is built with the same tool renderers so the
information is identical in form to what the agent can fetch.
"""
import time

from . import prompts
from .parse import ParseError, parse_step

DUMP_CHARS = 30000


def build_dump(registry) -> str:
    parts = []

    def add(name, **args):
        try:
            text, _ = registry.call(name, args)
        except Exception as e:
            text = f"(unavailable: {e})"
        a = ", ".join(f"{k}={v}" for k, v in args.items())
        parts.append(f"### {name}({a})\n{text}")

    add("cluster_overview")
    add("probe_status")
    add("recent_changes", minutes=60)
    for s in registry.b.services():
        add("get_pods", service=s)
        add("get_events", service=s, limit=5)
        add("search_logs", service=s, level="warn", limit=5)
        add("query_metric", service=s, metric="cpu_throttling")
        add("query_metric", service=s, metric="memory_limit_ratio")
    dump = "\n\n".join(parts)
    return dump[:DUMP_CHARS]


def run_baseline(model, registry, alert) -> dict:
    t = time.time()
    dump = build_dump(registry)
    messages = [{"role": "user", "content": prompts.alert_message(alert) + "\n\nobs-0 = monitoring data dump\n" + dump}]
    final, err, tokens, mt = None, None, {"input": 0, "output": 0}, 0.0
    for attempt in range(2):
        c = model.complete(prompts.BASELINE_SYSTEM, messages)
        tokens["input"] += c.input_tokens
        tokens["output"] += c.output_tokens
        mt += c.latency_s
        messages.append({"role": "assistant", "content": c.text})
        try:
            step = parse_step(c.text)
            if step["kind"] == "final":
                final = step["final"]
                break
            err = "model tried to call a tool"
        except ParseError as e:
            err = str(e)
        messages.append({"role": "user", "content": f"Invalid reply ({err}). Reply with the final JSON object only."})
    return {"investigation_id": None, "final": final, "stop_reason": "final" if final else "format_errors",
            "steps": 0, "format_errors": 0 if final else 1, "tool_calls": [], "observations": {"obs-0": dump},
            "messages": messages, "system": prompts.BASELINE_SYSTEM, "tokens": tokens,
            "model_time_s": round(mt, 2), "wall_time_s": round(time.time() - t, 2)}
