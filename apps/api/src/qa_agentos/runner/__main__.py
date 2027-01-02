"""``python -m qa_agentos.runner``: run the service, configured by environment variables."""

from __future__ import annotations

import os
import sys

import uvicorn
from pydantic import SecretStr

from qa_agentos.runner.isolation import adopt_orphans, hide_memory
from qa_agentos.runner.service import RunnerService, log


def main() -> None:
    hide_memory()
    adopt_orphans()
    port = int(os.environ.get("RUNNER_PORT", "8100"))
    max_jobs = int(os.environ.get("RUNNER_MAX_JOBS", "4"))
    try:
        service = RunnerService(
            SecretStr(os.environ.pop("RUNNER_TOKEN", "")),
            os.environ.get("EGRESS_PROXY_URL", "http://egress-proxy:3128"),
            max_jobs=max_jobs,
            work_dir=os.environ.get("RUNNER_WORK_DIR", "/work"),
            owns_children=True,
        )
    except ValueError as exc:
        sys.exit(str(exc))
    log("starting", port=port, max_jobs=max_jobs)
    uvicorn.run(
        service,
        host="0.0.0.0",
        port=port,
        lifespan="off",
        access_log=False,
        log_level="warning",
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
