"""Model interface: every backend turns (system, messages) into one text reply.

All models speak the same plain-text JSON action protocol (see agent/prompts.py)
rather than provider-native tool calling. That keeps trajectories identical
across providers, which is what makes distilling Claude's runs into a small
open model straightforward.
"""
from dataclasses import dataclass


@dataclass
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0


class Model:
    name = "model"

    def complete(self, system: str, messages: list) -> Completion:
        raise NotImplementedError
