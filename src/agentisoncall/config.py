"""All configuration comes from environment variables (see .env.example)."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name, default):
    return os.environ.get(name, default)


ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Settings:
    namespace: str = field(default_factory=lambda: _env("AGENTISONCALL_NAMESPACE", "boutique"))
    # Read-only kubeconfig used by the agent's tools; the fault injector uses your normal one.
    agent_kubeconfig: str = field(default_factory=lambda: _env("AGENTISONCALL_AGENT_KUBECONFIG", ""))
    # Write identity for approved fixes only (testbed/rbac-remediator.yaml). Empty = current kubectl context.
    remediator_kubeconfig: str = field(default_factory=lambda: _env("AGENTISONCALL_REMEDIATOR_KUBECONFIG", ""))
    prometheus_url: str = field(default_factory=lambda: _env("PROMETHEUS_URL", "http://localhost:9090"))
    loki_url: str = field(default_factory=lambda: _env("LOKI_URL", ""))  # optional

    large_model: str = field(default_factory=lambda: _env("AGENTISONCALL_LARGE_MODEL", "claude-sonnet-5-5"))
    small_base_url: str = field(default_factory=lambda: _env("AGENTISONCALL_SMALL_BASE_URL", "http://localhost:8000/v1"))
    small_base_model: str = field(default_factory=lambda: _env("AGENTISONCALL_SMALL_MODEL", "Qwen/Qwen2.5-7B-Instruct"))
    small_ft_model: str = field(default_factory=lambda: _env("AGENTISONCALL_SMALL_FT_MODEL", "agentisoncall-lora"))

    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", ""))  # postgres w/ pgvector; optional
    data_dir: Path = field(default_factory=lambda: Path(_env("AGENTISONCALL_DATA_DIR", str(ROOT / "data"))))
    kb_dir: Path = field(default_factory=lambda: Path(_env("AGENTISONCALL_KB_DIR", str(ROOT / "kb"))))

    # Safety limits for one investigation
    max_steps: int = field(default_factory=lambda: int(_env("AGENTISONCALL_MAX_STEPS", "15")))
    max_seconds: float = field(default_factory=lambda: float(_env("AGENTISONCALL_MAX_SECONDS", "300")))
    max_obs_chars: int = field(default_factory=lambda: int(_env("AGENTISONCALL_MAX_OBS_CHARS", "3000")))
    window_minutes: int = field(default_factory=lambda: int(_env("AGENTISONCALL_WINDOW_MINUTES", "15")))

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def trajectories_dir(self) -> Path:
        return self.data_dir / "trajectories"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"


settings = Settings()
