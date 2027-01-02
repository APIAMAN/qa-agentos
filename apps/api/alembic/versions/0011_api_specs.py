"""API descriptions and their operations

Revision ID: 0011_api_specs
Revises: 0010_artifact_sensitivity
Create Date: 2027-01-02

Additive: two new tables.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_api_specs"
down_revision: Union[str, None] = "0010_artifact_sensitivity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_specs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("api_version", sa.String(100), nullable=False),
        sa.Column("openapi_version", sa.String(50), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
        sa.Column("schemas", postgresql.JSONB(), nullable=False),
        sa.Column("operation_count", sa.Integer(), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "name", "version", name="uq_api_specs_project_id_name_version"),
    )
    op.create_table(
        "api_operations",
        sa.Column("spec_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("api_specs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("operation_id", sa.String(100), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("path", sa.String(500), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("api_operations")
    op.drop_table("api_specs")
