"""Add indexes for active API query shapes.

Revision ID: 20261212_01
Revises: 20261110_01
"""
from alembic import op
import sqlalchemy as sa


revision = "20261212_01"
down_revision = "20261110_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_join_requests_group_status_created",
        "join_requests",
        ["group_id", "status", "created_at"],
    )
    op.create_index(
        "ix_expenses_active_group_date",
        "expenses",
        ["group_id", "expense_date", "created_at"],
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_settlements_group_created",
        "settlements",
        ["group_id", "created_at"],
    )
    op.create_index(
        "ix_notifications_user_created",
        "notifications",
        ["user_id", "created_at"],
    )
    op.create_index(
        "ix_recurring_autopays_status_next_date",
        "recurring_autopays",
        ["status", "next_payment_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_recurring_autopays_status_next_date", table_name="recurring_autopays")
    op.drop_index("ix_notifications_user_created", table_name="notifications")
    op.drop_index("ix_settlements_group_created", table_name="settlements")
    op.drop_index("ix_expenses_active_group_date", table_name="expenses")
    op.drop_index("ix_join_requests_group_status_created", table_name="join_requests")
