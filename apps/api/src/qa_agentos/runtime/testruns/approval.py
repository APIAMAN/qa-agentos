"""Approval gate: a person must approve the exact plan before tests may change data in a target."""

from __future__ import annotations

import uuid
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qa_agentos.execution_contracts import Engine, TestPlan
from qa_agentos.models.domain import Approval, Run
from qa_agentos.runtime.events import RunStateManager, commit_and_publish, queue_run_event, utc_now
from qa_agentos.runtime.pubsub import RunEventPayload
from qa_agentos.runtime.testruns.engine import TestEngine, TestTarget
from qa_agentos.runtime.testruns.records import lock_active_run

ACTION_TYPE = "execute_test_plan"
_MAX_LINE = 500


def one_line(text: str) -> str:
    """Text a model or user may have influenced, unable to fake further lines or hide characters."""
    shown = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return shown if len(shown) <= _MAX_LINE else shown[: _MAX_LINE - 1] + "…"


def approval_text(engine: TestEngine, plan: TestPlan, target: TestTarget, payload_hash: str) -> str:
    """Written by code from the fields that will be executed, never by the model."""
    policy = target.policy
    kind = "API" if engine.engine is Engine.HTTP else "browser"
    lines: List[str] = [
        f"Run {len(plan.case_ids)} {kind} test case(s) that may change data in '{one_line(target.name)}'.",
        "",
        f"Addresses: {', '.join(policy.allowed_origins)}",
        f"Methods: {', '.join(method.value for method in policy.allowed_methods)}",
        f"Private network: {'allowed' if policy.allow_private_network else 'not allowed'}",
        "",
        "Test cases:",
        *(f"{i}. {case_id}: {one_line(engine.describe_case(plan, case_id))}" for i, case_id in enumerate(plan.case_ids, 1)),
        "",
        f"Plan fingerprint: {payload_hash}",
    ]
    return "\n".join(lines)


async def require_approval(
    session: AsyncSession, run: Run, attempt: int, payload_hash: str, text: str
) -> Optional[uuid.UUID]:
    """Id of the approval of exactly this payload, or ``None`` after making the run wait for it.

    Safe to repeat: the graph runs the gate again after every pause. Only an approval with this
    ``payload_hash`` counts. Approvals created through the API have none, so they never open the gate.
    """
    await lock_active_run(session, run, attempt)
    approval = (
        await session.execute(
            select(Approval)
            .where(Approval.run_id == run.id, Approval.payload_hash == payload_hash)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if approval is not None and approval.status == "approved":
        approval_id = approval.id
        await session.commit()
        return approval_id
    if approval is not None and approval.status != "pending":
        # Rejecting or closing an approval ends its run, so an active run cannot have one.
        raise RuntimeError(f"Approval {approval.id} is '{approval.status}', but its run is still active")

    if run.status != "waiting_for_approval":
        await RunStateManager(session, run).transition_to(
            "waiting_for_approval",
            payload={"action_type": ACTION_TYPE, "payload_hash": payload_hash},
            expected_attempt=attempt,
        )
    if approval is None:
        approval = Approval(
            id=uuid.uuid4(),
            run_id=run.id,
            action_type=ACTION_TYPE,
            prompt_text=text,
            status="pending",
            payload_hash=payload_hash,
            created_at=utc_now(),
        )
        session.add(approval)
        await session.flush()
        queue_run_event(
            session,
            RunEventPayload(
                event="approval.created",
                run_id=str(run.id),
                project_id=str(run.project_id),
                timestamp=approval.created_at.isoformat(),
                data={
                    "approval_id": str(approval.id),
                    "action_type": ACTION_TYPE,
                    "prompt_text": text,
                    "status": "pending",
                },
            ),
        )
    await commit_and_publish(session)
    return None
