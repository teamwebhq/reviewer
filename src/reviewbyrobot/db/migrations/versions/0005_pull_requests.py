"""What we did to each pull request by ourselves.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pull_requests",
        sa.Column("forge", sa.String(32), primary_key=True),
        sa.Column("repo", sa.String(255), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("covered_head", sa.String(64), nullable=True),
        sa.Column("automatic_fixes", sa.Integer(), nullable=False),
        sa.Column("conflict_tried_head", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("pull_requests")
