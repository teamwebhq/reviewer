"""A page per pull request with everything the reviewer did.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _pull_request() -> list[sa.Column]:
    return [
        sa.Column("forge", sa.String(32), primary_key=True),
        sa.Column("repo", sa.String(255), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
    ]


def upgrade() -> None:
    op.create_table(
        "report_links",
        *_pull_request(),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("url", sa.Text(), nullable=False),
    )
    op.create_table(
        "report_sections",
        *_pull_request(),
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("head_sha", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "activity",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("forge", sa.String(32), nullable=False),
        sa.Column("repo", sa.String(255), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
    )
    op.create_index("ix_activity_pr", "activity", ["forge", "repo", "number"])


def downgrade() -> None:
    for table in ("activity", "report_sections", "report_links"):
        op.drop_table(table)
