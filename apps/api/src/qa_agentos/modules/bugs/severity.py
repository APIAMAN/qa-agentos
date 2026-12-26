"""Bug severity from the facts the model reports (output transform ``bug_severity``).

The model says what happened (``urgent_harm``, ``user_flow``, ``user_outcome``); these rules turn it
into a severity, so the same facts always give the same severity. The model never names one.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from qa_agentos.models.domain import Run, RunStep
from qa_agentos.modules.bugs.service import LOG_PARSE_NODE_PREFIX
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def severity_from_facts(facts: Mapping[str, Any], error_count: Optional[int]) -> str:
    """First matching rule wins. ``error_count`` comes from the parser; ``None`` = no log was parsed."""
    if facts["urgent_harm"] != "none":
        return "critical"
    if error_count == 0:
        return "low"
    if facts["user_outcome"] == "failed" and facts["user_flow"] == "core":
        return "high"
    return "medium"  # a reduced or slow result, or a failure outside the core flows


async def parsed_error_count(db: AsyncSession, run: Run) -> Optional[int]:
    """Highest ``error_count`` among this run's successful ``log.parse`` calls."""
    with db.no_autoflush:  # do not lock the run row for a read (see BugStore.prepare)
        outputs = (
            await db.execute(
                select(RunStep.output_data).where(
                    RunStep.run_id == run.id,
                    RunStep.step_type == "tool_call",
                    RunStep.node.like(f"{LOG_PARSE_NODE_PREFIX}%"),
                    RunStep.status == "succeeded",
                )
            )
        ).scalars()
        counts = [int(o["error_count"]) for o in outputs if o and o.get("error_count") is not None]
    return max(counts) if counts else None


async def add_bug_severity(db: AsyncSession, run: Run, output: Mapping[str, Any]) -> Dict[str, Any]:
    return {**output, "severity": severity_from_facts(output, await parsed_error_count(db, run))}
