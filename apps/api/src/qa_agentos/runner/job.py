"""``python -m qa_agentos.runner.job``: one job. Reads a ``JobInput`` and writes the result's JSON."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from qa_agentos.execution_contracts import ExecutionRequest, ExecutionResult
from qa_agentos.runner.engine import engines, run_engine
from qa_agentos.runner.files import JobFiles
from qa_agentos.runner.isolation import confine_job
from qa_agentos.runner.protocol import JobInput
from qa_agentos.runner.target import TargetClient


async def _run(job: JobInput) -> ExecutionResult:
    request = ExecutionRequest.from_json(job.request.get_secret_value())
    async with TargetClient(request, job.proxy_url, job.egress_pass) as client:
        return await run_engine(engines()[request.engine], request, client, JobFiles(Path.cwd(), request.limits))


def main() -> None:
    confine_job()
    output = os.dup(1)
    os.dup2(2, 1)  # a stray print must not end up in the result
    try:
        result = asyncio.run(_run(JobInput.model_validate_json(sys.stdin.buffer.read())))
    except Exception as exc:
        # Only the type: the text may contain a credential.
        print(f"job failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
    with os.fdopen(output, "wb") as file:
        file.write(result.to_json().encode("utf-8"))


if __name__ == "__main__":
    main()
