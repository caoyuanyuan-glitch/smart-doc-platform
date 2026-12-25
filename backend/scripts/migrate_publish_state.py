#!/usr/bin/env python3
"""Mark historical AI-PAGE-REVIEW residues as suppressed when the channel is off.

Idempotent. Default is --dry-run. Use --apply to write.
Rows whose hold_reason starts with ruled_fp: are left unchanged.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.crud.review import get_issues
from app.database import SessionLocal
from app.models.review import Review
from app.review_engine.page_review import page_review_enabled

PAGE_REVIEW_RULE = "AI-PAGE-REVIEW"
CHANNEL_DISABLED_REASON = "channel_disabled"


def _val(issue, key, default=""):
    if isinstance(issue, dict):
        return issue.get(key, default)
    return getattr(issue, key, default)


def _set(issue, key, value):
    if isinstance(issue, dict):
        issue[key] = value
    else:
        setattr(issue, key, value)


def should_suppress_page_review_residue(issue, *, channel_enabled, skip_ruled_fp=True):
    rule = str(_val(issue, "rule") or "").strip().upper()
    if rule != PAGE_REVIEW_RULE:
        return False
    if channel_enabled:
        return False
    state = str(_val(issue, "publish_state") or "").strip().lower()
    if state == "suppressed":
        return False
    reason = str(_val(issue, "hold_reason") or "")
    return not (skip_ruled_fp and reason.startswith("ruled_fp:"))


def migrate_issues(issues, *, apply=False, channel_enabled=False, skip_ruled_fp=True):
    scanned = 0
    candidates = []
    skipped = 0
    for issue in issues or []:
        scanned += 1
        if should_suppress_page_review_residue(
            issue, channel_enabled=channel_enabled, skip_ruled_fp=skip_ruled_fp
        ):
            candidates.append(issue)
        else:
            skipped += 1
    suppressed = 0
    if apply:
        for issue in candidates:
            _set(issue, "publish_state", "suppressed")
            _set(issue, "hold_reason", CHANNEL_DISABLED_REASON)
            suppressed += 1
    return {
        "scanned": scanned,
        "to_suppress": len(candidates),
        "suppressed": suppressed,
        "skipped": skipped,
        "dry_run": not apply,
    }


def load_all_issues(db):
    issues = []
    for review in db.query(Review).all():
        issues.extend(get_issues(db, review_id=review.id))
    return issues


def migrate_publish_state(*, apply=False, skip_ruled_fp=True, db=None):
    own_session = db is None
    session = db or SessionLocal()
    try:
        issues = load_all_issues(session)
        summary = migrate_issues(
            issues,
            apply=apply,
            channel_enabled=page_review_enabled(),
            skip_ruled_fp=skip_ruled_fp,
        )
        if apply and summary["suppressed"]:
            session.commit()
        return summary
    finally:
        if own_session:
            session.close()


def main():
    parser = argparse.ArgumentParser(description="Migrate historical publish_state for page-review residues.")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Plan only (default)")
    parser.add_argument("--apply", action="store_true", help="Write suppressed markers")
    parser.add_argument(
        "--include-ruled-fp",
        action="store_true",
        help="Also migrate rows whose hold_reason starts with ruled_fp:",
    )
    args = parser.parse_args()
    summary = migrate_publish_state(
        apply=bool(args.apply),
        skip_ruled_fp=not args.include_ruled_fp,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
