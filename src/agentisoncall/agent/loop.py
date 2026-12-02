"""The think -> act -> observe loop.

Safety limits enforced here (independently of what the model asks for):
step budget, wall-clock budget, a cap on malformed replies, argument
validation against an allow-list of services, duplicate-call short-circuit,
output redaction/truncation (in the registry) and an audit record per step.
"""
import json
import time
import uuid

from ..tools.registry import ToolError
from . import prompts
from .outcome import classify
from .parse import ParseError, parse_step

MAX_FORMAT_ERRORS = 3


class Investigation:
    def __init__(self, model, registry, audit=None, max_steps=15, max_seconds=300.0, investigation_id=None):
        self.model = model
        self.reg = registry
        self.audit = audit
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.id = investigation_id or uuid.uuid4().hex[:12]
        self.system = prompts.system_prompt(max_steps)
        self.messages = []
        self.observations = {}      # obs id -> text (used to verify evidence quotes)
        self.tool_calls = []
        self.steps = 0
        self.format_errors = 0
        self.tokens = {"input": 0, "output": 0}
        self.model_time = 0.0
        self.final = None
        self.stop_reason = None
        self._seen = {}

    # ------------------------------------------------------------------
    def _log(self, kind, **kw):
        if self.audit:
            self.audit.write(self.id, kind, **kw)

    def _ask(self):
        c = self.model.complete(self.system, self.messages)
        self.tokens["input"] += c.input_tokens
        self.tokens["output"] += c.output_tokens
        self.model_time += c.latency_s
        self.messages.append({"role": "assistant", "content": c.text})
        self._log("model", text=c.text[:4000], latency_s=c.latency_s)
        return c.text

    def _observe(self, name, args):
        obs_id = f"obs-{len(self.observations) + 1}"
        key = json.dumps([name, args], sort_keys=True)
        if key in self._seen:
            text = f"(identical to {self._seen[key]}; no new information. Try a different check.)"
            err = True
        else:
            try:
                text, args = self.reg.call(name, args)
                err = False
                self._seen[json.dumps([name, args], sort_keys=True)] = obs_id
                self._seen[key] = obs_id
            except ToolError as e:
                text, err = str(e), True
            except Exception as e:  # backend failure: report to the model, keep going
                text, err = f"tool failed: {type(e).__name__}: {e}"[:500], True
        self.steps += 1
        self.observations[obs_id] = text
        self.tool_calls.append({"obs": obs_id, "tool": name, "args": args, "error": err})
        self._log("tool", obs=obs_id, tool=name, args=args, error=err, chars=len(text))
        self.messages.append({"role": "user", "content": prompts.observation_message(
            obs_id, name, args, text, self.steps, self.max_steps, error=err)})

    # ------------------------------------------------------------------
    def run(self, alert: dict) -> dict:
        t_start = time.time()
        self.messages = [{"role": "user", "content": prompts.alert_message(alert)}]
        self._log("start", alert=alert, model=getattr(self.model, "name", "?"))
        forced = False
        while True:
            text = self._ask()
            try:
                step = parse_step(text)
            except ParseError as e:
                self.format_errors += 1
                if self.format_errors > MAX_FORMAT_ERRORS:
                    self.stop_reason = "format_errors"
                    break
                self.messages.append({"role": "user", "content": f"Invalid reply ({e}). {prompts.PROTOCOL}"})
                continue
            if step["kind"] == "final":
                self.final = step["final"]
                self.stop_reason = "forced_final" if forced else "final"
                break
            if forced:
                self.stop_reason = "budget_exhausted"
                break
            over_steps = self.steps >= self.max_steps
            over_time = time.time() - t_start > self.max_seconds
            if over_steps or over_time:
                forced = True
                self.messages.append({"role": "user", "content":
                    f"{'Tool budget' if over_steps else 'Time budget'} exhausted. Give your final answer now "
                    f"using the \"final\" format, based on the evidence you have."})
                continue
            self._observe(step["action"], step["args"])
        result = self.result(time.time() - t_start)
        result["outcome"] = classify(result)
        self._log("end", stop_reason=self.stop_reason, steps=self.steps, outcome=result["outcome"])
        return result

    def result(self, wall):
        return {"investigation_id": self.id, "final": self.final, "stop_reason": self.stop_reason,
                "steps": self.steps, "format_errors": self.format_errors, "tool_calls": self.tool_calls,
                "observations": self.observations, "messages": self.messages, "system": self.system,
                "tokens": self.tokens, "model_time_s": round(self.model_time, 2), "wall_time_s": round(wall, 2)}

    # ------------------------------------------------------------------
    def followup(self, question: str, max_extra_steps: int = 6) -> str:
        """Multi-turn chat with the engineer after (or during) an investigation."""
        self.messages.append({"role": "user", "content": f"ENGINEER: {question}\n\n{prompts.FOLLOWUP_PROTOCOL}"})
        budget = self.steps + max_extra_steps
        for _ in range(max_extra_steps + MAX_FORMAT_ERRORS + 1):
            text = self._ask()
            try:
                step = parse_step(text, followup=True)
            except ParseError as e:
                self.messages.append({"role": "user", "content": f"Invalid reply ({e}). {prompts.FOLLOWUP_PROTOCOL}"})
                continue
            if step["kind"] == "answer":
                return step["answer"]
            if step["kind"] == "final":
                self.final = step["final"]
                return step["final"].get("summary", "")
            if self.steps >= budget:
                self.messages.append({"role": "user", "content": "Tool budget for this question is used up. Answer now."})
                continue
            self._observe(step["action"], step["args"])
        return "I could not produce an answer within the step budget."
