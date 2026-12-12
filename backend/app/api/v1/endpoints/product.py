import base64
import hashlib
import hmac
import secrets
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.dependencies import get_current_user, get_db
from backend.app.models import (
    ActivityEvent,
    AutopayOccurrence,
    AutopayParticipant,
    AutopayReminderLog,
    Expense,
    ExpenseSplit,
    Group,
    Invitation,
    InviteLink,
    JoinCode,
    JoinRequest,
    Membership,
    Notification,
    RecurringAutopay,
    Settlement,
    User,
)
from backend.app.schemas.product import (
    ChangePassword,
    AutopayCreate,
    ExpenseCreate,
    ExpensePatch,
    GroupCreate,
    GroupPatch,
    InvitationCreate,
    InviteLinkPatch,
    JoinByCode,
    ProfilePatch,
    SettlementCreate,
)
from backend.app.services.auth import hash_password, verify_password
from backend.app.services.expenses import create_expense_record, update_expense_record, void_expense_record
from backend.app.services.settlements import create_settlement_proposal

router = APIRouter(tags=["Application"])
INR = "INR"
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
JOIN_CODE_MINUTES = 5


def _money(value: Decimal) -> str:
    return format(value.quantize(CENT), ".2f")


def _collection(items: list[dict], total: int, limit: int, offset: int) -> dict:
    return {"data": items, "pagination": {"limit": limit, "offset": offset, "total": total}}


def _membership(db: Session, group_id: UUID, user_id: UUID) -> Membership:
    member = db.scalar(select(Membership).where(
        Membership.group_id == group_id,
        Membership.user_id == user_id,
        Membership.status == "active",
    ))
    if not member:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    return member


def _require_admin(db: Session, group_id: UUID, user_id: UUID) -> Membership:
    member = _membership(db, group_id, user_id)
    if member.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Group administrator access is required.")
    return member


def _group(db: Session, group_id: UUID) -> Group:
    group = db.get(Group, group_id)
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    return group


def _notify(
    db: Session,
    user_id: UUID,
    notification_type: str,
    title: str,
    body: str,
    *,
    group_id: UUID | None = None,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
) -> None:
    db.add(Notification(
        user_id=user_id,
        group_id=group_id,
        type=notification_type,
        title=title,
        body=body,
        related_entity_type=entity_type,
        related_entity_id=entity_id,
    ))


def _activity(
    db: Session,
    group_id: UUID,
    actor_id: UUID | None,
    event_type: str,
    description: str,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
) -> None:
    db.add(ActivityEvent(
        group_id=group_id,
        actor_user_id=actor_id,
        event_type=event_type,
        description=description,
        entity_type=entity_type,
        entity_id=entity_id,
    ))


def _active_member_ids(db: Session, group_id: UUID) -> list[UUID]:
    return list(db.scalars(select(Membership.user_id).where(
        Membership.group_id == group_id, Membership.status == "active",
    )).all())


def _serialize_group(db: Session, group: Group, *, member_count: int | None = None) -> dict:
    if member_count is None:
        member_count = db.scalar(select(func.count()).select_from(Membership).where(
            Membership.group_id == group.id, Membership.status == "active",
        )) or 0
    return {
        "id": str(group.id), "name": group.name, "description": group.description,
        "currency": group.currency, "status": group.status, "member_count": member_count,
        "join_approval_required": group.join_approval_required,
        "created_at": group.created_at.isoformat(),
    }


def _serialize_groups(db: Session, groups: list[Group]) -> list[dict]:
    if not groups:
        return []
    counts = dict(db.execute(
        select(Membership.group_id, func.count())
        .where(
            Membership.group_id.in_([group.id for group in groups]),
            Membership.status == "active",
        )
        .group_by(Membership.group_id)
    ).all())
    return [_serialize_group(db, group, member_count=counts.get(group.id, 0)) for group in groups]


def _serialize_invitation(db: Session, item: Invitation) -> dict:
    group = db.get(Group, item.group_id)
    inviter = db.get(User, item.inviter_user_id)
    current_status = item.status
    if current_status == "pending" and _utc(item.expires_at) <= datetime.now(UTC):
        current_status = "expired"
        item.status = "expired"
    return {
        "id": str(item.id), "group_id": str(item.group_id),
        "group_name": group.name if group else "Group",
        "inviter_name": (inviter.display_name or inviter.username) if inviter else "A member",
        "status": current_status, "expires_at": item.expires_at.isoformat(),
        "created_at": item.created_at.isoformat(),
    }


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _serialize_expense(
    db: Session,
    expense: Expense,
    *,
    users_by_id: dict[UUID, User] | None = None,
    splits_by_expense: dict[UUID, list[ExpenseSplit]] | None = None,
) -> dict:
    payer = users_by_id.get(expense.paid_by_user_id) if users_by_id is not None else db.get(User, expense.paid_by_user_id)
    splits = (
        splits_by_expense.get(expense.id, [])
        if splits_by_expense is not None
        else db.scalars(select(ExpenseSplit).where(ExpenseSplit.expense_id == expense.id).order_by(ExpenseSplit.user_id)).all()
    )
    if users_by_id is None:
        user_ids = {split.user_id for split in splits}
        users_by_id = {person.id: person for person in db.scalars(select(User).where(User.id.in_(user_ids))).all()} if user_ids else {}
    split_data = []
    for split in splits:
        user = users_by_id.get(split.user_id)
        split_data.append({
            "user_id": str(split.user_id), "username": user.username if user else None,
            "display_name": user.display_name if user else None, "amount": _money(split.amount),
        })
    return {
        "id": str(expense.id), "group_id": str(expense.group_id),
        "description": expense.description, "expense_date": expense.expense_date.isoformat(),
        "currency": expense.currency, "total_amount": _money(expense.total_amount),
        "paid_by_user_id": str(expense.paid_by_user_id),
        "payer_name": (payer.display_name or payer.username) if payer else None,
        "split_type": expense.split_type, "splits": split_data, "status": expense.status,
        "created_at": expense.created_at.isoformat(), "updated_at": expense.updated_at.isoformat(),
    }


