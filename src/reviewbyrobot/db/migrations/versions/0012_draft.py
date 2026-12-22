"""Remember how writing a repository's .reviewer.yml went.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("environments", sa.Column("draft", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("environments", "draft")
