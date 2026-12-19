"""Tree navigation.

The tree mirrors the GS-Y-00 drawing number, one level per group:

    34   -   04    -   01     -  M   -  U4      -  501
    کد اصلی  واحد     بخش       دپارتمان زیردپارتمان  شماره

A number that does not follow the standard is filed in the same tree by its
own groups. There is one tree.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.document import TreeResponse, TreeRoot
from app.services import tree as tree_service

router = APIRouter(prefix="/tree", tags=["tree"])


@router.get("", response_model=TreeRoot, summary="Root of the document tree")
def get_root(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return TreeRoot(**tree_service.root_summary(db))


@router.get("/search", summary="Which branches contain documents matching a query")
def search(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    q: str = Query(..., min_length=1),
):
    return {"query": q, "paths": tree_service.search_paths(db, q)}


@router.get("/browse", response_model=TreeResponse, summary="Children of a tree node")
def browse(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    path: list[str] = Query(default=[], description="Codes from the root down"),
):
    path = path[: len(tree_service.LEVELS)]
    result = tree_service.list_children(db, path)
    return TreeResponse(
        kind=result["kind"],
        level=result["level"],
        breadcrumb=tree_service.breadcrumb(path),
        children=result["children"],
    )
