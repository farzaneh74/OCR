"""The edit log: who changed what on a sheet, and when.

Every write a person makes to a sheet's content goes through here - an edit, a
reset back to the pipeline's output, a warning rejected (which takes a change
back) or reopened after a rejection (which puts it back). Each is one row in
`revision_edits`, never updated or deleted, holding the fields that changed
with their values before and after.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.document import Revision, RevisionEdit
from app.models.user import User

EDIT = "edit"
RESET = "reset"
REJECT = "reject"
UNREJECT = "unreject"
# The pipeline was run again on a corrected sheet, discarding the corrections.
REPROCESS = "reprocess"
# The revision itself was deleted. `user` is None when the system deleted it -
# a re-ingest of the same file replacing its earlier run.
DELETE = "delete"

# What a person can see and change. Keys the pipeline derives from these -
# drawing_number_core, drawing_number_status, drawing_number_raw - move with
# them and would only repeat the same change in other words.
TITLE_BLOCK_FIELDS = ("drawing_number", "sheet_number", "revision", "description",
                      "contractor", "size", "scale", "issue", "item_number")
TEXT_FIELDS = ("bill_of_material", "bill_of_material_columns", "revision_list",
               "reference_dwg", "other_texts")


# Keys the pipeline writes beside a reference row's number. They are derived
# from it, never typed, and differ between a row the pipeline expanded and the
# same row handed back by the final pass - not a change anybody made.
_BOOKKEEPING_KEYS = {"drawing_number_status", "drawing_number_notes"}


def canonical(value: Any) -> Any:
    """A value as the page shows it, for comparing two of them.

    A missing key, None, "" and [] all read as "nothing", surrounding spaces
    are not seen, and a row missing a key is the row with that key empty - the
    page fills every column in. A change between two such forms is not one
    anybody made, and must not be logged as one or refuse a rejection.
    """
    if isinstance(value, str):
        value = value.strip()
        return value or None
    if isinstance(value, dict):
        out = {k: canonical(v) for k, v in value.items() if k not in _BOOKKEEPING_KEYS}
        out = {k: v for k, v in out.items() if v is not None}
        return out or None
    if isinstance(value, (list, tuple)):
        out = [canonical(v) for v in value]
        return out or None
    return value


def diff(before_tb: dict | None, after_tb: dict | None,
         before_text: dict | None, after_text: dict | None) -> list[dict]:
    changes: list[dict] = []
    for fields, before, after in ((TITLE_BLOCK_FIELDS, before_tb, after_tb),
                                  (TEXT_FIELDS, before_text, after_text)):
        before, after = before or {}, after or {}
        for field in fields:
            old, new = canonical(before.get(field)), canonical(after.get(field))
            if old != new:
                changes.append({"field": field, "before": old, "after": new})
    return changes


def sheet_of(revision: Revision) -> dict:
    """Which sheet an entry is about, copied in: the revision may be deleted,
    and the entry must still say what it was about."""
    document = revision.document
    return {"document_number": document.full_number if document is not None else None,
            "revision_code": revision.revision_code}


def log(db: Session, revision: Revision, user: User | None, action: str,
        changes: list[dict], *, warning: dict | None = None,
        note: str | None = None) -> RevisionEdit:
    """Does not commit: an entry is written in the same transaction as the
    change it describes, so a change that fails leaves no entry."""
    entry = RevisionEdit(
        revision_id=revision.id,
        **sheet_of(revision),
        action=action,
        changes=changes,
        warning_id=warning["id"] if warning else None,
        warning_code=warning["code"] if warning else None,
        user_id=user.id if user else None,
        username=user.username if user else None,
        user_full_name=user.full_name if user else None,
        note=(note or "").strip() or None,
    )
    db.add(entry)
    return entry


def log_for(db: Session, revision: Revision) -> list[dict]:
    """Newest first."""
    entries = db.execute(
        select(RevisionEdit)
        .where(RevisionEdit.revision_id == revision.id)
        .order_by(RevisionEdit.created_at.desc(), RevisionEdit.id.desc())
    ).scalars().all()
    return [{
        "id": e.id,
        "action": e.action,
        "changes": e.changes or [],
        "warning_id": e.warning_id,
        "warning_code": e.warning_code,
        "user_id": e.user_id,
        "username": e.username,
        "user_full_name": e.user_full_name,
        "note": e.note,
        "created_at": e.created_at,
    } for e in entries]
