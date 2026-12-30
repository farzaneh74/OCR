"""Every delete button and the user on/off switch, as SQL Server would see them.

The suite runs on SQLite, which accepted a condition SQL Server refuses
("... IN (...) = 1"), so every delete in the panel failed in production while
its tests passed. Here each request runs for real, with the delete rules carried
out as they are on SQL Server, and every statement it sends is also written out
in SQL Server's dialect and checked.
"""
from __future__ import annotations

import re

import pytest
from sqlalchemy import event
from sqlalchemy.dialects.mssql.pyodbc import dialect
from sqlalchemy.engine import Engine

from app.models.document import Document, IngestBatch, Revision, RevisionEdit
from app.models.user import User

pytestmark = pytest.mark.integration


@pytest.fixture()
def sent(monkeypatch):
    from app.db import mssql
    monkeypatch.setattr(mssql, "EMULATE_ON_DELETE", {"sqlite"})
    server = dialect()
    statements: list[str] = []

    def record(_conn, element, many, params, _options):
        if hasattr(element, "compile") and not getattr(element, "is_ddl", False):
            keys = list(params) or (list(many[0]) if many else None)
            statements.append(re.sub(r"\s+", " ", str(
                element.compile(dialect=server, column_keys=keys))))

    event.listen(Engine, "before_execute", record)
    yield statements
    event.remove(Engine, "before_execute", record)
    assert statements
    for sql in statements:
        assert not re.search(r"\)\) = [01]\b", sql), f"SQL Server refuses this: {sql}"


def test_a_user_is_switched_off_and_on_again(superadmin_client, viewer_client, viewer_user, sent):
    url = f"/api/v1/users/{viewer_user.id}"
    answer = superadmin_client.patch(url, json={"is_active": False})
    assert answer.status_code == 200 and answer.json()["is_active"] is False
    assert viewer_client.get("/api/v1/users/me").status_code in (401, 403)

    answer = superadmin_client.patch(url, json={"is_active": True})
    assert answer.status_code == 200 and answer.json()["is_active"] is True
    assert viewer_client.get("/api/v1/users/me").status_code == 200
    assert any(sql.startswith("UPDATE users SET is_active=") for sql in sent)


def test_deleting_a_user_keeps_their_work(superadmin_client, db, make_user, make_document,
                                          make_revision, sent):
    user = make_user(username="100365")
    revision = make_revision(make_document("34-04-01-M-U4-501"), revision_code="A", status="ready")
    revision.edited_by_id = user.id
    db.add(IngestBatch(uuid="b-1", source="folder", created_by_id=user.id))
    db.add(RevisionEdit(revision_id=revision.id, user_id=user.id, action="edit", changes=[]))
    db.commit()
    user_id = user.id

    assert superadmin_client.delete(f"/api/v1/users/{user_id}").status_code == 204

    db.expire_all()
    assert db.get(User, user_id) is None
    assert db.query(Revision).one().edited_by_id is None
    assert db.query(IngestBatch).one().created_by_id is None
    assert db.query(RevisionEdit).filter_by(action="edit").one().user_id is None
    assert sum("OPENJSON" in sql for sql in sent) >= 3


@pytest.mark.parametrize("status", ["ready", "dirty", "failed", "pending"])
def test_a_sheet_is_deleted_from_any_page(admin_client, db, make_document, make_revision,
                                          fake_storage, sent, status):
    """Archive, set aside, failed and the waiting queue all use this request."""
    document = make_document("34-04-01-M-U4-501") if status == "ready" else None
    revision = make_revision(document, revision_code="A", status=status,
                             minio_key_original="incoming/a.pdf",
                             minio_key_display="incoming/a-display.png")
    fake_storage.put("incoming/a.pdf")
    fake_storage.put("incoming/a-display.png")

    answer = admin_client.delete(f"/api/v1/documents/revisions/{revision.uuid}")

    assert answer.status_code == 200, answer.text
    assert db.query(Revision).count() == 0 and db.query(Document).count() == 0
    assert set(fake_storage.deleted) == {"incoming/a.pdf", "incoming/a-display.png"}


def test_a_whole_document_is_deleted(admin_client, db, make_document, make_revision,
                                     fake_storage, sent):
    document = make_document("34-04-01-M-U4-501")
    for code in "AB":
        make_revision(document, revision_code=code, status="ready",
                      minio_key_original=f"t/{code}.pdf")

    assert admin_client.delete(f"/api/v1/documents/{document.uuid}").status_code == 204

    assert db.query(Revision).count() == 0 and db.query(Document).count() == 0


def test_a_profile_picture_goes_only_after_the_database_agreed(
        viewer_client, db, viewer_user, fake_storage, monkeypatch):
    viewer_user.avatar_key = "avatars/1.png"
    db.commit()

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the database refused")

    with monkeypatch.context() as broken:
        broken.setattr(type(db), "commit", refuse)
        with pytest.raises(RuntimeError, match="refused"):
            viewer_client.delete("/api/v1/users/me/avatar")
    assert fake_storage.deleted == []
