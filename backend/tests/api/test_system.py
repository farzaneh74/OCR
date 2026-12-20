"""Liveness, statistics and the rejected-sheet worklist.

Nothing here is glamorous and all of it is load-bearing. `/health` is what
Docker restarts the container on. `/system/stats` is the only view of an
800k-document import that is not a log file. `/system/rejected` is the queue of
scans a human has to go and re-shoot.
"""
from __future__ import annotations

import pytest

HEALTH = "/health"
V1_HEALTH = "/api/v1/system/health"
STATS = "/api/v1/system/stats"
REJECTED = "/api/v1/system/rejected"


# ═════════════════════════════════════════════════════════════════════════════
# Health
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_health_is_200_and_needs_no_credentials_when_the_database_is_reachable(client):
    """The container's healthcheck holds no JWT, so this route cannot want one.

    It is also the only endpoint that touches PostgreSQL on its own connection
    rather than through the request's session — reporting "ok" without checking
    would make it a test of whether the process is running, which Docker
    already knows.
    """
    response = client.get(HEALTH)
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["version"]


@pytest.mark.integration
def test_health_is_503_and_not_200_when_the_database_is_unreachable(client, monkeypatch):
    """A healthcheck that answers 200 while the database is down is worse than none.

    The compose healthcheck is `curl -fsS`, which fails on a non-2xx status and
    on nothing else. Returning `200 {"status": "degraded"}` therefore marked the
    container healthy — so the orchestrator kept routing traffic to an API
    whose every request 500'd, and never restarted it. The status code is the
    whole contract; the body is for humans.
    """
    monkeypatch.setattr("app.main.check_db_connection", lambda: False)

    response = client.get(HEALTH)
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert response.json()["db"] == "unreachable"


@pytest.mark.integration
def test_the_v1_health_alias_also_answers_without_credentials(client):
    """Kept because monitoring configured against /api/v1/system/health predates
    the top-level route. Both are public, on purpose, and both must stay that way."""
    response = client.get(V1_HEALTH)
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


# ═════════════════════════════════════════════════════════════════════════════
# Statistics
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_stats_reports_the_shape_the_dashboard_binds_to(viewer_client):
    """Five sections, always present, even on an empty archive.

    The dashboard reads these keys directly. A section that is absent when a
    subsystem has nothing to say is a blank panel with no explanation, so the
    zeroes have to be real zeroes.
    """
    body = viewer_client.get(STATS).json()

    assert set(body) == {"documents", "revisions", "queue", "graph", "vectors"}
    assert set(body["documents"]) == {"total", "needs_review"}
    assert {"total", "pending", "processing", "ready", "dirty", "failed", "edited"} \
        <= set(body["revisions"])
    assert body["documents"]["total"] == 0
    assert body["revisions"]["total"] == 0


@pytest.mark.integration
def test_stats_counts_every_document_in_the_one_tree(viewer_client, make_document):
    """There is no second branch to count separately: a number off the standard
    is a document like any other, flagged by a warning on its sheet."""
    make_document("34-04-01-M-U4-501")
    make_document("34-04-01-M-U4-502")
    make_document("IT-P7-7B")

    documents = viewer_client.get(STATS).json()["documents"]
    assert documents == {"total": 3, "needs_review": 0}


@pytest.mark.integration
def test_stats_counts_revisions_by_status_and_counts_the_edited_ones(
        viewer_client, make_document, make_revision):
    """This is the progress bar of a multi-day import: how many sheets are
    waiting, how many are through, how many were rejected. `edited` is separate
    because it measures human effort, not pipeline progress."""
    document = make_document("34-04-01-M-U4-501")
    make_revision(document, revision_code="A", status="ready", is_edited=True)
    make_revision(document, revision_code="B", status="ready")
    make_revision(document, revision_code="C", status="pending")
    make_revision(document, revision_code="D", status="dirty")
    make_revision(document, revision_code="E", status="failed")

    revisions = viewer_client.get(STATS).json()["revisions"]
    assert revisions["total"] == 5
    assert revisions["ready"] == 2
    assert revisions["pending"] == 1
    assert revisions["dirty"] == 1
    assert revisions["failed"] == 1
    assert revisions["processing"] == 0
    assert revisions["edited"] == 1


