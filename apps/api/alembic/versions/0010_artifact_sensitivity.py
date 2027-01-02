"""Mark sensitive artifacts and keep their content type

Revision ID: 0010_artifact_sensitivity
Revises: 0009_test_results
Create Date: 2027-01-02

Additive. Existing artifacts are uploads, run outputs and reports, so none of them is sensitive.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_artifact_sensitivity"
down_revision: Union[str, None] = "0009_test_results"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("sensitive", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("artifacts", sa.Column("content_type", sa.String(100), nullable=True))


def downgrade() -> None:
    op.drop_column("artifacts", "content_type")
    op.drop_column("artifacts", "sensitive")
