"""What became of each finding.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "findings", sa.Column("status", sa.String(16), nullable=False, server_default="open")
    )
    op.add_column("findings", sa.Column("dismissed_because", sa.Text(), nullable=True))
    op.add_column("findings", sa.Column("fixed_in", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("findings", "fixed_in")
    op.drop_column("findings", "dismissed_because")
    op.drop_column("findings", "status")
