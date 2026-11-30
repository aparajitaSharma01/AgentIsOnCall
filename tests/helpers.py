import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentisoncall.models.base import Completion, Model  # noqa: E402


class ScriptedModel(Model):
    """Replays a fixed list of replies (cycling the last one)."""
    name = "scripted"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def complete(self, system, messages):
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return Completion(r, 10, 5, 0.0)