@pytest.mark.integration
def test_stats_asks_the_graph_and_the_vector_store_for_their_own_numbers(
        viewer_client, fake_graph, fake_vectors):
    """Neo4j and Qdrant are projections of PostgreSQL, so the only way to know
    they have not drifted is to compare their counts against it. Deriving these
    numbers from PostgreSQL instead would make the panel structurally incapable
    of showing the drift it exists to reveal."""
    body = viewer_client.get(STATS).json()

    assert "stats" in fake_graph.names()
    assert "stats" in fake_vectors.names()
    assert body["graph"]["enabled"] is True
    assert body["vectors"]["enabled"] is True


@pytest.mark.integration
def test_stats_still_answers_when_the_celery_broker_cannot_be_reached(viewer_client):
    """A dead broker is a queue problem, not a dashboard outage.

    The whole point of the try/except around the inspector is that an operator
    whose Redis has fallen over still gets to see how far the import got. If
    this endpoint failed with it, the one screen that could explain the outage
    would go down with it.
    """
    queue = viewer_client.get(STATS).json()["queue"]
    assert queue["workers_online"] == 0
    assert queue["active_tasks"] == 0
    assert queue["reserved_tasks"] == 0


@pytest.mark.integration
def test_the_ingest_worker_is_not_counted_as_a_sheet_processor(viewer_client,
                                                               monkeypatch):
    """`inspect` answers from every worker on the broker, and this stack runs
    two: `pipeline@` processes sheets, `ingest@` walks folders and never touches
    one. Counting both reported one processor more than exists, every time, for
    as long as the ingest worker was up — which is always."""
    class _Inspector:
        def active(self):
            return {"pipeline@box": [{"id": "a"}], "ingest@box": []}

        def reserved(self):
            return {"pipeline@box": [{"id": "b"}, {"id": "c"}],
                    "ingest@box": [{"id": "d"}]}

    from app.tasks.celery_app import celery_app
    monkeypatch.setattr(celery_app.control, "inspect", lambda **_: _Inspector())

    queue = viewer_client.get(STATS).json()["queue"]
    assert queue["workers_online"] == 1      # not 2
    assert queue["active_tasks"] == 1
    assert queue["reserved_tasks"] == 2      # the ingest worker's is not a sheet


# ═════════════════════════════════════════════════════════════════════════════
# The rejected worklist
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_rejected_lists_both_the_dirty_and_the_failed(admin_client, make_revision):
    """Two different problems, one worklist.

    `dirty` is a sheet the pipeline read and refused — usually a scan that
    needs re-shooting. `failed` is the pipeline itself breaking. An operator
    working through the queue needs to see both, because from their side the
    action is the same: find the paper and put it back on the scanner.
    """
    dirty = make_revision(status="dirty", dirty_reason="unreadable_titleblock",
                          source_filename="bad-scan.png")
    failed = make_revision(status="failed", error_message="boom")
    make_revision(status="ready")
    make_revision(status="pending")

    body = admin_client.get(REJECTED).json()
    assert body["total"] == 2
    assert {item["uuid"] for item in body["items"]} == {dirty.uuid, failed.uuid}


@pytest.mark.integration
def test_rejected_groups_the_dirty_ones_by_reason(admin_client, make_revision):
    """The histogram that turns 4,000 rejects into a decision.

    Four thousand sheets rejected one at a time is a week of work; four
    thousand rejected for the same reason is one setting on the scanner. The
    breakdown is what makes that visible, and it is why the summary is
    computed over the whole result rather than the current page.
    """
    for _ in range(3):
        make_revision(status="dirty", dirty_reason="unreadable_titleblock")
    make_revision(status="dirty", dirty_reason="blank_sheet")
    make_revision(status="failed", error_message="boom")

    body = admin_client.get(REJECTED, params={"page_size": 2}).json()
    assert body["by_reason"] == {"unreadable_titleblock": 3, "blank_sheet": 1}
    assert len(body["items"]) == 2, "the histogram must not be limited to the page"


