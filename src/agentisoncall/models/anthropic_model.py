"""Large external model: Claude via the Anthropic API (`pip install anthropic`)."""
import time

from .base import Completion, Model


class AnthropicModel(Model):
    def __init__(self, model: str, max_tokens: int = 1500, temperature: float = 0.0):
        import anthropic
        self.client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.model = model
        self.name = model
        self.max_tokens = max_tokens
        self.temperature = temperature

    def complete(self, system, messages):
        # Prompt caching: the system prompt and the growing transcript are re-sent on every
        # step, so mark them cacheable. Cuts cost and latency a lot on 8-15 step runs.
        sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        msgs = [dict(m) for m in messages]
        if msgs:
            msgs[-1]["content"] = [{"type": "text", "text": msgs[-1]["content"], "cache_control": {"type": "ephemeral"}}]
        t = time.time()
        for attempt in range(5):
            try:
                r = self.client.messages.create(model=self.model, system=sys_blocks, messages=msgs,
                                                max_tokens=self.max_tokens, temperature=self.temperature)
                break
            except Exception as e:  # rate limits / overloads: back off and retry
                if attempt == 4 or "rate" not in str(e).lower() and "overloaded" not in str(e).lower():
                    raise
                time.sleep(2 ** attempt * 3)
        text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        u = r.usage
        inp = u.input_tokens + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        return Completion(text, inp, u.output_tokens, time.time() - t)
