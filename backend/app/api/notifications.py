from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.auth import get_current_active_user
from app.database import get_db
from app.models.notification import Notification
from app.schemas.user import UserOut

router = APIRouter()


def _serialize(row: Notification) -> dict:
    return {
        "id": row.id,
        "type": row.type,
        "title": row.title,
        "content": row.content or "",
        "related_review_id": row.related_review_id,
        "is_read": bool(row.is_read),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("")
def list_notifications(
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    safe_limit = max(1, min(int(limit or 50), 200))
    rows = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id)
        .order_by(Notification.id.desc())
        .limit(safe_limit)
        .all()
    )
    return {"items": [_serialize(row) for row in rows]}


@router.get("/unread-count")
def unread_notification_count(
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    count = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.is_read.is_(False))
        .count()
    )
    return {"count": int(count)}


@router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    row = (
        db.query(Notification)
        .filter(Notification.id == notification_id, Notification.user_id == current_user.id)
        .first()
    )
    if not row:
        return {"success": False}
    row.is_read = True
    db.commit()
    return {"success": True, "item": _serialize(row)}


@router.post("/read-all")
def mark_all_notifications_read(
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    db.query(Notification).filter(
        Notification.user_id == current_user.id, Notification.is_read.is_(False)
    ).update({Notification.is_read: True}, synchronize_session=False)
    db.commit()
    return {"success": True}