@pytest.mark.integration
def test_rejected_counts_the_two_buckets_for_the_category_chips(admin_client, make_revision):
    """The page's always-present «کنار گذاشته شده» / «خطا در پردازش» chips need
    the same split the dashboard shows, counted over the whole worklist (never
    narrowed by the current filter). A failed run and a dirty sheet with a
    processing-error reason are processing errors; every other dirty sheet is
    set aside."""
    make_revision(status="dirty", dirty_reason="unreadable_titleblock")
    make_revision(status="dirty", dirty_reason="blank_sheet")
    make_revision(status="dirty", dirty_reason="model_server_unavailable")
    make_revision(status="failed", error_message="boom")

    body = admin_client.get(REJECTED).json()
    assert body["categories"] == {"set_aside": 2, "processing_error": 2}


@pytest.mark.integration
def test_rejected_can_be_narrowed_to_one_reason(admin_client, make_revision):
    """So an operator can work through one class of problem at a time."""
    make_revision(status="dirty", dirty_reason="unreadable_titleblock")
    make_revision(status="dirty", dirty_reason="blank_sheet")

    body = admin_client.get(REJECTED, params={"reason": "blank_sheet"}).json()
    assert body["total"] == 1
    assert body["items"][0]["dirty_reason"] == "blank_sheet"


@pytest.mark.integration
def test_rejected_filters_by_the_title_block_and_unreadable_groups(admin_client, make_revision):
    """«مشکل کادر عنوان» and «شماره یا فیلد ناخوانا» are categories too: each
    filters by the reasons its summary card counts."""
    for reason in ("no_title_block", "conflicting_title_blocks", "title_block_ocr_failed",
                   "pdf_no_drawing", "no_drawing_number", "title_block_unreadable",
                   "processing_error"):
        make_revision(status="dirty", dirty_reason=reason)

    def reasons(category):
        body = admin_client.get(REJECTED, params={"category": category}).json()
        return sorted(i["dirty_reason"] for i in body["items"])

    assert reasons("title_block") == sorted(["no_title_block", "conflicting_title_blocks",
                                             "title_block_ocr_failed", "pdf_no_drawing"])
    assert reasons("unreadable") == ["no_drawing_number", "title_block_unreadable"]
    assert admin_client.get(REJECTED, params={"category": "nonsense"}).status_code == 422


@pytest.mark.integration
def test_rejected_search_ignores_punctuation_and_case(admin_client, make_revision):
    """An operator copies the drawing number straight off a title block
    ("34-04-01-M-T5-005") and expects it to find a file named with
    underscores instead of dashes, or with no separators at all."""
    make_revision(status="dirty", dirty_reason="unreadable_titleblock",
                 source_filename="3404_340401M_FSS340401MT5005501.png")
    make_revision(status="dirty", dirty_reason="unreadable_titleblock",
                 source_filename="unrelated-sheet.png")

    for q in ("34-04-01-M-T5-005", "340401MT5005", "34 04 01 M T5 005", "mt5005"):
        body = admin_client.get(REJECTED, params={"q": q}).json()
        assert body["total"] == 1, q
        assert body["items"][0]["source_filename"].startswith("3404_")


@pytest.mark.integration
def test_a_rejected_row_carries_what_is_needed_to_act_on_it(admin_client, make_revision):
    """A uuid alone is not actionable.

    The operator has to find the physical sheet, which means the filename and
    the path it came from, and they have to be able to look at the scan to
    decide whether it is the paper or the pipeline that is at fault — hence the
    image link, present only when there is actually an object behind it.
    """
    revision = make_revision(status="dirty", dirty_reason="unreadable_titleblock",
                             dirty_detail="عنوان نقشه خوانا نیست",
                             source_filename="U4-501-A.tif",
                             source_path="unit-04/U4-501-A.tif",
                             minio_key_original="incoming/x.png")

    item = admin_client.get(REJECTED).json()["items"][0]
    assert item["source_filename"] == "U4-501-A.tif"
    assert item["source_path"] == "unit-04/U4-501-A.tif"
    assert item["dirty_detail"] == "عنوان نقشه خوانا نیست"
    assert item["image_url"] == f"/api/v1/documents/revisions/{revision.uuid}/image"


