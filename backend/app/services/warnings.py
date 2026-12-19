"""Reviewing a sheet's warnings, and who gets to see which notes.

A warning stays open until someone with edit rights settles it, in one of
three ways:

  confirmed   read it, checked the scan, the value stands as extracted
  corrected   the sheet was edited. Saving any edit closes EVERY open warning
              this way: the person saving has had the whole sheet in front of
              them, and asking them to go back and close each warning again
              was the same work twice
  rejected    the change the warning reports was wrong and is taken back -
              only for a warning that reports a change (it carries `undo`)

Any of them can be reopened; reopening a rejection puts the change back. Every
one is written to `warning_reviews`, which is never updated or deleted from, so
the panel can always answer "who said this was fine, and when". A rejection
changes the sheet's content, so it also goes to the edit log (services/edits).

Info is never reviewed — there is nothing on the sheet to decide — and is only
ever shown to superadmins.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models.document import Revision, WarningReview
from app.models.user import User
from app.pipeline.warnings import (
    CONFIRMED, CORRECTED, OPEN, REJECTED, RESOLVED_STATUSES, WARNING,
    normalize_warnings, visible_warnings,
)
from app.services import edits

REOPENED = "reopened"
REVIEW_ACTIONS = (CONFIRMED, CORRECTED, REJECTED)


def sees_info(user: User | None) -> bool:
    return user is not None and user.role == "superadmin"


def visible_to(user: User | None, warnings) -> list[dict]:
    """What the API sends. `undo` stays here - it can hold a whole table - and
    the panel is told only whether there is one."""
    out = []
    for warning in visible_warnings(warnings, include_info=sees_info(user)):
        warning = dict(warning)
        warning["rejectable"] = bool(warning.pop("undo", None))
        out.append(warning)
    return out


def _find(revision: Revision, warning_id: str) -> tuple[list[dict], dict]:
    warnings = normalize_warnings(revision.warnings)
    for warning in warnings:
        if warning["id"] == warning_id:
            return warnings, warning
    raise NotFoundError("Warning")


def _log(db: Session, revision: Revision, warning: dict, action: str,
         user: User, note: str | None) -> WarningReview:
    entry = WarningReview(
        revision_id=revision.id,
        **edits.sheet_of(revision),
        warning_id=warning["id"],
        warning_code=warning["code"],
        warning_message=warning.get("message"),
        action=action,
        user_id=user.id,
        username=user.username,
        user_full_name=user.full_name,
        note=(note or "").strip() or None,
    )
    db.add(entry)
    return entry


def _close(warning: dict, action: str, user: User, note: str | None) -> None:
    warning.update({
        "status": action,
        "resolved_by_id": user.id,
        "resolved_by": user.full_name or user.username,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
        "note": (note or "").strip() or None,
    })


def resolve(db: Session, revision: Revision, warning_id: str, action: str,
            user: User, note: str | None = None) -> WarningReview:
    """Close one open warning. Does not commit, so the caller decides what
    else happens in the same transaction."""
    if action not in REVIEW_ACTIONS:
        raise UnprocessableError(f"action must be one of {list(REVIEW_ACTIONS)}")

    warnings, warning = _find(revision, warning_id)
    if warning["severity"] != WARNING:
        raise UnprocessableError("Info notes are not reviewed")
    if warning["status"] != OPEN:
        raise ConflictError(f"Warning already {warning['status']}")

    if action == REJECTED and warning.get("undo"):
        # A warning that reports a change has that change taken back on
        # rejection. One that only flags a rule the sheet fails (no `undo`) is
        # still rejectable: rejecting it is the operator saying "not a problem",
        # and it simply closes as rejected with nothing to reverse.
        _apply_change(db, revision, warning, user, undo=True, note=note)

    _close(warning, action, user, note)
    # Reassigned, never mutated in place: SQLAlchemy does not see a change
    # inside a JSONB list, and the open count is recomputed on flush from this.
    revision.warnings = warnings
    return _log(db, revision, warning, action, user, note)


def resolve_all_open(db: Session, revision: Revision, user: User,
                     note: str | None = None) -> int:
    """Close every open warning as corrected - what saving an edit does. Does
    not commit: it happens in the edit's own transaction, so an edit that fails
    closes nothing."""
    warnings = normalize_warnings(revision.warnings)
    closed = [w for w in warnings if w["severity"] == WARNING and w["status"] == OPEN]
    for warning in closed:
        _close(warning, CORRECTED, user, note)
        _log(db, revision, warning, CORRECTED, user, note)
    if closed:
        revision.warnings = warnings
    return len(closed)


def reopen(db: Session, revision: Revision, warning_id: str, user: User,
           note: str | None = None) -> WarningReview:
    """Reopening a rejection puts the change back: the rejection was the only
    thing that took it away."""
    warnings, warning = _find(revision, warning_id)
    if warning["status"] not in RESOLVED_STATUSES:
        raise ConflictError("Warning is not reviewed")
    if warning["status"] == REJECTED and warning.get("undo"):
        _apply_change(db, revision, warning, user, undo=False, note=note)
    _clear(warning)
    revision.warnings = warnings
    return _log(db, revision, warning, REOPENED, user, note)


def reopen_corrected(db: Session, revision: Revision, user: User,
                     note: str) -> int:
    """Reopen every warning closed by a correction or a rejection. Used when
    the corrections themselves are thrown away: the fix a "corrected" vouched
    for no longer exists, and the change a rejection took back is in the
    pipeline's output again. A confirmation vouched for the extraction, which is
    what a reset restores, so it stands."""
    warnings = normalize_warnings(revision.warnings)
    reopened = [w for w in warnings if w["status"] in (CORRECTED, REJECTED)]
    for warning in reopened:
        _clear(warning)
        _log(db, revision, warning, REOPENED, user, note)
    if reopened:
        revision.warnings = warnings
    return len(reopened)


def _clear(warning: dict) -> None:
    warning["status"] = OPEN
    for key in ("resolved_by_id", "resolved_by", "resolved_at", "note"):
        warning.pop(key, None)


# ─── Taking a change back ───────────────────────────────────────────────────
def _item_key(value: str) -> str:
    """An item as the archive stores it. The item repair runs after the final
    pass, so the value a warning names may since have been rewritten."""
    from app.pipeline.core import normalize_item_number
    fixed, status, _ = normalize_item_number(value)
    return value if status == "invalid" else fixed


def _item_holders(title_block: dict, text: dict) -> list[dict]:
    return [h for h in (title_block, text) if "item_number" in h]


def _apply_change(db: Session, revision: Revision, warning: dict, user: User, *,
                  undo: bool, note: str | None) -> None:
    """Take the warning's change back (`undo`) or put it back. Every check runs
    before anything is written, so a refusal leaves the sheet as it was."""
    from app.pipeline.core import clean_item_numbers
    from app.services import documents as doc_service

    title_block = copy.deepcopy(revision.title_block or {})
    text = copy.deepcopy(revision.text_structured or {})
    holders = {"title_block": title_block, "text_structured": text}
    ops = warning.get("undo") or []

    for op in ops:
        if op.get("op") != "set":
            continue
        expected = op.get("after") if undo else op.get("before")
        current = holders.get(op.get("target"), {}).get(op.get("key"))
        if edits.canonical(current) != edits.canonical(expected):
            raise ConflictError(
                f"{op.get('key')} has been changed since; edit it by hand instead. "
                f"Nothing was changed.")

    for op in ops:
        kind = op.get("op")
        if kind == "set":
            holders[op["target"]][op["key"]] = op.get("before") if undo else op.get("after")
        elif kind == "remove_items":
            values = [str(v) for v in op.get("values") or []]
            holders_with_items = _item_holders(title_block, text)
            if undo:
                gone = {_item_key(v) for v in values} | set(values)
                for holder in holders_with_items:
                    holder["item_number"] = [
                        v for v in holder.get("item_number") or [] if v not in gone]
            else:
                back = [_item_key(v) for v in values]
                for holder in holders_with_items or [title_block]:
                    holder["item_number"] = clean_item_numbers(
                        [*(holder.get("item_number") or []), *back])
        elif kind == "replace_items":
            for holder in _item_holders(title_block, text):
                items = list(holder.get("item_number") or [])
                for pair in op.get("pairs") or []:
                    before, after = str(pair[0]), str(pair[1])
                    also_printed = bool(pair[2]) if len(pair) > 2 else False
                    if undo and after in items:
                        at = items.index(after)
                        # Restored beside the repaired form when that form was
                        # printed too; in its place when the repair made it.
                        items[at:at + 1] = [after, before] if also_printed else [before]
                    elif not undo and before in items:
                        items = [after if v == before else v for v in items]
                holder["item_number"] = clean_item_numbers(items)

    changes = edits.diff(revision.title_block, title_block,
                         revision.text_structured, text)
    revision.title_block = title_block
    revision.text_structured = text
    doc_service.touch_edited(revision, user.id)
    edits.log(db, revision, user, edits.REJECT if undo else edits.UNREJECT,
              changes, warning=warning, note=note)


def log_for(db: Session, revision: Revision) -> list[dict]:
    """Newest first. `current` is false for an entry about a warning the sheet
    no longer carries — it was reprocessed since, and the log is the only place
    that review still exists."""
    live = {w["id"] for w in normalize_warnings(revision.warnings)}
    entries = db.execute(
        select(WarningReview)
        .where(WarningReview.revision_id == revision.id)
        .order_by(WarningReview.created_at.desc(), WarningReview.id.desc())
    ).scalars().all()
    return [{
        "id": e.id,
        "warning_id": e.warning_id,
        "warning_code": e.warning_code,
        "warning_message": e.warning_message,
        "action": e.action,
        "user_id": e.user_id,
        "username": e.username,
        "user_full_name": e.user_full_name,
        "note": e.note,
        "created_at": e.created_at,
        "current": e.warning_id in live,
    } for e in entries]
