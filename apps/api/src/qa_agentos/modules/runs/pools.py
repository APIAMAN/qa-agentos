"""Worker pools: which Hatchet task executes a run.

Each pool has its own Hatchet task, so a worker process can serve only some of them
(``WORKER_POOLS``) and long browser jobs cannot take the slots of agent runs.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

AGENT_POOL = "agent"
API_POOL = "api"
BROWSER_POOL = "browser"

#: Agent kinds with their own pool. Every other kind runs in the agent pool.
POOL_BY_KIND: Mapping[str, str] = {
    "api_test": API_POOL,
    "browser_test": BROWSER_POOL,
}


def pool_for_run(resolved_agent: Optional[Mapping[str, Any]]) -> str:
    """Pool of a run, from the agent snapshot taken when it was created.

    Runs created before the snapshot had a ``kind`` belong to the agent pool.
    """
    return POOL_BY_KIND.get(str((resolved_agent or {}).get("kind") or ""), AGENT_POOL)