def _serialize_expenses(db: Session, expenses: list[Expense]) -> list[dict]:
    """Serialize a result page using bounded queries instead of per-expense lookups."""
    if not expenses:
        return []
    expense_ids = [expense.id for expense in expenses]
    splits = db.scalars(
        select(ExpenseSplit)
        .where(ExpenseSplit.expense_id.in_(expense_ids))
        .order_by(ExpenseSplit.expense_id, ExpenseSplit.user_id)
    ).all()
    split_ids: dict[UUID, list[ExpenseSplit]] = {}
    user_ids = {expense.paid_by_user_id for expense in expenses}
    for split in splits:
        split_ids.setdefault(split.expense_id, []).append(split)
        user_ids.add(split.user_id)
    users = {person.id: person for person in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
    return [
        _serialize_expense(db, expense, users_by_id=users, splits_by_expense=split_ids)
        for expense in expenses
    ]


def _serialize_settlement(db: Session, item: Settlement, *, users_by_id: dict[UUID, User] | None = None) -> dict:
    payer = users_by_id.get(item.payer_user_id) if users_by_id is not None else db.get(User, item.payer_user_id)
    recipient = users_by_id.get(item.recipient_user_id) if users_by_id is not None else db.get(User, item.recipient_user_id)
    return {
        "id": str(item.id), "group_id": str(item.group_id),
        "payer_user_id": str(item.payer_user_id), "recipient_user_id": str(item.recipient_user_id),
        "payer_name": (payer.display_name or payer.username) if payer else "Payer",
        "recipient_name": (recipient.display_name or recipient.username) if recipient else "Recipient",
        "amount": _money(item.amount), "currency": item.currency, "status": item.status,
        "created_at": item.created_at.isoformat(),
    }


def _serialize_settlements(db: Session, items: list[Settlement]) -> list[dict]:
    if not items:
        return []
    user_ids = {item.payer_user_id for item in items} | {item.recipient_user_id for item in items}
    users = {person.id: person for person in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
    return [_serialize_settlement(db, item, users_by_id=users) for item in items]


def _require_active_group(db: Session, group_id: UUID) -> Group:
    group = _group(db, group_id)
    if group.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group is archived and cannot accept new changes.")
    return group


def _validate_members(db: Session, group_id: UUID, ids: list[UUID]) -> None:
    if len(set(ids)) != len(ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Each group member may appear only once.")
    active = set(_active_member_ids(db, group_id))
    if not ids or any(user_id not in active for user_id in ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Every payer and participant must be an active group member.")


def _split_amounts(payload: ExpenseCreate) -> list[tuple[UUID, Decimal]]:
    total_paise = int(payload.total_amount * 100)
    ordered = sorted(payload.splits, key=lambda item: str(item.user_id))
    ids = [item.user_id for item in ordered]
    if len(set(ids)) != len(ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Each participant may appear only once.")
    if payload.split_type == "equal":
        base, remainder = divmod(total_paise, len(ordered))
        return [(item.user_id, Decimal(base + (i < remainder)) / 100) for i, item in enumerate(ordered)]
    if payload.split_type == "exact":
        if sum((item.amount for item in ordered), ZERO) != payload.total_amount:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Exact shares must add up to the full expense amount.")
        return [(item.user_id, item.amount) for item in ordered]
    if payload.percentages is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Percentage values are required for a percentage split.")
    percentage_by_id = {item.user_id: item.value for item in payload.percentages}
    if len(percentage_by_id) != len(payload.percentages) or set(percentage_by_id) != set(ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Percentage shares must match the selected participants exactly.")
    if sum(percentage_by_id.values(), Decimal(0)) != Decimal("100.00"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Percentages must total 100.00%.")
    paise = [(user_id, total_paise * int(percentage_by_id[user_id] * 100) // 10_000) for user_id in ids]
    remainder = total_paise - sum(value for _, value in paise)
    return [(user_id, Decimal(value + (i < remainder)) / 100) for i, (user_id, value) in enumerate(paise)]


def _group_net_balances_many(db: Session, group_ids: list[UUID]) -> dict[UUID, dict[UUID, Decimal]]:
    """Aggregate balances for several groups with a fixed number of SQL queries."""
    group_ids = list(dict.fromkeys(group_ids))
    if not group_ids:
        return {}

    balances: dict[UUID, dict[UUID, Decimal]] = {group_id: {} for group_id in group_ids}
    for group_id, user_id in db.execute(
        select(Membership.group_id, Membership.user_id).where(
            Membership.group_id.in_(group_ids), Membership.status == "active",
        )
    ):
        balances[group_id][user_id] = ZERO

    paid_rows = db.execute(
        select(Expense.group_id, Expense.paid_by_user_id, func.sum(Expense.total_amount))
        .where(Expense.group_id.in_(group_ids), Expense.status == "active")
        .group_by(Expense.group_id, Expense.paid_by_user_id)
    )
    for group_id, user_id, amount in paid_rows:
        balances[group_id][user_id] = balances[group_id].get(user_id, ZERO) + amount

    split_rows = db.execute(
        select(Expense.group_id, ExpenseSplit.user_id, func.sum(ExpenseSplit.amount))
        .join(Expense, Expense.id == ExpenseSplit.expense_id)
        .where(Expense.group_id.in_(group_ids), Expense.status == "active")
        .group_by(Expense.group_id, ExpenseSplit.user_id)
    )
    for group_id, user_id, amount in split_rows:
        balances[group_id][user_id] = balances[group_id].get(user_id, ZERO) - amount

    settlement_rows = db.execute(
        select(Settlement.group_id, Settlement.payer_user_id, Settlement.recipient_user_id,
               func.sum(Settlement.amount))
        .where(Settlement.group_id.in_(group_ids), Settlement.status == "confirmed")
        .group_by(Settlement.group_id, Settlement.payer_user_id, Settlement.recipient_user_id)
    )
    for group_id, payer_id, recipient_id, amount in settlement_rows:
        balances[group_id][payer_id] = balances[group_id].get(payer_id, ZERO) + amount
        balances[group_id][recipient_id] = balances[group_id].get(recipient_id, ZERO) - amount
    return balances


def _group_net_balances(db: Session, group_id: UUID) -> dict[UUID, Decimal]:
    return _group_net_balances_many(db, [group_id])[group_id]


def _pairwise_outstanding(db: Session, group_id: UUID, debtor_id: UUID, creditor_id: UUID) -> tuple[Decimal, Decimal]:
    """Return confirmed debt and already-pending proposals for one debtor/creditor pair."""
    paid_to_creditor = func.coalesce(func.sum(case(
        ((Expense.paid_by_user_id == creditor_id) & (ExpenseSplit.user_id == debtor_id), ExpenseSplit.amount),
        else_=ZERO,
    )), ZERO)
    paid_to_debtor = func.coalesce(func.sum(case(
        ((Expense.paid_by_user_id == debtor_id) & (ExpenseSplit.user_id == creditor_id), ExpenseSplit.amount),
        else_=ZERO,
    )), ZERO)
    paid_to_creditor, paid_to_debtor = db.execute(
        select(paid_to_creditor, paid_to_debtor)
        .select_from(ExpenseSplit)
        .join(Expense, Expense.id == ExpenseSplit.expense_id)
        .where(
            Expense.group_id == group_id, Expense.status == "active",
            Expense.paid_by_user_id.in_([debtor_id, creditor_id]),
        )
    ).one()
    confirmed_debt = paid_to_creditor - paid_to_debtor
    settlements = db.scalars(select(Settlement).where(
        Settlement.group_id == group_id,
        Settlement.status.in_(["confirmed", "pending"]),
        or_(
            (Settlement.payer_user_id == debtor_id) & (Settlement.recipient_user_id == creditor_id),
            (Settlement.payer_user_id == creditor_id) & (Settlement.recipient_user_id == debtor_id),
        ),
    )).all()
    pending_reservations = ZERO
    for item in settlements:
        if item.status == "confirmed":
            confirmed_debt += -item.amount if item.payer_user_id == debtor_id else item.amount
        elif item.payer_user_id == debtor_id and item.recipient_user_id == creditor_id:
            pending_reservations += item.amount
    return max(ZERO, confirmed_debt), pending_reservations


@router.get("/dashboard", summary="Get the signed-in user's dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    groups = db.scalars(
        select(Group).join(Membership, Membership.group_id == Group.id)
        .where(Membership.user_id == user.id, Membership.status == "active")
        .order_by(Group.updated_at.desc())
    ).all()
    balances_by_group = _group_net_balances_many(db, [group.id for group in groups])
    owed_by_you = ZERO
    owed_to_you = ZERO
    for group in groups:
        user_group_balance = balances_by_group[group.id].get(user.id, ZERO)
        owed_by_you += abs(min(user_group_balance, ZERO))
        owed_to_you += max(user_group_balance, ZERO)
    recent = db.scalars(
        select(Expense).join(Membership, Membership.group_id == Expense.group_id).join(Group, Group.id == Expense.group_id)
        .where(Membership.user_id == user.id, Membership.status == "active", Group.status == "active", Expense.status == "active")
        .order_by(Expense.expense_date.desc(), Expense.created_at.desc()).limit(8)
    ).all()
    expense_count = db.scalar(
        select(func.count()).select_from(Expense).join(Membership, Membership.group_id == Expense.group_id).join(Group, Group.id == Expense.group_id)
        .where(Membership.user_id == user.id, Membership.status == "active", Group.status == "active", Expense.status == "active")
    ) or 0
    summary = {
        "groups_count": len(groups), "expense_count": expense_count,
        "total_owed_by_you": _money(owed_by_you),
        "total_owed_to_you": _money(owed_to_you),
        "currency": INR,
    }
    return {
        "data": _serialize_expenses(db, recent),
        "summary": summary,
        "groups": _serialize_groups(db, groups[:8]),
    }


@router.get("/groups", summary="List the signed-in user's groups")
def list_groups(
    limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    query = select(Group).join(Membership, Membership.group_id == Group.id).where(
        Membership.user_id == user.id, Membership.status == "active",
    ).order_by(Group.updated_at.desc())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    groups = db.scalars(query.limit(limit).offset(offset)).all()
    return _collection(_serialize_groups(db, groups), total, limit, offset)


@router.post("/groups", status_code=status.HTTP_201_CREATED, summary="Create an INR group")
def create_group(payload: GroupCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    duplicate = db.scalar(select(Group.id).where(
        Group.created_by_user_id == user.id,
        func.lower(func.trim(Group.name)) == payload.name.lower(),
    ))
    if duplicate:
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have a group with that name.")
    group = Group(
        name=payload.name, normalized_name=payload.name.lower(),
        description=payload.description.strip() if payload.description else None,
        currency=payload.currency, created_by_user_id=user.id,
    )
    db.add(group)
    try:
        db.flush()
        db.add(Membership(group_id=group.id, user_id=user.id, role="admin", status="active"))
        invite_token = secrets.token_urlsafe(32)
        db.add(InviteLink(
            group_id=group.id,
            created_by_user_id=user.id,
            token_hash=hashlib.sha256(invite_token.encode()).hexdigest(),
            encrypted_token=_secret_cipher().encrypt(invite_token.encode()).decode(),
            expiration_option="never",
            expires_at=None,
        ))
        _activity(db, group.id, user.id, "group_created", f"{user.display_name or user.username} created {group.name}.", "group", group.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_groups_owner_normalized_name" in str(exc.orig).lower() or "unique" in str(exc.orig).lower():
            raise HTTPException(status.HTTP_409_CONFLICT, "You already have a group with that name.") from exc
        raise
    db.refresh(group)
    group_data = _serialize_group(db, group)
    group_data["invite_url"] = f"{settings.frontend_base_url.rstrip('/')}/invite/{invite_token}"
    return {"data": group_data}


@router.get("/groups/{group_id}", summary="Get a group")
def get_group(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    return {"data": _serialize_group(db, _group(db, group_id))}


@router.patch("/groups/{group_id}", summary="Update group settings")
def update_group(group_id: UUID, payload: GroupPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = _group(db, group_id)
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("name") is not None and db.scalar(select(Group.id).where(
        Group.created_by_user_id == group.created_by_user_id,
        Group.id != group.id,
        func.lower(func.trim(Group.name)) == changes["name"].lower(),
    )):
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have a group with that name.")
    for key, value in changes.items():
        if key == "join_approval_required" and value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Join approval must be true or false.")
        if key == "name" and value is not None:
            value = value.strip()
            group.normalized_name = value.lower()
        if key == "description" and value is not None:
            value = value.strip()
        setattr(group, key, value)
    group.updated_at = datetime.now(UTC)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_groups_owner_normalized_name" in str(exc.orig).lower() or "unique" in str(exc.orig).lower():
            raise HTTPException(status.HTTP_409_CONFLICT, "You already have a group with that name.") from exc
        raise
    db.refresh(group)
    return {"data": _serialize_group(db, group)}


@router.get("/groups/{group_id}/members", summary="List active group members")
def list_members(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    rows = db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.group_id == group_id, Membership.status == "active")
        .order_by(Membership.joined_at)
    ).all()
    return {"data": [{
        "user_id": str(member.user_id), "username": person.username,
        "display_name": person.display_name, "role": member.role,
    } for member, person in rows]}


@router.delete("/groups/{group_id}/members/{member_id}", summary="Remove a member from a group")
def remove_member(group_id: UUID, member_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    target = db.scalar(select(Membership).where(
        Membership.group_id == group_id, Membership.user_id == member_id, Membership.status == "active",
    ).with_for_update())
    if not target:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Active group member not found.")
    if target.role == "admin":
        admin_count = db.scalar(select(func.count()).select_from(Membership).where(
            Membership.group_id == group_id, Membership.role == "admin", Membership.status == "active",
        )) or 0
        if admin_count <= 1:
            raise HTTPException(status.HTTP_409_CONFLICT, "The last group administrator cannot be removed.")
    target.status = "left"
    target.left_at = datetime.now(UTC)
    now = datetime.now(UTC)
    db.query(JoinRequest).filter(
        JoinRequest.group_id == group_id, JoinRequest.user_id == member_id, JoinRequest.status == "pending",
    ).update({JoinRequest.status: "rejected", JoinRequest.reviewed_at: now, JoinRequest.reviewed_by_user_id: user.id}, synchronize_session=False)
    removed_user = db.get(User, member_id)
    if removed_user:
        _notify(db, member_id, "membership_removed", "Removed from group", f"You were removed from {group.name} by a group administrator.", group_id=group_id)
    _activity(db, group_id, user.id, "member_removed", "An administrator removed a member from the group.", "user", member_id)
    db.commit()
    return {"message": "Member removed from the group."}


@router.get("/groups/{group_id}/invite-links", summary="View a group's persistent invitation link")
def list_group_invite_links(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    membership = _membership(db, group_id, user.id)
    link = db.scalar(select(InviteLink).where(InviteLink.group_id == group_id))
    if not link:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The group invitation link is unavailable.")
    now = datetime.now(UTC)
    try:
        token = _secret_cipher().decrypt(link.encrypted_token.encode()).decode()
    except InvalidToken as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The invitation link could not be read. Check the backend SECRET_KEY.") from exc
    active = link.revoked_at is None and (link.expires_at is None or _utc(link.expires_at) > now)
    return {"data": {
        "id": str(link.id),
        "url": f"{settings.frontend_base_url.rstrip('/')}/invite/{token}",
        "active": active,
        "revoked": link.revoked_at is not None,
        "expiration_option": link.expiration_option,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "created_at": link.created_at.isoformat(),
        "can_manage": membership.role == "admin",
    }}


@router.patch("/groups/{group_id}/invite-links", summary="Change the persistent invitation link expiration")
def update_group_invite_link(group_id: UUID, payload: InviteLinkPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    link = db.scalar(select(InviteLink).where(InviteLink.group_id == group_id).with_for_update())
    if not link:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The group invitation link is unavailable.")
    if link.revoked_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "This invitation link has been revoked and cannot be reactivated.")
    durations = {
        "1_hour": timedelta(hours=1),
        "5_hours": timedelta(hours=5),
        "24_hours": timedelta(hours=24),
        "7_days": timedelta(days=7),
        "never": None,
    }
    link.expiration_option = payload.expiration_option
    duration = durations[payload.expiration_option]
    link.expires_at = datetime.now(UTC) + duration if duration else None
    db.commit()
    return {"data": {"expiration_option": link.expiration_option, "expires_at": link.expires_at.isoformat() if link.expires_at else None}}


@router.delete("/groups/{group_id}/invite-links", summary="Revoke the persistent group invitation link")
def revoke_group_invite_links(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    now = datetime.now(UTC)
    link = db.scalar(select(InviteLink).where(InviteLink.group_id == group_id).with_for_update())
    if not link:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The group invitation link is unavailable.")
    changed = link.revoked_at is None
    if changed:
        link.revoked_at = now
    db.commit()
    return {"data": {"revoked": changed}}


@router.post("/groups/{group_id}/invitations", status_code=status.HTTP_201_CREATED, summary="Invite a user by email or username")
def create_invitation(group_id: UUID, payload: InvitationCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = _require_active_group(db, group_id)
    email = str(payload.email).lower() if payload.email else None
    username = payload.username.lower() if payload.username else None
    invitee = db.scalar(select(User).where(func.lower(User.email) == email)) if email else db.scalar(select(User).where(func.lower(User.username) == username))
    if invitee and db.scalar(select(Membership).where(Membership.group_id == group_id, Membership.user_id == invitee.id, Membership.status == "active")):
        raise HTTPException(status.HTTP_409_CONFLICT, "This user is already an active group member.")
    now = datetime.now(UTC)
    db.query(Invitation).filter(
        Invitation.group_id == group_id, Invitation.status == "pending", Invitation.expires_at <= now,
    ).update({Invitation.status: "expired"}, synchronize_session=False)
    recipient_filter = (
        or_(Invitation.invitee_user_id == invitee.id, func.lower(Invitation.invitee_email) == email)
        if invitee and email else
        Invitation.invitee_user_id == invitee.id if invitee else
        func.lower(Invitation.invitee_email) == email if email else
        func.lower(Invitation.invitee_username) == username
    )
    duplicate = db.scalar(select(Invitation.id).where(
        Invitation.group_id == group_id, Invitation.status == "pending", recipient_filter,
    ))
    if duplicate:
        raise HTTPException(status.HTTP_409_CONFLICT, "A pending invitation already exists for this user.")
    if username and not invitee:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No account matches that username.")
    invitation = Invitation(
        group_id=group_id, inviter_user_id=user.id,
        invitee_user_id=invitee.id if invitee else None,
        invitee_email=email,
        invitee_username=username if not invitee else None,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    db.add(invitation)
    db.flush()
    if invitee:
        _notify(db, invitee.id, "invitation", "Group invitation", f"{user.display_name or user.username} invited you to {group.name}.", group_id=group_id, entity_type="invitation", entity_id=invitation.id)
    _activity(db, group_id, user.id, "invitation_created", f"{user.display_name or user.username} invited a member to {group.name}.", "invitation", invitation.id)
    db.commit()
    return {"data": _serialize_invitation(db, invitation)}


@router.get("/invitations", summary="List invitations for the signed-in user")
def list_invitations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    now = datetime.now(UTC)
    db.query(Invitation).filter(Invitation.status == "pending", Invitation.expires_at <= now).update({Invitation.status: "expired"}, synchronize_session=False)
    db.flush()
    rows = db.scalars(select(Invitation).where(
        (Invitation.invitee_user_id == user.id) |
        (func.lower(Invitation.invitee_email) == user.email.lower()) |
        (func.lower(Invitation.invitee_username) == user.username.lower()),
    ).order_by(Invitation.created_at.desc())).all()
    db.commit()
    return {"data": [_serialize_invitation(db, item) for item in rows]}


@router.post("/invitations/{invitation_id}/{decision}", summary="Accept or decline an invitation")
def respond_invitation(invitation_id: UUID, decision: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if decision not in {"accept", "decline"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation action not found.")
    item = db.scalar(select(Invitation).where(Invitation.id == invitation_id).with_for_update())
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
    recipient_matches = (
        item.invitee_user_id == user.id
        or (item.invitee_email and item.invitee_email.lower() == user.email.lower())
        or (item.invitee_username and item.invitee_username.lower() == user.username.lower())
    )
    if not recipient_matches:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
    if item.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "This invitation has already been handled.")
    if _utc(item.expires_at) <= datetime.now(UTC):
        item.status = "expired"
        db.commit()
        raise HTTPException(status.HTTP_410_GONE, "This invitation has expired.")
    group = _require_active_group(db, item.group_id)
    inviter = db.get(User, item.inviter_user_id)
    item.invitee_user_id = user.id
    item.status = "accepted" if decision == "accept" else "declined"
    item.responded_at = datetime.now(UTC)
    if decision == "accept":
        membership = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id))
        if membership:
            membership.status = "active"
            membership.role = "member"
            membership.left_at = None
            membership.joined_at = datetime.now(UTC)
        else:
            db.add(Membership(group_id=group.id, user_id=user.id, role="member", status="active"))
    if inviter:
        _notify(db, inviter.id, "invitation_response", "Invitation response", f"{user.display_name or user.username} {decision}ed your invitation to {group.name}.", group_id=group.id, entity_type="invitation", entity_id=item.id)
    _activity(db, group.id, user.id, f"invitation_{item.status}", f"{user.display_name or user.username} {item.status} an invitation to {group.name}.", "invitation", item.id)
    db.commit()
    return {"message": f"Invitation {item.status}.", "data": _serialize_invitation(db, item)}


def _valid_invite_link(db: Session, token: str) -> InviteLink:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    link = db.scalar(select(InviteLink).where(InviteLink.token_hash == token_hash))
    if not link or link.revoked_at or (link.expires_at and _utc(link.expires_at) <= datetime.now(UTC)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation link is invalid or expired.")
    return link


@router.get("/invite-links/{token}/preview", summary="Preview a group invitation link")
def preview_invite_link(token: str, db: Session = Depends(get_db)):
    link = _valid_invite_link(db, token)
    group = _group(db, link.group_id)
    if group.status != "active":
        raise HTTPException(status.HTTP_410_GONE, "This group is archived.")
    return {"data": {"name": group.name, "description": group.description, "expires_at": link.expires_at.isoformat() if link.expires_at else None, "approval_required": group.join_approval_required}}


@router.post("/invite-links/{token}/join-requests", status_code=status.HTTP_202_ACCEPTED, summary="Request to join from an invite link")
def create_join_request(token: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    candidate = db.scalar(select(InviteLink).where(InviteLink.token_hash == token_hash))
    if not candidate:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation link is invalid or expired.")
    group = db.scalar(select(Group).where(Group.id == candidate.group_id).with_for_update())
    link = db.scalar(select(InviteLink).where(InviteLink.id == candidate.id).with_for_update())
    if not link or link.revoked_at or (link.expires_at and _utc(link.expires_at) <= datetime.now(UTC)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation link is invalid or expired.")
    if not group or group.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group is archived.")
    member = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id, Membership.status == "active"))
    if member:
        return {"status": "already_member", "message": "You are already a group member."}
    now = datetime.now(UTC)
    if not group.join_approval_required:
        membership = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id).with_for_update())
        if membership:
            membership.status = "active"
            membership.role = "member"
            membership.left_at = None
            membership.joined_at = now
        else:
            db.add(Membership(group_id=group.id, user_id=user.id, role="member", status="active"))
        db.query(JoinRequest).filter(
            JoinRequest.group_id == group.id, JoinRequest.user_id == user.id, JoinRequest.status == "pending",
        ).update({JoinRequest.status: "approved", JoinRequest.reviewed_at: now}, synchronize_session=False)
        _activity(db, group.id, user.id, "member_joined", f"{user.display_name or user.username} joined {group.name} using an invitation link.", "invite_link", link.id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            member = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id, Membership.status == "active"))
            if not member:
                raise HTTPException(status.HTTP_409_CONFLICT, "The group membership changed at the same time. Please retry.")
        return {"status": "joined", "message": f"You joined {group.name}."}

    existing = db.scalar(select(JoinRequest).where(
        JoinRequest.group_id == group.id, JoinRequest.user_id == user.id, JoinRequest.status == "pending",
    ).with_for_update())
    if existing:
        return {"status": "pending", "message": "Your join request is already waiting for administrator approval."}
    historical = db.scalar(select(JoinRequest).where(JoinRequest.invite_link_id == link.id, JoinRequest.user_id == user.id).with_for_update())
    if historical:
        historical.status = "pending"
        historical.created_at = now
        historical.reviewed_at = None
        historical.reviewed_by_user_id = None
        join_request = historical
    else:
        join_request = JoinRequest(invite_link_id=link.id, group_id=group.id, user_id=user.id)
        db.add(join_request)
    db.flush()
    admins = db.scalars(select(Membership.user_id).where(Membership.group_id == group.id, Membership.role == "admin", Membership.status == "active")).all()
    for admin_id in admins:
        _notify(db, admin_id, "join_request", "Group join request", f"{user.display_name or user.username} requested to join {group.name}.", group_id=group.id, entity_type="join_request", entity_id=join_request.id)
    _activity(db, group.id, user.id, "join_requested", f"{user.display_name or user.username} requested to join {group.name}.", "join_request", join_request.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(JoinRequest).where(
            JoinRequest.group_id == group.id, JoinRequest.user_id == user.id, JoinRequest.status == "pending",
        ))
        if not existing:
            raise HTTPException(status.HTTP_409_CONFLICT, "The join request changed at the same time. Please retry.")
    return {"status": "pending", "message": "Your request was sent. Group membership is pending administrator approval."}


def _join_code_hash(code: str) -> str:
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Join codes are not configured.")
    return hmac.new(settings.secret_key.encode(), code.encode(), hashlib.sha256).hexdigest()


def _secret_cipher() -> Fernet:
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Join codes are not configured.")
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest())
    return Fernet(key)


@router.get("/groups/{group_id}/join-codes", summary="View active temporary join code status")
def get_join_code(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    now = datetime.now(UTC)
    item = db.scalar(select(JoinCode).where(
        JoinCode.group_id == group_id, JoinCode.revoked_at.is_(None), JoinCode.expires_at > now,
    ).order_by(JoinCode.created_at.desc()))
    code = None
    if item:
        try:
            code = _secret_cipher().decrypt(item.encrypted_code.encode()).decode()
        except InvalidToken:
            code = None
    return {"data": {"active": bool(item), "code": code, "expires_at": item.expires_at.isoformat() if item else None}}


@router.post("/groups/{group_id}/join-codes", status_code=status.HTTP_201_CREATED, summary="Generate a five-minute group join code")
def create_join_code(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group or group.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group is unavailable for joining.")
    try:
        code = f"{secrets.randbelow(1_000_000):06d}"
        now = datetime.now(UTC)
        db.query(JoinCode).filter(
            JoinCode.group_id == group_id, JoinCode.revoked_at.is_(None), JoinCode.expires_at > now,
        ).update({JoinCode.revoked_at: now}, synchronize_session=False)
        item = JoinCode(
            group_id=group_id, created_by_user_id=user.id, code_hash=_join_code_hash(code),
            encrypted_code=_secret_cipher().encrypt(code.encode()).decode(),
            expires_at=now + timedelta(minutes=JOIN_CODE_MINUTES),
        )
        db.add(item)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"data": {"id": str(item.id), "code": code, "expires_at": item.expires_at.isoformat()}}


@router.delete("/groups/{group_id}/join-codes", summary="Revoke the active temporary join code")
def revoke_join_code(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    now = datetime.now(UTC)
    changed = db.query(JoinCode).filter(
        JoinCode.group_id == group_id, JoinCode.revoked_at.is_(None), JoinCode.expires_at > now,
    ).update({JoinCode.revoked_at: now}, synchronize_session=False)
    db.commit()
    return {"data": {"revoked": changed}}


@router.post("/join-codes/join", summary="Join a group with a temporary code")
def join_with_code(payload: JoinByCode, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Join codes are not configured.")
    code_hash = _join_code_hash(payload.code)
    candidate = db.scalar(select(JoinCode).where(JoinCode.code_hash == code_hash))
    if not candidate:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This join code is invalid or expired.")
    group = db.scalar(select(Group).where(Group.id == candidate.group_id).with_for_update())
    item = db.scalar(select(JoinCode).where(JoinCode.id == candidate.id).with_for_update())
    now = datetime.now(UTC)
    if not item or item.revoked_at or _utc(item.expires_at) <= now:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This join code is invalid or expired.")
    if not group or group.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group is unavailable for joining.")
    membership = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id).with_for_update())
    if membership and membership.status == "active":
        return {"status": "already_member", "message": "You are already a group member."}
    if membership:
        membership.status = "active"
        membership.role = "member"
        membership.left_at = None
        membership.joined_at = now
    else:
        db.add(Membership(group_id=group.id, user_id=user.id, role="member", status="active"))
    db.query(JoinRequest).filter(
        JoinRequest.group_id == group.id, JoinRequest.user_id == user.id, JoinRequest.status == "pending",
    ).update({JoinRequest.status: "approved", JoinRequest.reviewed_at: now}, synchronize_session=False)
    _activity(db, group.id, user.id, "member_joined", f"{user.display_name or user.username} joined {group.name} using a join code.", "join_code", item.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        membership = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id, Membership.status == "active"))
        if not membership:
            raise HTTPException(status.HTTP_409_CONFLICT, "The group membership changed at the same time. Please retry.")
    return {"status": "joined", "message": f"You joined {group.name}."}


@router.get("/groups/{group_id}/join-requests", summary="List pending join requests for administrators")
def list_join_requests(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    rows = db.execute(select(JoinRequest, User).join(User, User.id == JoinRequest.user_id).where(
        JoinRequest.group_id == group_id, JoinRequest.status == "pending",
    ).order_by(JoinRequest.created_at)).all()
    return {"data": [{
        "id": str(item.id), "user_id": str(person.id), "username": person.username,
        "display_name": person.display_name, "status": item.status, "created_at": item.created_at.isoformat(),
    } for item, person in rows]}


@router.post("/groups/{group_id}/join-requests/{request_id}/{decision}", summary="Approve or reject a join request")
def review_join_request(group_id: UUID, request_id: UUID, decision: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    if decision not in {"approve", "reject"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Join request action not found.")
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    item = db.scalar(select(JoinRequest).where(JoinRequest.id == request_id, JoinRequest.group_id == group_id).with_for_update())
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Join request not found.")
    if item.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "This join request has already been reviewed.")
    if not group:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    item.status = "approved" if decision == "approve" else "rejected"
    item.reviewed_at = datetime.now(UTC)
    item.reviewed_by_user_id = user.id
    person = db.get(User, item.user_id)
    if decision == "approve":
        membership = db.scalar(select(Membership).where(Membership.group_id == group_id, Membership.user_id == item.user_id))
        if membership:
            membership.status = "active"
            membership.role = "member"
            membership.left_at = None
            membership.joined_at = datetime.now(UTC)
        else:
            db.add(Membership(group_id=group_id, user_id=item.user_id, role="member", status="active"))
    if person:
        _notify(db, person.id, "join_request_response", "Join request update", f"Your request to join {group.name} was {item.status}.", group_id=group_id, entity_type="join_request", entity_id=item.id)
    _activity(db, group_id, user.id, f"join_request_{item.status}", f"An administrator {item.status} a join request for {group.name}.", "join_request", item.id)
    db.commit()
    return {"message": f"Join request {item.status}.", "data": {"id": str(item.id), "status": item.status}}


@router.post("/groups/{group_id}/join-requests/approve-all", summary="Approve all pending group join requests")
def approve_all_join_requests(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_admin(db, group_id, user.id)
    group = db.scalar(select(Group).where(Group.id == group_id).with_for_update())
    if not group or group.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group is unavailable for membership changes.")
    requests = db.scalars(select(JoinRequest).where(
        JoinRequest.group_id == group_id, JoinRequest.status == "pending",
    ).order_by(JoinRequest.created_at).with_for_update()).all()
    now = datetime.now(UTC)
    processed_users: set[UUID] = set()
    for item in requests:
        item.status = "approved"
        item.reviewed_at = now
        item.reviewed_by_user_id = user.id
        if item.user_id not in processed_users:
            membership = db.scalar(select(Membership).where(
                Membership.group_id == group_id, Membership.user_id == item.user_id,
            ).with_for_update())
            if membership:
                membership.status = "active"
                membership.role = "member"
                membership.left_at = None
                membership.joined_at = now
            else:
                db.add(Membership(group_id=group_id, user_id=item.user_id, role="member", status="active"))
            processed_users.add(item.user_id)
        _notify(db, item.user_id, "join_request_response", "Join request update", f"Your request to join {group.name} was approved.", group_id=group_id, entity_type="join_request", entity_id=item.id)
    if requests:
        _activity(db, group_id, user.id, "join_requests_approved", f"An administrator approved {len(requests)} join requests for {group.name}.", "group", group_id)
    db.commit()
    return {"message": f"Approved {len(requests)} pending request(s).", "data": {"approved": len(requests)}}


@router.get("/groups/{group_id}/expenses", summary="List active group expenses")
def list_expenses(group_id: UUID, limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    query = select(Expense).where(Expense.group_id == group_id, Expense.status == "active").order_by(Expense.expense_date.desc(), Expense.created_at.desc())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.limit(limit).offset(offset)).all()
    return _collection(_serialize_expenses(db, items), total, limit, offset)


@router.get("/groups/{group_id}/analytics/expense-distribution", summary="Get expense spending by payer")
def expense_distribution(
    group_id: UUID,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Aggregate active expenses by payer; splits and settlements are not spending."""
    _membership(db, group_id, user.id)
    group = _group(db, group_id)
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Start date must be on or before end date.")

    filters = [Expense.group_id == group_id, Expense.status == "active"]
    if start_date:
        filters.append(Expense.expense_date >= start_date)
    if end_date:
        filters.append(Expense.expense_date <= end_date)
    currencies = db.scalars(select(Expense.currency).where(*filters).distinct()).all()
    if any(currency != group.currency for currency in currencies):
        raise HTTPException(status.HTTP_409_CONFLICT, "Expense currencies do not match the group currency; spending cannot be combined.")

    member_rows = db.execute(
        select(User.id, User.username, User.display_name)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.group_id == group_id, Membership.status == "active")
        .order_by(User.id)
    ).all()
    active_ids = {row.id for row in member_rows}
    totals = {row.id: ZERO for row in member_rows}
    aggregate_rows = db.execute(
        select(Expense.paid_by_user_id, func.sum(Expense.total_amount))
        .where(*filters)
        .group_by(Expense.paid_by_user_id)
    ).all()
    share_rows = db.execute(
        select(ExpenseSplit.user_id, func.sum(ExpenseSplit.amount))
        .join(Expense, Expense.id == ExpenseSplit.expense_id)
        .where(*filters)
        .group_by(ExpenseSplit.user_id)
    ).all()
    paid_amount = sum((amount or ZERO for payer_id, amount in aggregate_rows if payer_id == user.id), ZERO)
    shared_amount = sum((amount or ZERO for member_id, amount in share_rows if member_id == user.id), ZERO)
    # Include payers from historical expenses even if they are no longer active members.
    payer_ids = [payer_id for payer_id, _ in aggregate_rows]
    historical_users = {}
    if payer_ids:
        historical_users = {person.id: person for person in db.scalars(select(User).where(User.id.in_(payer_ids))).all()}
    for payer_id, amount in aggregate_rows:
        totals[payer_id] = amount or ZERO

    total = sum(totals.values(), ZERO)
    members = []
    for row in member_rows:
        amount = totals.pop(row.id, ZERO)
        members.append({"user_id": str(row.id), "username": row.username,
                        "display_name": row.display_name or row.username,
                        "total_spent": _money(amount),
                        "percentage": float(amount / total * 100) if total else 0})
    for payer_id, amount in aggregate_rows:
        person = historical_users.get(payer_id)
        if person and payer_id not in active_ids:
            members.append({"user_id": str(payer_id), "username": person.username,
                            "display_name": person.display_name or person.username,
                            "total_spent": _money(amount or ZERO),
                            "percentage": float((amount or ZERO) / total * 100) if total else 0})
    return {"data": {"group_id": str(group_id), "currency": group.currency,
                     "total_expenses": _money(total), "member_count": len(member_rows),
                     "current_user_expense": {
                         "paid_amount": _money(paid_amount),
                         "share_amount": _money(shared_amount),
                         "share_percentage": float(shared_amount / total * 100) if total else 0,
                     },
                     "members": members}}


@router.get("/expenses", summary="List active expenses in the signed-in user's groups")
def list_all_expenses(limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = (
        select(Expense, Group.name.label("group_name"))
        .join(Group, Group.id == Expense.group_id)
        .join(Membership, Membership.group_id == Group.id)
        .where(
            Membership.user_id == user.id,
            Membership.status == "active",
            Group.status == "active",
            Expense.status == "active",
        )
        .order_by(Expense.expense_date.desc(), Expense.created_at.desc())
    )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.limit(limit).offset(offset)).all()
    serialized = _serialize_expenses(db, [expense for expense, _group_name in rows])
    items = [{**item, "group_name": rows[index][1]} for index, item in enumerate(serialized)]
    return _collection(items, total, limit, offset)


@router.post("/groups/{group_id}/expenses", status_code=status.HTTP_201_CREATED, summary="Create an expense with validated splits")
def create_expense(group_id: UUID, payload: ExpenseCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_active_group(db, group_id)
    _membership(db, group_id, user.id)
    if payload.currency != INR:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only INR is supported.")
    if payload.idempotency_key:
        existing = db.scalar(select(Expense).where(
            Expense.group_id == group_id, Expense.created_by_user_id == user.id,
            Expense.idempotency_key == payload.idempotency_key,
        ))
        if existing:
            return {"data": _serialize_expense(db, existing)}
    split_amounts = _split_amounts(payload)
    member_ids = [item[0] for item in split_amounts]
    _validate_members(db, group_id, list(set([payload.paid_by_user_id, *member_ids])))
    expense = create_expense_record(db, group_id=group_id, paid_by_user_id=payload.paid_by_user_id,
        created_by_user_id=user.id, description=payload.description, expense_date=payload.expense_date,
        currency=payload.currency, total_amount=payload.total_amount, split_type=payload.split_type,
        split_amounts=split_amounts, idempotency_key=payload.idempotency_key)
    _activity(db, group_id, user.id, "expense_created", f"{user.display_name or user.username} added {expense.description}.", "expense", expense.id)
    group = _group(db, group_id)
    for recipient_id in set(member_ids + [payload.paid_by_user_id]):
        if recipient_id != user.id:
            _notify(db, recipient_id, "expense", "New group expense", f"{user.display_name or user.username} added {expense.description} to {group.name}.", group_id=group_id, entity_type="expense", entity_id=expense.id)
    db.commit()
    db.refresh(expense)
    return {"data": _serialize_expense(db, expense)}


def _serialize_autopay(db: Session, item: RecurringAutopay, user_id: UUID) -> dict:
    participants = db.scalars(select(AutopayParticipant).where(AutopayParticipant.autopay_id == item.id)).all()
    people = {person.id: person for person in db.scalars(select(User).where(User.id.in_([p.user_id for p in participants]))).all()} if participants else {}
    creator = db.get(User, item.created_by_user_id)
    occurrences = db.scalars(select(AutopayOccurrence).where(AutopayOccurrence.autopay_id == item.id).order_by(AutopayOccurrence.scheduled_date.desc()).limit(20)).all()
    reminder_logs = db.scalars(select(AutopayReminderLog).join(AutopayOccurrence, AutopayOccurrence.id == AutopayReminderLog.occurrence_id)
        .where(AutopayOccurrence.autopay_id == item.id, AutopayReminderLog.user_id == user_id).order_by(AutopayReminderLog.scheduled_at.desc()).limit(80)).all()
    reminders_by_occurrence: dict[UUID, list[dict]] = {}
    for reminder in reminder_logs:
        reminders_by_occurrence.setdefault(reminder.occurrence_id, []).append({"type": reminder.reminder_type,
            "sent_at": reminder.sent_at.isoformat() if reminder.sent_at else None, "delivery_status": reminder.delivery_status})
    return {"id": str(item.id), "current_user_id": str(user_id), "group_id": str(item.group_id), "description": item.description,
        "amount": _money(item.amount), "currency": item.currency, "payer_user_id": str(item.payer_user_id),
        "split_type": item.split_type, "frequency": item.frequency, "repeat_interval": item.repeat_interval,
        "start_date": item.start_date.isoformat(), "end_date": item.end_date.isoformat() if item.end_date else None,
        "next_payment_date": item.next_payment_date.isoformat(), "timezone": item.timezone, "status": item.status,
        "created_by_user_id": str(item.created_by_user_id), "created_by": (creator.display_name or creator.username) if creator else "Member",
        "my_share": next((_money(p.share_amount) for p in participants if p.user_id == user_id), "0.00"),
        "participants": [{"user_id": str(p.user_id), "name": (people[p.user_id].display_name or people[p.user_id].username) if p.user_id in people else "Member",
            "share_amount": _money(p.share_amount), "approval_status": p.approval_status, "participation_status": p.participation_status} for p in participants],
        "occurrences": [{"id": str(o.id), "scheduled_date": o.scheduled_date.isoformat(), "expense_id": str(o.expense_id) if o.expense_id else None, "status": o.status,
            "reminders": reminders_by_occurrence.get(o.id, [])} for o in occurrences]}


@router.post("/groups/{group_id}/autopays", status_code=status.HTTP_201_CREATED, summary="Create a recurring expense request")
def create_autopay(group_id: UUID, payload: AutopayCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_active_group(db, group_id)
    _membership(db, group_id, user.id)
    expense_payload = ExpenseCreate(description=payload.description, expense_date=payload.start_date, currency=payload.currency,
        total_amount=payload.amount, paid_by_user_id=payload.payer_user_id, split_type=payload.split_type,
        splits=payload.splits, percentages=payload.percentages)
    shares = _split_amounts(expense_payload)
    _validate_members(db, group_id, list({payload.payer_user_id, *(person_id for person_id, _ in shares)}))
    if payload.end_date and payload.end_date < payload.start_date:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "End date must be on or after the start date.")
    item = RecurringAutopay(group_id=group_id, created_by_user_id=user.id, description=payload.description.strip(), amount=payload.amount,
        currency=payload.currency, payer_user_id=payload.payer_user_id, split_type=payload.split_type, frequency=payload.frequency,
        repeat_interval=payload.repeat_interval, start_date=payload.start_date, end_date=payload.end_date,
        next_payment_date=payload.start_date, timezone=payload.timezone)
    db.add(item); db.flush()
    member_ids = {person_id for person_id, _ in shares}
    item.status = "active" if member_ids <= {user.id} else "pending"
    for person_id, amount in shares:
        db.add(AutopayParticipant(autopay_id=item.id, user_id=person_id, share_amount=amount,
            approval_status="accepted" if person_id == user.id else "pending"))
    group = _group(db, group_id)
    for person_id in member_ids - {user.id}:
        _notify(db, person_id, "autopay_invitation", "New Autopay Request",
            f"{user.display_name or user.username} wants to create a recurring expense: {item.description} ({group.currency} {_money(item.amount)}). Your share is {group.currency} {_money(next((amount for uid, amount in shares if uid == person_id), ZERO))}.",
            group_id=group_id, entity_type="autopay", entity_id=item.id)
    db.commit(); db.refresh(item)
    return {"data": _serialize_autopay(db, item, user.id)}


@router.get("/autopays", summary="List recurring expenses involving the signed-in user")
def list_autopays(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    ids = select(AutopayParticipant.autopay_id).where(AutopayParticipant.user_id == user.id)
    items = db.scalars(select(RecurringAutopay).where(or_(RecurringAutopay.created_by_user_id == user.id, RecurringAutopay.id.in_(ids))).order_by(RecurringAutopay.next_payment_date)).all()
    return {"data": [_serialize_autopay(db, item, user.id) for item in items]}


@router.post("/autopays/{autopay_id}/{action}", summary="Respond to or manage an autopay")
def autopay_action(autopay_id: UUID, action: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if action not in {"accept", "decline", "pause", "resume", "delete"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Autopay action not found.")
    item = db.scalar(select(RecurringAutopay).where(RecurringAutopay.id == autopay_id).with_for_update())
    participant = db.scalar(select(AutopayParticipant).where(AutopayParticipant.autopay_id == autopay_id, AutopayParticipant.user_id == user.id).with_for_update())
    if not item or not participant:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Autopay not found.")
    if action in {"accept", "decline"}:
        if participant.approval_status != "pending": raise HTTPException(status.HTTP_409_CONFLICT, "This request has already been answered.")
        if item.status != "pending": raise HTTPException(status.HTTP_409_CONFLICT, "This autopay request is no longer open.")
        participant.approval_status = "accepted" if action == "accept" else "declined"
        if action == "accept": participant.accepted_at = datetime.now(UTC)
        elif item.status == "pending": item.status = "declined"
        if action == "accept":
            pending = db.scalar(select(func.count()).select_from(AutopayParticipant).where(AutopayParticipant.autopay_id == item.id, AutopayParticipant.approval_status == "pending")) or 0
            declined = db.scalar(select(func.count()).select_from(AutopayParticipant).where(AutopayParticipant.autopay_id == item.id, AutopayParticipant.approval_status == "declined")) or 0
            item.status = "declined" if declined else "active" if pending == 0 else "pending"
        action_text = "accepted" if action == "accept" else "declined"
        now = datetime.now(UTC)
        db.query(Notification).filter(
            Notification.user_id == user.id,
            Notification.type == "autopay_invitation",
            Notification.related_entity_type == "autopay",
            Notification.related_entity_id == item.id,
            Notification.is_read.is_(False),
        ).update({Notification.is_read: True, Notification.read_at: now}, synchronize_session=False)
    else:
        if user.id == item.created_by_user_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a participant can manage their participation.")
        if participant.approval_status != "accepted": raise HTTPException(status.HTTP_409_CONFLICT, "Accept the autopay before managing it.")
        if action == "pause": participant.participation_status = "paused"; participant.paused_at = datetime.now(UTC); item.status = "paused"
        elif action == "resume": participant.participation_status = "active"; participant.paused_at = None; item.status = "active"
        else: participant.participation_status = "deleted"; participant.deleted_at = datetime.now(UTC); item.status = "active"
        action_text = {"pause":"paused", "resume":"resumed", "delete":"withdrew from"}[action]
    creator = db.get(User, item.created_by_user_id)
    _notify(db, item.created_by_user_id, "autopay_update", "Autopay update", f"{user.display_name or user.username} {action_text} {item.description}.", group_id=item.group_id, entity_type="autopay", entity_id=item.id)
    if action in {"pause", "resume", "delete"}:
        _activity(db, item.group_id, user.id, f"autopay_{action}", f"{user.display_name or user.username} {action_text} {item.description}.", "autopay", item.id)
    db.commit(); db.refresh(item)
    return {"data": _serialize_autopay(db, item, user.id)}


def _expense_access(db: Session, expense_id: UUID, user: User) -> tuple[Expense, Membership]:
    expense = db.get(Expense, expense_id)
    if not expense:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Expense not found.")
    membership = _membership(db, expense.group_id, user.id)
    return expense, membership


@router.get("/expenses/{expense_id}", summary="Get an expense and its splits")
def get_expense(expense_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    expense, _ = _expense_access(db, expense_id, user)
    return {"data": _serialize_expense(db, expense)}


@router.patch("/expenses/{expense_id}", summary="Edit an expense")
def update_expense(expense_id: UUID, payload: ExpensePatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    expense, membership = _expense_access(db, expense_id, user)
    if expense.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "Voided expenses cannot be edited.")
    if expense.created_by_user_id != user.id and membership.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the creator or a group administrator can edit this expense.")
    update_expense_record(db, expense, description=payload.description, total_amount=payload.total_amount)
    _activity(db, expense.group_id, user.id, "expense_updated", f"{user.display_name or user.username} updated {expense.description}.", "expense", expense.id)
    db.commit()
    db.refresh(expense)
    return {"data": _serialize_expense(db, expense)}


@router.post("/expenses/{expense_id}/void", summary="Void an expense without deleting history")
def void_expense(expense_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    expense, membership = _expense_access(db, expense_id, user)
    if expense.created_by_user_id != user.id and membership.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the creator or a group administrator can void this expense.")
    if expense.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This expense is already voided.")
    void_expense_record(expense)
    _activity(db, expense.group_id, user.id, "expense_voided", f"{user.display_name or user.username} voided {expense.description}.", "expense", expense.id)
    db.commit()
    return {"data": {"id": str(expense.id), "status": expense.status}}


@router.get("/expenses/{expense_id}/history", summary="Get expense audit history")
def expense_history(expense_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    expense, _ = _expense_access(db, expense_id, user)
    rows = db.execute(select(ActivityEvent, User).outerjoin(User, User.id == ActivityEvent.actor_user_id).where(
        ActivityEvent.group_id == expense.group_id,
        ActivityEvent.entity_type == "expense", ActivityEvent.entity_id == expense.id,
    ).order_by(ActivityEvent.created_at.desc())).all()
    return {"data": [{
        "id": str(event.id), "event_type": event.event_type, "description": event.description,
        "actor_name": (actor.display_name or actor.username) if actor else "Former member",
        "created_at": event.created_at.isoformat(),
    } for event, actor in rows]}


@router.get("/groups/{group_id}/balances", summary="Calculate current group balances")
def group_balances(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    balances = _group_net_balances(db, group_id)
    rows = db.execute(select(User).where(User.id.in_(list(balances))).order_by(User.id)).scalars().all() if balances else []
    return {"data": [{
        "user_id": str(person.id), "username": person.username, "display_name": person.display_name,
        "net_amount": _money(balances[person.id]), "currency": INR,
        "position": "owed_to" if balances[person.id] > 0 else "owes" if balances[person.id] < 0 else "settled",
    } for person in rows]}


@router.get("/balances", summary="List the signed-in user's balances by group")
def personal_balances(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    groups = db.scalars(select(Group).join(Membership, Membership.group_id == Group.id).where(
        Membership.user_id == user.id, Membership.status == "active",
    ).order_by(Group.name)).all()
    balances_by_group = _group_net_balances_many(db, [group.id for group in groups])
    return {"data": [{
        "group_id": str(group.id), "group_name": group.name,
        "net_amount": _money(balances_by_group[group.id].get(user.id, ZERO)),
        "currency": group.currency,
    } for group in groups]}


@router.get("/groups/{group_id}/settlements", summary="List group settlements")
def list_settlements(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    items = db.scalars(select(Settlement).where(Settlement.group_id == group_id).order_by(Settlement.created_at.desc())).all()
    return {"data": _serialize_settlements(db, items)}


@router.get("/groups/{group_id}/settlement-options", summary="List members the signed-in user can settle with")
def settlement_options(group_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _membership(db, group_id, user.id)
    group = _group(db, group_id)
    members = db.execute(
        select(User, Membership).join(Membership, Membership.user_id == User.id)
        .where(Membership.group_id == group_id, Membership.status == "active", User.id != user.id)
        .order_by(User.display_name, User.username)
    ).all()
    options = []
    for person, _membership_row in members:
        outstanding, pending = _pairwise_outstanding(db, group_id, user.id, person.id)
        available = max(ZERO, outstanding - pending)
        if outstanding > ZERO:
            options.append({
                "user_id": str(person.id), "username": person.username,
                "display_name": person.display_name, "currency": group.currency,
                "outstanding_amount": _money(outstanding),
                "pending_amount": _money(pending), "available_amount": _money(available),
            })
    return {"data": options}


@router.get("/settlements", summary="List settlements in the signed-in user's groups")
def list_my_settlements(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    group_ids = select(Membership.group_id).where(
        Membership.user_id == user.id, Membership.status == "active",
    )
    items = db.scalars(select(Settlement).where(Settlement.group_id.in_(group_ids)).order_by(Settlement.created_at.desc())).all()
    return {"data": _serialize_settlements(db, items)}


@router.get("/settlements/{settlement_id}", summary="Get settlement details")
def get_settlement(settlement_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.get(Settlement, settlement_id)
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settlement not found.")
    _membership(db, item.group_id, user.id)
    return {"data": _serialize_settlement(db, item)}


@router.post("/groups/{group_id}/settlements", status_code=status.HTTP_201_CREATED, summary="Propose a settlement")
def create_settlement(group_id: UUID, payload: SettlementCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = create_settlement_proposal(db, group_id=group_id, created_by_user_id=user.id,
        recipient_user_id=payload.recipient_user_id, amount=payload.amount, currency=payload.currency,
        idempotency_key=payload.idempotency_key or str(uuid4()))
    db.commit()
    db.refresh(item)
    return {"data": _serialize_settlement(db, item)}


@router.post("/settlements/{settlement_id}/{action}", summary="Confirm, reject, or cancel a pending settlement")
def transition_settlement(settlement_id: UUID, action: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if action not in {"confirm", "reject", "cancel"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settlement action not found.")
    item = db.scalar(select(Settlement).where(Settlement.id == settlement_id).with_for_update())
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settlement not found.")
    _membership(db, item.group_id, user.id)
    if item.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only pending settlements can be changed.")
    if action in {"confirm", "reject"} and user.id != item.recipient_user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the recipient can confirm or reject a settlement.")
    if action == "cancel" and user.id != item.created_by_user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the creator can cancel a pending settlement.")
    item.status = {"confirm": "confirmed", "reject": "rejected", "cancel": "cancelled"}[action]
    item.responded_at = datetime.now(UTC)
    recipient = db.get(User, item.recipient_user_id)
    payer = db.get(User, item.payer_user_id)
    notify_user = item.payer_user_id if user.id == item.recipient_user_id else item.recipient_user_id
    group = _group(db, item.group_id)
    _notify(db, notify_user, "settlement_response", "Settlement update", f"{user.display_name or user.username} {item.status} a settlement for {group.name}.", group_id=group.id, entity_type="settlement", entity_id=item.id)
    _activity(db, group.id, user.id, f"settlement_{item.status}", f"{user.display_name or user.username} {item.status} a proposed settlement.", "settlement", item.id)
    db.commit()
    return {"data": _serialize_settlement(db, item)}


@router.get("/notifications", summary="List notifications for the signed-in user")
def list_notifications(limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = select(Notification).where(Notification.user_id == user.id).order_by(Notification.created_at.desc())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.limit(limit).offset(offset)).all()
    autopay_ids = {item.related_entity_id for item in items
        if item.type == "autopay_invitation" and item.related_entity_type == "autopay" and item.related_entity_id}
    autopay_states: dict[UUID, tuple[str, str]] = {}
    if autopay_ids:
        rows = db.execute(select(AutopayParticipant.autopay_id, AutopayParticipant.approval_status, RecurringAutopay.status)
            .join(RecurringAutopay, RecurringAutopay.id == AutopayParticipant.autopay_id)
            .where(AutopayParticipant.user_id == user.id, AutopayParticipant.autopay_id.in_(autopay_ids))).all()
        autopay_states = {autopay_id: (approval_status, autopay_status) for autopay_id, approval_status, autopay_status in rows}
    return _collection([{
        "id": str(item.id), "type": item.type, "title": item.title, "body": item.body,
        "group_id": str(item.group_id) if item.group_id else None,
        "related_entity_type": item.related_entity_type,
        "related_entity_id": str(item.related_entity_id) if item.related_entity_id else None,
        "related_entity_status": ("closed" if autopay_states[item.related_entity_id][0] == "pending" and autopay_states[item.related_entity_id][1] != "pending"
            else autopay_states[item.related_entity_id][0]) if item.related_entity_id in autopay_states else None,
        "is_read": item.is_read, "created_at": item.created_at.isoformat(),
    } for item in items], total, limit, offset)


@router.get("/notifications/unread-count", summary="Get unread notification count")
def unread_notification_count(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    count = db.scalar(select(func.count()).select_from(Notification).where(Notification.user_id == user.id, Notification.is_read.is_(False))) or 0
    return {"data": {"unread_count": count}}


@router.post("/notifications/{notification_id}/read", summary="Mark an owned notification as read")
def mark_notification_read(notification_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == user.id).with_for_update())
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found.")
    if not item.is_read:
        item.is_read = True
        item.read_at = datetime.now(UTC)
        db.commit()
    return {"data": {"id": str(item.id), "is_read": item.is_read}}


@router.post("/notifications/read-all", summary="Mark all owned notifications as read")
def mark_all_notifications_read(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    now = datetime.now(UTC)
    result = db.query(Notification).filter(Notification.user_id == user.id, Notification.is_read.is_(False)).update(
        {Notification.is_read: True, Notification.read_at: now}, synchronize_session=False,
    )
    db.commit()
    return {"data": {"updated_count": result}}


@router.get("/activity", summary="List activity in the signed-in user's groups")
def list_activity(limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    group_ids = select(Membership.group_id).where(Membership.user_id == user.id, Membership.status == "active")
    query = select(ActivityEvent, User).outerjoin(User, User.id == ActivityEvent.actor_user_id).where(ActivityEvent.group_id.in_(group_ids)).order_by(ActivityEvent.created_at.desc())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.limit(limit).offset(offset)).all()
    data = [{
        "id": str(event.id), "group_id": str(event.group_id), "event_type": event.event_type,
        "description": event.description, "actor_name": (actor.display_name or actor.username) if actor else "Former member",
        "entity_type": event.entity_type, "entity_id": str(event.entity_id) if event.entity_id else None,
        "created_at": event.created_at.isoformat(),
    } for event, actor in rows]
    return _collection(data, total, limit, offset)


@router.get("/users/me", summary="Get the signed-in user's profile")
def get_profile(user: User = Depends(get_current_user)):
    cooldown_days = settings.username_change_cooldown_days
    next_username_change_at = None
    if user.username_changed_at and cooldown_days:
        next_username_change_at = (_utc(user.username_changed_at) + timedelta(days=cooldown_days)).isoformat()
    return {"data": {"id": str(user.id), "username": user.username, "email": user.email, "display_name": user.display_name, "timezone": user.timezone, "is_email_verified": user.is_email_verified, "created_at": user.created_at.isoformat(), "username_changed_at": user.username_changed_at.isoformat() if user.username_changed_at else None, "username_change_cooldown_days": cooldown_days, "next_username_change_at": next_username_change_at}}


@router.patch("/users/me", summary="Update the signed-in user's profile")
def update_profile(payload: ProfilePatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    # Serialize profile mutations so concurrent requests cannot race the cooldown check.
    user = db.scalar(select(User).where(User.id == user.id).with_for_update()) or user
    if payload.display_name is None and payload.username is None and payload.timezone is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Provide a profile value to update.")
    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
    if payload.timezone is not None:
        user.timezone = payload.timezone
    if payload.username is not None:
        username = payload.username.strip().lower()
        if username != user.username.lower():
            now = datetime.now(UTC)
            cooldown_days = settings.username_change_cooldown_days
            if user.username_changed_at and cooldown_days:
                available_at = _utc(user.username_changed_at) + timedelta(days=cooldown_days)
                if now < available_at:
                    remaining = max(1, (available_at - now).days + bool((available_at - now).seconds))
                    raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, f"You can change your username again in {remaining} days.")
            if db.scalar(select(User.id).where(func.lower(User.username) == username, User.id != user.id)):
                raise HTTPException(status.HTTP_409_CONFLICT, "That username is already in use.")
            user.username = username
            user.username_changed_at = now
    user.updated_at = datetime.now(UTC)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "That username is already in use.")
    return get_profile(user)


@router.post("/auth/change-password", summary="Change the signed-in user's password")
def change_password(payload: ChangePassword, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not user.hashed_password or not verify_password(payload.current_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect.")
    if payload.current_password == payload.new_password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose a different new password.")
    user.hashed_password = hash_password(payload.new_password)
    user.updated_at = datetime.now(UTC)
    db.commit()
    return {"message": "Password updated. Sign in again with your new password."}


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, summary="End the current client session")
def logout(_user: User = Depends(get_current_user)):
    # Access tokens are short lived and held only in memory by the SPA. There
    # is no server-side refresh session to revoke in the current architecture.
    return Response(status_code=status.HTTP_204_NO_CONTENT)
