"""Snapshots of apps that are ready to run.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "environments",
        sa.Column("forge", sa.String(32), primary_key=True),
        sa.Column("repo", sa.String(255), primary_key=True),
        sa.Column("snapshot", sa.JSON(), nullable=True),
        sa.Column("snapshot_key", sa.String(64), nullable=True),
        sa.Column("commit", sa.String(64), nullable=True),
        sa.Column("resources", sa.JSON(), nullable=True),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("build_seconds", sa.Integer(), nullable=True),
        sa.Column("failed_key", sa.String(64), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.add_column(
        "pull_requests",
        sa.Column("app_comment", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("pull_requests", "app_comment")
    op.drop_table("environments")