@pytest.mark.integration
def test_a_rejected_row_with_no_stored_object_offers_no_image_link(admin_client,
                                                                   make_revision):
    """A sheet that failed before its bytes were stored has nothing to show.
    A link that 404s is worse than no link at all — the operator cannot tell
    the missing object from a broken viewer."""
    make_revision(status="failed", error_message="storage was unreachable",
                  minio_key_original=None)

    assert admin_client.get(REJECTED).json()["items"][0]["image_url"] is None


@pytest.mark.integration
def test_rejected_paginates(admin_client, make_revision):
    for _ in range(5):
        make_revision(status="dirty", dirty_reason="unreadable_titleblock")

    first = admin_client.get(REJECTED, params={"page": 1, "page_size": 2}).json()
    second = admin_client.get(REJECTED, params={"page": 2, "page_size": 2}).json()

    assert first["total"] == second["total"] == 5
    assert len(first["items"]) == len(second["items"]) == 2
    assert {i["uuid"] for i in first["items"]}.isdisjoint({i["uuid"] for i in second["items"]})


@pytest.mark.integration
def test_an_archive_with_nothing_rejected_is_an_empty_worklist(admin_client,
                                                               make_revision):
    """The good case still has to render — an empty list, not a missing key."""
    make_revision(status="ready")
    body = admin_client.get(REJECTED).json()
    assert body["total"] == 0
    assert body["items"] == []
    assert body["by_reason"] == {}


# ─── The dashboard cards (warnings.xlsx taxonomy) ──────────────────────────────

DASHBOARD = "/api/v1/system/dashboard"


@pytest.mark.integration
def test_the_dashboard_splits_the_five_cards(admin_client, db, make_document,
                                             make_revision):
    """نیازمند بررسی / هشداردارها / کنار گذاشته شده / خطا در پردازش, each on its
    own count — the old single "rejected" pile is now two cards, and the review
    queue is two more by whether a key field is in question."""
    from app.pipeline.warnings import make_warning

    review = make_document("34-04-01-M-U4-501")
    r1 = make_revision(review, revision_code="A", status="ready", is_latest=True,
                       warnings=[make_warning("drawing_number_off_standard", "x",
                                              number="34X")])
    review.latest_revision_id = r1.id

    other = make_document("34-04-01-M-U4-502")
    r2 = make_revision(other, revision_code="A", status="ready", is_latest=True,
                       warnings=[make_warning("reference_invalid", "x")])
    other.latest_revision_id = r2.id

    make_revision(status="dirty", dirty_reason="no_title_block")
    make_revision(status="dirty", dirty_reason="drawing_number_length")
    make_revision(status="dirty", dirty_reason="model_server_unavailable")
    make_revision(status="failed", error_message="boom")
    db.commit()

    k = admin_client.get(DASHBOARD).json()["kpis"]

    assert k["needs_review"] == 1
    assert k["has_warning"] == 1
    assert k["set_aside"] == 2          # no_title_block + drawing_number_length
    assert k["processing_error"] == 2   # model_server_unavailable + failed
    assert k["rejected"] == 4           # set_aside + processing_error
    # «اسناد بازنگری نهایی»: a filed latest not in نیازمند بررسی. The has_warning
    # drawing qualifies; the needs_review one does not; set-aside sheets are not
    # documents.
    assert k["final_review"] == 1


@pytest.mark.integration
def test_a_dirty_sheet_with_an_unmapped_reason_counts_as_set_aside(admin_client, db,
                                                                   make_revision):
    """The conservative side: anything dirty that is not a known processing
    error is a sheet a person must look at."""
    make_revision(status="dirty", dirty_reason="something_new")
    make_revision(status="dirty", dirty_reason=None)
    db.commit()

    k = admin_client.get(DASHBOARD).json()["kpis"]

    assert k["set_aside"] == 2
    assert k["processing_error"] == 0
