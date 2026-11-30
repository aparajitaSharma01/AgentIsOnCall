"""Expose AgentIsOnCall's read-only tools over the Model Context Protocol.

Any MCP client (Claude Desktop, Claude Code, an IDE) can then investigate the
testbed with exactly the same tools the agent uses:

    pip install -e .[mcp]
    agentisoncall-mcp                       # live cluster (stdio transport)
    agentisoncall-mcp --snapshot data/snapshots/<id>.json

The agent itself calls the same ToolRegistry in-process, which keeps
evaluation deterministic and avoids a network hop per step.
"""
import argparse

from ..config import settings
from ..rag.store import get_store
from .registry import ToolRegistry


def build(snapshot=None):
    from mcp.server.fastmcp import FastMCP
    if snapshot:
        from ..telemetry.base import SnapshotBackend
        backend = SnapshotBackend.load(snapshot)
    else:
        from ..telemetry.live import LiveBackend
        backend = LiveBackend()
    reg = ToolRegistry(backend, kb=get_store(settings), max_chars=settings.max_obs_chars)
    mcp = FastMCP("agentisoncall")

    def run(name, **args):
        try:
            if hasattr(backend, "refresh"):
                backend.refresh()
            return reg.call(name, {k: v for k, v in args.items() if v is not None})[0]
        except Exception as e:
            return f"error: {e}"

    @mcp.tool()
    def cluster_overview() -> str:
        """Health summary of every service: ready/desired replicas, restarts, pod states, warning events."""
        return run("cluster_overview")

    @mcp.tool()
    def probe_status() -> str:
        """User-facing synthetic probe results per endpoint, before vs during the alert."""
        return run("probe_status")

    @mcp.tool()
    def get_pods(service: str) -> str:
        """Pods of one service with phase, readiness, restarts, state and last termination reason."""
        return run("get_pods", service=service)

    @mcp.tool()
    def get_events(service: str, limit: int = 15) -> str:
        """Recent Kubernetes events for one service."""
        return run("get_events", service=service, limit=limit)

    @mcp.tool()
    def get_deployment(service: str) -> str:
        """Current deployment spec: replicas, image, command, env, resources, readiness probe."""
        return run("get_deployment", service=service)

    @mcp.tool()
    def recent_changes(minutes: int = 60, service: str | None = None) -> str:
        """Rollouts in the last N minutes with field-level diffs and change causes."""
        return run("recent_changes", minutes=minutes, service=service)

    @mcp.tool()
    def query_metric(service: str, metric: str) -> str:
        """One metric (cpu, cpu_throttling, memory, memory_limit_ratio, restarts, ready_replicas), before vs during the alert."""
        return run("query_metric", service=service, metric=metric)

    @mcp.tool()
    def search_logs(service: str, contains: str = "", level: str = "any", limit: int = 20, previous: bool = True) -> str:
        """Search recent log lines of one service (level: any, warn, error)."""
        return run("search_logs", service=service, contains=contains, level=level, limit=limit, previous=previous)

    @mcp.tool()
    def service_dependencies(service: str) -> str:
        """Which services this service calls and which call it."""
        return run("service_dependencies", service=service)

    @mcp.tool()
    def search_knowledge_base(query: str, k: int = 3) -> str:
        """Search runbooks and past postmortems."""
        return run("search_knowledge_base", query=query, k=k)

    return mcp


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--snapshot")
    a = p.parse_args()
    build(a.snapshot).run()


if __name__ == "__main__":
    main()
