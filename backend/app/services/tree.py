"""The document tree.

The tree is not stored — it is derived from the parsed drawing number on each
document, so it can never drift out of sync with the documents themselves. At
800k rows the grouped counts run off the composite index on the tree columns.

    ریشه
    └── <کد اصلی> / <واحد> / <بخش> / <دپارتمان> / <زیردپارتمان> / اسناد

There is one tree. A number that follows GS-Y-00 is split by the standard; any
other number by its own groups, into the same five levels (see
`app.services.documents.tree_levels`) — so a series of drawings that follows
some other numbering still sits together, among everything else.

Level names are Persian in the API response because they are shown verbatim in
the panel; the codes stay as printed on the sheet.
"""
from __future__ import annotations

from sqlalchemy import Select, String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.models.document import Document

# Ordered tree levels: (key, column, Persian label)
LEVELS: list[tuple[str, str, str]] = [
    ("group", "tree_group", "کد اصلی"),
    ("unit", "tree_unit", "واحد"),
    ("section", "tree_section", "بخش"),
    ("dept", "tree_dept", "دپارتمان"),
    ("subdept", "tree_subdept", "زیردپارتمان"),
]

LEVEL_KEYS = [key for key, _, _ in LEVELS]


def apply_path(stmt: Select, path: list[str]) -> Select:
    """Constrain a query to a tree path, e.g. ["34", "04", "01"]."""
    for value, (_, column, _) in zip(path, LEVELS):
        stmt = stmt.where(getattr(Document, column) == value)
    return stmt


def list_children(db: Session, path: list[str]) -> dict:
    """Children of a node.

    Returns either the next level of folders, or — once the path is complete —
    a marker telling the caller to list documents instead.
    """
    depth = len(path)
    if depth >= len(LEVELS):
        return {"kind": "documents", "level": None, "children": []}

    key, column, label = LEVELS[depth]
    col = getattr(Document, column)

    stmt = apply_path(
        select(col, func.count(Document.id)).where(col.isnot(None)),
        path,
    ).group_by(col).order_by(col)

    children = [
        {"key": key, "code": code, "label": label, "document_count": count,
         "path": path + [code]}
        for code, count in db.execute(stmt).all()
    ]
    return {"kind": "folders", "level": {"key": key, "label": label},
            "children": children}


def root_summary(db: Session) -> dict:
    """Top of the tree: how many documents it holds."""
    total = db.execute(select(func.count(Document.id))).scalar_one()
    return {"total": total}


def breadcrumb(path: list[str]) -> list[dict]:
    return [
        {"key": LEVELS[i][0], "label": LEVELS[i][2], "code": code,
         "path": path[: i + 1]}
        for i, code in enumerate(path[: len(LEVELS)])
    ]


def search_paths(db: Session, q: str, limit: int = 60) -> list[dict]:
    """Which branches contain documents matching `q`.

    This is what makes the tree searchable rather than just browsable: instead
    of hunting level by level, the operator types part of a drawing number, an
    item number or a description and gets back the exact branches to open, with
    how many hits are in each.
    """
    needle = f"%{q.strip()}%"
    columns = [getattr(Document, column) for _, column, _ in LEVELS]

    clauses = [
        Document.full_number.ilike(needle),
        Document.description.ilike(needle),
        Document.contractor.ilike(needle),
        cast(Document.item_numbers, String).ilike(needle),
    ]
    # The panel shows drawing numbers without their dashes (340208K80588) while
    # they are stored with them (34-02-08-K-80-588): match the number with its
    # dashes stripped too, so either form finds the branch.
    compact = q.strip().replace("-", "")
    if compact:
        clauses.append(func.replace(Document.full_number, "-", "").ilike(f"%{compact}%"))

    stmt = (
        select(*columns, func.count(Document.id).label("hits"))
        .where(or_(*clauses))
        .group_by(*columns)
        .order_by(func.count(Document.id).desc())
        .limit(limit)
    )

    results = []
    for row in db.execute(stmt).all():
        codes = [c for c in row[:-1] if c]
        if not codes:
            continue
        results.append({
            "path": codes,
            "labels": [LEVELS[i][2] for i in range(len(codes))],
            "document_count": row[-1],
        })
    return results
