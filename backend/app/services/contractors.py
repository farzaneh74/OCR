"""The contractor names this archive already knows about.

The set of contractors on a plant this size is small and closed — a few dozen
firms over the archive's whole life. The model does not know that. It reads a
hand-lettered name off a scan and writes its best transcription, so the same
firm arrives as `Italimpianti`, `italianpiantic`, `ITALIMPIANT1` and
`Italimplanti`, and `SELECT DISTINCT contractor FROM documents` returns four
companies where there is one. Nothing downstream can undo that: by the time the
value is stored, the evidence that the sheet said the same thing as a thousand
others is gone.

So the values already in the archive are fed back into the prompt. If the sheet
shows a firm we have seen before, the model is asked to reuse the spelling it is
given rather than invent a fourth variant of it. This cannot be an enum — a
genuinely new contractor has to be able to get in, and the first sheet of a new
one would otherwise be forced onto the nearest existing name, which is a worse
failure than a typo.

The list is CLUSTERED before it is offered. Read straight off the column it
would otherwise carry the very pollution it exists to prevent: forty rows that
are twelve firms, four of them teaching `ITALIMPIANTIC` back as if it were a
company. Spellings that differ only in case or spacing are first counted as
one - the archive stores contractors lower-case, see `contractor_display` - and
near-identical spellings are then grouped with `contractor_match`, the same test
the write path decides with, so the vocabulary and the correction can never
disagree. Each group contributes only its most-used spelling. Forty firms, not
forty transcriptions.

The list is read once every `_CACHE_TTL_SECONDS` rather than per sheet. It
changes on the timescale of a procurement contract, and this runs on every sheet
of an 800k-sheet import.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from typing import List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.pipeline.core import contractor_display, contractor_key, contractor_match

log = get_logger(__name__)

# Firms, not spellings. Clusters are ordered by how often their leading name
# appears, so the cap keeps the firms that carry the archive and drops the long
# tail — which, once the variants have been folded in, is a tail of genuinely
# rare contractors rather than of misreadings.
KNOWN_CONTRACTOR_LIMIT = 40

_CACHE_TTL_SECONDS = 300

_lock = threading.Lock()
_cached: Optional[List[str]] = None
_cached_at: float = 0.0


def cluster_spellings(rows: List[Tuple[str, int]]) -> List[List[Tuple[str, int]]]:
    """Group spellings that are probably one firm, most-used first within each.

    `rows` are the column's values with their counts, as read. Values that
    differ only in case or spacing are counted as the one stored form first -
    "ITALIMPIANTI" (300) and "italimpianti" (250) are 550 of "italimpianti" -
    so the spelling that leads a group is the one the archive really uses most,
    not whichever case variant happened to be written most often. Every entry in
    the result is in that stored form.

    Ordered by count descending, which is what makes the first member of a
    cluster its head: the spelling the archive already agrees on is the one
    every later variant is compared against, so a common misreading cannot pull
    a group away from the name that carries it.
    """
    totals: Counter = Counter()
    for name, count in rows:
        shown = contractor_display(name)
        if shown:
            totals[shown] += count or 0

    clusters: List[List[Tuple[str, int]]] = []
    # Stable, so spellings with equal counts keep the order they arrived in.
    for name, count in sorted(totals.items(), key=lambda item: -item[1]):
        key = contractor_key(name)
        if not key:
            continue
        for cluster in clusters:
            if contractor_match(key, contractor_key(cluster[0][0])):
                cluster.append((name, count))
                break
        else:
            clusters.append([(name, count)])
    return clusters


def _query(db: Session) -> List[str]:
    from app.models.document import Document

    rows = db.execute(
        select(Document.contractor, func.count(Document.id).label("n"))
        .where(Document.contractor.isnot(None), Document.contractor != "")
        .group_by(Document.contractor)
        .order_by(func.count(Document.id).desc())
    ).all()
    # Every spelling is read, and only then clustered and capped. Capping first
    # would spend the forty slots on forty transcriptions of a dozen firms —
    # which is the failure this list is here to stop, committed by the list.
    clusters = cluster_spellings([(r[0], r[1]) for r in rows])
    return [cluster[0][0] for cluster in clusters[:KNOWN_CONTRACTOR_LIMIT]]


def known_contractors(db: Session, *, force: bool = False) -> List[str]:
    """Contractor names already in the archive, most-used first.

    Returns an empty list on any failure. This is a prompt hint, not a
    correctness input: a sheet must still process when the database is briefly
    unreachable, and an empty list simply means the model is not offered any
    prior spellings for that one.
    """
    global _cached, _cached_at

    with _lock:
        fresh = _cached is not None and (time.monotonic() - _cached_at) < _CACHE_TTL_SECONDS
        if fresh and not force:
            return list(_cached or [])

    try:
        values = _query(db)
    except Exception as exc:
        log.warning("could not read known contractors: %s", exc)
        # Serve a stale list rather than nothing — an old list is still a
        # better prior than none, and this failure is usually transient.
        with _lock:
            return list(_cached or [])

    with _lock:
        _cached = values
        _cached_at = time.monotonic()
    return list(values)


def reset_cache() -> None:
    """Drop the cache. For tests, and for after a bulk contractor correction."""
    global _cached, _cached_at
    with _lock:
        _cached = None
        _cached_at = 0.0
