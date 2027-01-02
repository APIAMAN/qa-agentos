"""Approvals: hash of the exact content that was approved

Revision ID: 0007_approval_payload_hash
Revises: 0006_m3_bug_embedding_index
Create Date: 2027-01-02

Additive: one nullable column and one partial unique index, no data change. Existing approvals and
those created through the API keep ``payload_hash`` NULL and are not covered by the index, so a run
can still have several of them.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_approval_payload_hash"
down_revision: Union[str, None] = "0006_m3_bug_embedding_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "uq_approvals_run_id_payload_hash"


def upgrade() -> None:
    op.add_column("approvals", sa.Column("payload_hash", sa.String(64), nullable=True))
    op.create_index(
        INDEX,
        "approvals",
        ["run_id", "payload_hash"],
        unique=True,
        postgresql_where=sa.text("payload_hash IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="approvals")
    op.drop_column("approvals", "payload_hash")
