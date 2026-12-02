"""Small private model: any OpenAI-compatible server (vLLM, llama.cpp, Ollama).

Uses only the standard library so the eval harness runs anywhere.
With vLLM + `--enable-lora`, the base model and the LoRA adapter are served
by the same process under different model names.
"""
import json
import time
import urllib.request

from .base import Completion, Model


class OpenAICompatModel(Model):
    def __init__(self, base_url: str, model: str, api_key: str = "EMPTY", max_tokens: int = 2000,
                 temperature: float = 0.0, timeout: float = 180):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.name = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout

    def complete(self, system, messages):
        body = {"model": self.model, "temperature": self.temperature, "max_tokens": self.max_tokens,
                "messages": [{"role": "system", "content": system}] + messages}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
        t = time.time()
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read())
        u = data.get("usage", {})
        return Completion(data["choices"][0]["message"]["content"] or "", u.get("prompt_tokens", 0),
                          u.get("completion_tokens", 0), time.time() - t)
