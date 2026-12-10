"""持久化审核队列与通知的行为守护（PR #219 改造）。"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import review as review_api
from app.crud.review import update_review_status
from app.models.document import Document
from app.models.notification import Notification
from app.models.review import Review
import app.database as database


@pytest.fixture
def queue_db(monkeypatch):
    engine = create_engine("sqlite://")
    database.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(database, "SessionLocal", session)
    yield engine, session
    engine.dispose()


def _seed_reviews(session, count=3):
    db = session()
    try:
        db.add(Document(id=1, filename="probe.pdf", file_type="pdf", user_id=7))
        db.commit()
        for i in range(1, count + 1):
            db.add(Review(
                id=i, document_id=1, mode="hybrid", status="queued",
                providers_json='["qwen"]', requested_by=7,
                created_at=datetime.utcnow(),
            ))
        db.commit()
    finally:
        db.close()


def test_queue_position_counts_queued_rows(queue_db):
    _, session = queue_db
    _seed_reviews(session)
    db = session()
    try:
        assert review_api._queue_position(db, 2) == 2
    finally:
        db.close()


def test_claim_is_atomic_and_restores_args(queue_db):
    _, session = queue_db
    _seed_reviews(session)
    first = review_api._claim_next_queued_review()
    second = review_api._claim_next_queued_review()
    assert [t[0] for t in (first, second)] == [1, 2]
    assert first[4] == ["qwen"]
    assert first[5] is None and first[6] is False


def test_terminal_notification_written_once(queue_db):
    _, session = queue_db
    _seed_reviews(session, count=1)
    db = session()
    try:
        review = db.query(Review).filter(Review.id == 1).first()
        update_review_status(db, review.id, "running", 0, "执行中")
        update_review_status(db, review.id, "completed", 3, "审核完成")
        update_review_status(db, review.id, "completed", 3, "重复终态")
        notes = db.query(Notification).filter(Notification.related_review_id == 1).all()
        assert len(notes) == 1
        assert notes[0].title == "审核完成"
        assert notes[0].user_id == 7
    finally:
        db.close()


def test_worker_periodically_reclaims_stale_running(monkeypatch, queue_db):
    """僵死回收不能只在创建接口触发；worker 必须定时扫。"""
    _, session = queue_db
    called = {}

    def fake_reclaim(db, timeout_seconds=900):
        called["timeout"] = timeout_seconds
        return 0

    import app.crud.review as crud_review
    monkeypatch.setattr(crud_review, "reclaim_stale_running_reviews", fake_reclaim)
    review_api._reclaim_stale_reviews_once()
    assert called["timeout"] >= 30
