"""Reusable read operations for the SplitMate assistant."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.endpoints.product import _group_net_balances, _money, _serialize_expense
from backend.app.models import Expense, Group, Membership, User


def get_personal_balances(db: Session, user_id: UUID) -> list[dict]:
    groups = db.scalars(select(Group).join(Membership, Membership.group_id == Group.id)
        .where(Membership.user_id == user_id, Membership.status == "active").order_by(Group.name)).all()
    return [{"group": group.name, "currency": group.currency,
             "net_amount": _money(_group_net_balances(db, group.id).get(user_id, Decimal("0.00")))}
            for group in groups]


def get_group_balances(db: Session, group: Group) -> list[dict]:
    """Read balances for a group already resolved in the user's context."""
    balances = _group_net_balances(db, group.id)
    people = {person.id: person for person in db.scalars(select(User).where(User.id.in_(balances))).all()}
    return [{"member": people[key].display_name or people[key].username,
             "currency": group.currency, "net_amount": _money(value)}
            for key, value in balances.items() if value and key in people]


def get_expense_history(db: Session, user_id: UUID, group_id: UUID | None = None) -> list[dict]:
    groups = select(Membership.group_id).where(Membership.user_id == user_id, Membership.status == "active")
    query = select(Expense).where(Expense.group_id.in_(groups), Expense.status == "active")
    if group_id is not None:
        query = query.where(Expense.group_id == group_id)
    rows = db.scalars(query.order_by(Expense.expense_date.desc()).limit(20)).all()
    return [{**_serialize_expense(db, item), "group_name": db.get(Group, item.group_id).name} for item in rows]
