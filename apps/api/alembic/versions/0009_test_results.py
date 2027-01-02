"""Test executions and the results of their cases

Revision ID: 0009_test_results
Revises: 0008_test_targets
Create Date: 2027-01-02

Additive: two new tables. Nothing to copy: no worker had a test engine before this.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_test_results"
down_revision: Union[str, None] = "0008_test_targets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "test_executions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", UUID, sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("engine", sa.String(32), nullable=False),
        sa.Column("target_id", UUID, nullable=False),
        sa.Column("target_name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("verdict", sa.String(32), nullable=True),
        sa.Column("error", postgresql.JSONB(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_test_executions_project_id", "test_executions", ["project_id"])
    op.create_index("ix_test_executions_run_id", "test_executions", ["run_id"])
    op.create_table(
        "test_case_results",
        sa.Column(
            "execution_id", UUID, sa.ForeignKey("test_executions.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("case_id", sa.String(128), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("failure", postgresql.JSONB(), nullable=True),
        sa.Column("assertions", postgresql.JSONB(), nullable=False),
        sa.Column("retries", sa.Integer(), nullable=False),
        sa.Column("repairs", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("test_case_results")
    op.drop_table("test_executions")
