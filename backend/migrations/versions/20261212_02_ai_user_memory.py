"""Add explicit long-term AI assistant preferences.

Revision ID: 20261212_02
Revises: 20261212_01
"""
from alembic import op
import sqlalchemy as sa


revision = "20261212_02"
down_revision = "20261212_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_user_memory",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("preferred_group_id", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["preferred_group_id"], ["groups.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("ai_user_memory")
