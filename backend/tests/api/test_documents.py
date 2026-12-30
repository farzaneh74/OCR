"""Browsing the archive, and correcting what the pipeline extracted.

Two subjects. The listing is what an operator actually looks at all day — 800k
rows behind a page size, a search box and a tree filter. The correction
endpoint is the only way a human writes into the archive, and its contract is
larger than it looks: an edit has to reach the denormalised columns the list
reads, the Neo4j graph and the Qdrant vector, or the panel starts showing three
different answers to the same question.
"""
from __future__ import annotations

import pytest

DOCUMENTS = "/api/v1/documents"

# A title block in the shape the pipeline produces, so that an edit test starts
# from a revision the system could really have made.
READY_TITLE_BLOCK = {
    "drawing_number": "34-04-01-M-U4-501",
    "drawing_number_core": "34-04-01-M-U4-501",
    "sheet_number": "",
    "revision": "A",
    "size": "A1",
    "scale": "1:50",
    "description": "نقشه لوله‌کشی واحد چهار",
    "contractor": "شرکت پیمانکار الف",
    "item_number": ["ITM-9001"],
    "drawing_number_status": "ok",
}

READY_TEXT = {
    "bill_of_material": [{"item": "1", "description": "فلنج", "qty": "2"}],
    "revision_list": [{"revision": "A", "date": "1402/05/01", "description": "صدور اولیه"}],
    "reference_dwg": [],
    "other_texts": ["یادداشت"],
}


@pytest.fixture()
def ready_document(make_document, make_revision):
    """A standard document with one processed, latest revision.

    Returned as a pair because nearly every test below needs both ends of it,
    and re-deriving the revision from the document in each test would only
    reassert what `make_revision` already did.
    """
    # `item_numbers` is passed explicitly because `recompute_latest` always
    # writes a list there for a document that has a processed revision — a row
    # with NULL in that column is a shape the pipeline does not produce. What
    # happens when one exists anyway is the subject of its own test below.
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block=dict(READY_TITLE_BLOCK),
                             text_structured={k: list(v) for k, v in READY_TEXT.items()})
    return document, revision


# ═════════════════════════════════════════════════════════════════════════════
# Listing
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_an_empty_archive_lists_nothing_rather_than_failing(viewer_client):
    """Day one of a deployment is an empty database, and the panel's first
    screen is this list."""
    body = viewer_client.get(DOCUMENTS).json()
    assert body["total"] == 0
    assert body["items"] == []


@pytest.mark.integration
def test_the_listing_returns_the_rows_that_exist(viewer_client, make_document):
    make_document("34-04-01-M-U4-501")
    make_document("34-04-01-M-U4-502")

    body = viewer_client.get(DOCUMENTS).json()
    assert body["total"] == 2
    assert {item["full_number"] for item in body["items"]} == \
        {"34-04-01-M-U4-501", "34-04-01-M-U4-502"}


@pytest.mark.integration
def test_total_counts_the_whole_result_and_not_the_page(viewer_client, make_document):
    """`total` drives the pager. If it were the length of the returned page the
    panel would claim the archive holds 50 documents no matter how many it
    holds, and page 2 would be unreachable."""
    for serial in range(500, 507):
        make_document(f"34-04-01-M-U4-{serial}")

    body = viewer_client.get(DOCUMENTS, params={"page_size": 3}).json()
    assert body["total"] == 7
    assert len(body["items"]) == 3


@pytest.mark.integration
def test_pages_do_not_overlap_and_together_cover_everything(viewer_client, make_document):
    """The offset is computed from `page`, so an off-by-one here either hides a
    document from every page or shows it on two."""
    for serial in range(500, 505):
        make_document(f"34-04-01-M-U4-{serial}")

    seen: list[str] = []
    for page in (1, 2, 3):
        body = viewer_client.get(DOCUMENTS, params={"page": page, "page_size": 2}).json()
        seen.extend(item["full_number"] for item in body["items"])

    assert len(seen) == len(set(seen)) == 5


@pytest.mark.integration
def test_a_page_past_the_end_is_empty_and_not_an_error(viewer_client, make_document):
    make_document("34-04-01-M-U4-501")
    body = viewer_client.get(DOCUMENTS, params={"page": 99}).json()
    assert body["items"] == []
    assert body["total"] == 1


@pytest.mark.integration
@pytest.mark.parametrize("params", [
    {"page": 0},                  # pages are 1-based
    {"page": -1},
    {"page_size": 0},
    {"page_size": 501},           # the cap that stops a client asking for the archive
    {"sort": "description"},      # not a sortable column
    {"order": "sideways"},
], ids=["page-zero", "page-negative", "size-zero", "size-over-cap",
        "unsortable-column", "invented-order"])
def test_invalid_paging_and_sorting_are_refused(viewer_client, params):
    """`sort` is interpolated into `getattr(Document, sort)`. The pattern on the
    query parameter is what keeps that from becoming an arbitrary-attribute
    read, so it has to be enforced rather than assumed."""
    assert viewer_client.get(DOCUMENTS, params=params).status_code == 422


@pytest.mark.integration
def test_sorting_by_number_is_honoured_in_both_directions(viewer_client, make_document):
    for serial in ("503", "501", "502"):
        make_document(f"34-04-01-M-U4-{serial}")

    ascending = viewer_client.get(
        DOCUMENTS, params={"sort": "full_number", "order": "asc"}).json()["items"]
    descending = viewer_client.get(
        DOCUMENTS, params={"sort": "full_number", "order": "desc"}).json()["items"]

    numbers = [item["full_number"] for item in ascending]
    assert numbers == sorted(numbers)
    assert [item["full_number"] for item in descending] == list(reversed(numbers))


# ═════════════════════════════════════════════════════════════════════════════
# Filtering and search
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_there_is_one_archive_and_every_number_is_in_it(viewer_client, make_document):
    """A number off the standard is filed in the same tree, by its own groups,
    and listed with everything else. The old `branch` filter is ignored."""
    make_document("34-04-01-M-U4-501")
    make_document("IT-P7-7B")

    everything = viewer_client.get(DOCUMENTS).json()
    by_path = viewer_client.get(DOCUMENTS, params={"path": ["IT", "P7"]}).json()
    old_filter = viewer_client.get(DOCUMENTS, params={"branch": "nonstandard"}).json()

    assert everything["total"] == 2
    assert [item["full_number"] for item in by_path["items"]] == ["IT-P7-7B"]
    assert old_filter["total"] == 2
    assert all("is_standard" not in item for item in everything["items"])


@pytest.mark.integration
def test_a_tree_path_narrows_the_listing_to_that_branch(viewer_client, make_document):
    """The tree and the list are the same query with different filters; picking
    a node in the sidebar has to actually restrict what the list shows."""
    make_document("34-04-01-M-U4-501")
    make_document("34-05-01-M-U4-501")

    body = viewer_client.get(DOCUMENTS, params={"path": ["34", "04"]}).json()
    assert [item["full_number"] for item in body["items"]] == ["34-04-01-M-U4-501"]


@pytest.mark.integration
def test_a_persian_substring_finds_the_document_by_description(
        viewer_client, make_document):
    """The search box is used with Persian, mid-word, by people who remember a
    fragment of a title and nothing else.

    Matching the whole description, or anchoring at the start, would make the
    box useless for exactly the query it exists to serve — so the substring is
    taken from the middle on purpose.
    """
    make_document("34-04-01-M-U4-501", description="نقشه لوله‌کشی واحد چهار")
    make_document("34-04-01-M-U4-502", description="نقشه برق‌رسانی")

    body = viewer_client.get(DOCUMENTS, params={"q": "لوله"}).json()
    assert body["total"] == 1
    assert body["items"][0]["full_number"] == "34-04-01-M-U4-501"


@pytest.mark.integration
def test_search_also_matches_the_number_the_contractor_and_the_item_numbers(
        viewer_client, make_document):
    """Four columns, one box. Operators search with whatever they have in
    front of them — a fragment of the number off a drawing, the contractor on a
    transmittal, or an item code out of a bill of material — and none of those
    are the description."""
    make_document("34-04-01-M-U4-501")
    make_document("34-04-01-M-U4-777", contractor="شرکت پیمانکار الف")
    make_document("34-04-01-M-U4-888", item_numbers=["ITM-9001", "ITM-9002"])

    by_number = viewer_client.get(DOCUMENTS, params={"q": "501"}).json()
    by_contractor = viewer_client.get(DOCUMENTS, params={"q": "پیمانکار"}).json()
    by_item = viewer_client.get(DOCUMENTS, params={"q": "ITM-9002"}).json()

    assert [i["full_number"] for i in by_number["items"]] == ["34-04-01-M-U4-501"]
    assert [i["full_number"] for i in by_contractor["items"]] == ["34-04-01-M-U4-777"]
    assert [i["full_number"] for i in by_item["items"]] == ["34-04-01-M-U4-888"]


@pytest.mark.integration
def test_the_sheet_column_filters_and_lists_its_values_like_the_other_columns(
        viewer_client, make_document):
    """Sheet is a column of the archive table, so it has a per-value filter and
    its values with counts, exactly as Rev., Size and Contractor do."""
    make_document("34-04-01-M-U4-501", sheet_number="001")
    make_document("34-04-01-M-U4-502", sheet_number="B01")
    make_document("34-04-01-M-U4-503", sheet_number="B01")
    make_document("34-04-01-M-U4-504")          # a drawing with no sheet number

    one = viewer_client.get(DOCUMENTS, params={"sheet": "B01"}).json()
    either = viewer_client.get(DOCUMENTS, params={"sheet": ["001", "B01"]}).json()
    none = viewer_client.get(DOCUMENTS, params={"sheet": "999"}).json()
    facets = viewer_client.get(f"{DOCUMENTS}/facets").json()

    assert sorted(i["sheet_number"] for i in one["items"]) == ["B01", "B01"]
    assert one["total"] == 2
    assert either["total"] == 3
    assert none["total"] == 0
    # Most common first; documents with no sheet have nothing to pick.
    assert facets["sheets"] == [{"value": "B01", "count": 2}, {"value": "001", "count": 1}]


@pytest.mark.integration
@pytest.mark.parametrize("typed", [
    "34-02-08-K-80-588",   # as it is printed, with the separators
    "340208K80588",        # run together, the way it is often typed
    "340208k80588",        # and in either case
])
def test_a_drawing_number_is_found_with_or_without_its_dashes_or_case(
        viewer_client, make_document, typed):
    """The number is stored with its separators, but people type it either way
    and in whichever case their keyboard is in — all of them mean one sheet."""
    make_document("34-02-08-K-80-588")
    make_document("34-04-01-M-U4-777")

    body = viewer_client.get(DOCUMENTS, params={"q": typed}).json()
    assert [i["full_number"] for i in body["items"]] == ["34-02-08-K-80-588"]


@pytest.mark.integration
def test_a_search_that_matches_nothing_is_an_empty_result_not_an_error(viewer_client,
                                                                       make_document):
    make_document("34-04-01-M-U4-501")
    body = viewer_client.get(DOCUMENTS, params={"q": "هیچ‌چیز"}).json()
    assert body["total"] == 0 and body["items"] == []


@pytest.mark.integration
def test_search_is_combined_with_the_tree_path_rather_than_replacing_it(
        viewer_client, make_document):
    """Filters compose. A user who has narrowed to a branch of the tree and then
    types in the search box must not silently get results from the whole archive
    back."""
    make_document("34-04-01-M-U4-501", description="نقشه لوله‌کشی")
    make_document("IT-P7-7B", description="نقشه لوله‌کشی")

    body = viewer_client.get(
        DOCUMENTS, params={"q": "لوله", "path": ["IT"]}).json()
    assert [item["full_number"] for item in body["items"]] == ["IT-P7-7B"]


@pytest.mark.integration
def test_the_uploaded_by_column_filters_and_counts_by_uploader(
        viewer_client, db, make_user, make_batch, make_document, make_revision):
    """The Uploaded by column filters like the others: the facet offers each
    uploader of a latest revision with how many documents they hold, keyed by
    username and labelled with the name the column shows, and the `uploader`
    filter narrows the list to those documents."""
    ali = make_user("ali", full_name="علی رضایی")
    sara = make_user("sara")
    by_ali, by_sara = make_batch(created_by=ali), make_batch(created_by=sara)

    def filed(number, batch):
        doc = make_document(number, item_numbers=[])
        rev = make_revision(doc, status="ready", is_latest=True, batch=batch)
        _file_latest(db, doc, rev)   # defined below; resolved at call time
        return doc

    filed("34-04-01-M-U4-501", by_ali)
    filed("34-04-01-M-U4-502", by_ali)
    filed("34-04-01-M-U4-503", by_sara)
    filed("34-04-01-M-U4-504", None)          # no recorded uploader

    facets = viewer_client.get(f"{DOCUMENTS}/facets").json()
    assert facets["uploaders"] == [
        {"value": "ali", "label": "علی رضایی", "count": 2},
        {"value": "sara", "label": "sara", "count": 1},
    ]

    only_ali = viewer_client.get(DOCUMENTS, params={"uploader": ["ali"]}).json()
    assert only_ali["total"] == 2
    assert {i["uploaded_by"] for i in only_ali["items"]} == {"علی رضایی"}

    both = viewer_client.get(DOCUMENTS, params={"uploader": ["ali", "sara"]}).json()
    assert both["total"] == 3

    nobody = viewer_client.get(DOCUMENTS, params={"uploader": ["no-such-user"]}).json()
    assert nobody["total"] == 0


# ═════════════════════════════════════════════════════════════════════════════
# Final review («اسناد بازنگری نهایی»)
# ═════════════════════════════════════════════════════════════════════════════
def _file_latest(db, doc, revision):
    """What recompute_latest would record: point the document at its latest
    revision. make_revision deliberately does not, so the test says it plainly."""
    doc.latest_revision_id = revision.id
    doc.latest_revision_code = revision.revision_code
    db.commit()


@pytest.mark.integration
def test_the_format_column_filters_by_file_extension_and_always_lists_the_five(
        viewer_client, db, make_document, make_revision):
    """Format is the extension of the latest sheet: tif, tiff, png, pdf, dwg, in
    that order and each with a count, a zero included. «tif» does not take
    «tiff» files with it, and an extension matches in any case."""
    names = {"501": "a.TIF", "502": "b.tif", "503": "c.tiff", "504": "d.png", "505": "e.pdf"}
    for tail, name in names.items():
        doc = make_document(f"34-04-01-M-U4-{tail}")
        rev = make_revision(doc, source_filename=name,
                            source_format="pdf" if name.endswith(".pdf") else "image")
        _file_latest(db, doc, rev)

    def numbers(*formats):
        body = viewer_client.get(DOCUMENTS, params={"format": list(formats)}).json()
        return sorted(i["full_number"][-3:] for i in body["items"])

    assert numbers("tif") == ["501", "502"]
    assert numbers("tiff") == ["503"]
    assert numbers("png", "pdf") == ["504", "505"]
    assert numbers("dwg") == []
    # A link from before the column listed extensions still works.
    assert numbers("image") == ["501", "502", "503", "504"]

    facets = viewer_client.get(f"{DOCUMENTS}/facets").json()
    assert facets["formats"] == [
        {"value": "tif", "count": 2}, {"value": "tiff", "count": 1},
        {"value": "png", "count": 1}, {"value": "pdf", "count": 1}, {"value": "dwg", "count": 0},
    ]


@pytest.mark.integration
def test_final_review_lists_filed_drawings_with_their_whole_history(
        viewer_client, db, make_document, make_revision):
    """The card is every drawing whose latest sheet is filed and not in review or
    set aside. Each row carries all of its revisions, newest first, with the
    latest — the recorded final revision — the only one flagged."""
    from app.pipeline.warnings import WarningCode as C
    from app.pipeline.warnings import make_warning

    # Clean, two revisions — qualifies; latest is B.
    clean = make_document("34-04-01-M-U4-501", item_numbers=[])
    make_revision(clean, revision_code="A", status="ready")
    b = make_revision(clean, revision_code="B", status="ready", is_latest=True)
    _file_latest(db, clean, b)

    # Latest carries only a non-key warning (هشداردارها) — still qualifies.
    warned = make_document("34-04-01-M-U4-502", item_numbers=[])
    wr = make_revision(warned, revision_code="A", status="ready", is_latest=True,
                       warnings=[make_warning(C.REFERENCE_INVALID, "x")])
    _file_latest(db, warned, wr)

    # Latest is in نیازمند بررسی (a key field off-standard) — excluded.
    review = make_document("34-04-01-M-U4-503", item_numbers=[])
    rv = make_revision(review, revision_code="A", status="ready", is_latest=True,
                       warnings=[make_warning(C.DRAWING_NUMBER_OFF_STANDARD, "x")])
    _file_latest(db, review, rv)

    body = viewer_client.get(f"{DOCUMENTS}/final-review").json()

    assert body["total"] == 2
    assert {d["full_number"] for d in body["items"]} == {
        "34-04-01-M-U4-501", "34-04-01-M-U4-502"}

    row = next(d for d in body["items"] if d["full_number"] == "34-04-01-M-U4-501")
    assert row["latest_revision_code"] == "B"
    assert [r["revision_code"] for r in row["revisions"]] == ["B", "A"]
    assert [r["revision_code"] for r in row["revisions"] if r["is_latest"]] == ["B"]


@pytest.mark.integration
def test_final_review_excludes_a_drawing_with_no_filed_latest(
        viewer_client, make_document, make_revision):
    """A document whose latest revision was never filed (set aside or failed, so
    no latest_revision_id) has no final revision to show."""
    doc = make_document("34-04-01-M-U4-501", item_numbers=[])
    make_revision(doc, revision_code="A", status="dirty")

    body = viewer_client.get(f"{DOCUMENTS}/final-review").json()
    assert body["items"] == []
    assert body["total"] == 0


@pytest.mark.integration
def test_final_review_can_be_searched_by_number(
        viewer_client, db, make_document, make_revision):
    one = make_document("34-04-01-M-U4-501", item_numbers=[])
    r1 = make_revision(one, revision_code="A", status="ready", is_latest=True)
    _file_latest(db, one, r1)
    two = make_document("34-05-09-K-80-588", item_numbers=[])
    r2 = make_revision(two, revision_code="A", status="ready", is_latest=True)
    _file_latest(db, two, r2)

    body = viewer_client.get(f"{DOCUMENTS}/final-review", params={"q": "80-588"}).json()
    assert [d["full_number"] for d in body["items"]] == ["34-05-09-K-80-588"]


# ═════════════════════════════════════════════════════════════════════════════
# Detail
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_the_detail_view_is_addressed_by_uuid_and_carries_the_latest_revision(
        viewer_client, ready_document):
    """The panel links by uuid, never by database id: ids are guessable and
    leak how many documents exist."""
    document, revision = ready_document

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}").json()
    assert body["full_number"] == "34-04-01-M-U4-501"
    assert body["latest"]["revision_code"] == "A"
    assert body["latest"]["uuid"] == revision.uuid
    assert body["latest"]["title_block"]["description"] == "نقشه لوله‌کشی واحد چهار"


@pytest.mark.integration
def test_an_unknown_uuid_is_a_404(viewer_client):
    """Not an empty document, and not a 500 — the panel distinguishes 'no such
    drawing' from 'the server broke' and shows different things for each."""
    assert viewer_client.get(f"{DOCUMENTS}/00000000-0000-0000-0000-000000009999") \
        .status_code == 404


@pytest.mark.integration
def test_the_detail_view_lists_every_revision_newest_first(
        viewer_client, make_document, make_revision):
    """Version history is the archive's reason for existing, so all of it is
    listed — including the ones the pipeline has not finished with."""
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    make_revision(document, revision_code="", status="ready")
    make_revision(document, revision_code="B", status="ready", is_latest=True)
    make_revision(document, revision_code="A", status="ready")

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}").json()
    assert [r["revision_code"] for r in body["revisions"]] == ["B", "A", ""]
    assert body["latest"]["revision_code"] == "B"


@pytest.mark.integration
def test_a_specific_revision_can_be_asked_for_by_code(
        viewer_client, make_document, make_revision):
    """Comparing against an older issue is a real operator task, so an old
    revision has to be reachable even though it is not the latest."""
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    make_revision(document, revision_code="A", status="ready",
                  title_block={"description": "نسخه قدیمی"})
    make_revision(document, revision_code="B", status="ready", is_latest=True,
                  title_block={"description": "نسخه جدید"})

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}",
                             params={"revision": "A"}).json()
    assert body["latest"]["revision_code"] == "A"
    assert body["latest"]["title_block"]["description"] == "نسخه قدیمی"

    assert viewer_client.get(f"{DOCUMENTS}/{document.uuid}",
                             params={"revision": "Z"}).status_code == 404


@pytest.mark.integration
def test_a_document_with_no_revisions_still_opens(viewer_client, make_document):
    """A document can outlive its sheets — every revision dirty, or a scan
    deleted. The detail page has to say so rather than crash on `revisions[0]`."""
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}").json()
    assert body["revisions"] == []
    assert body["latest"] is None


@pytest.mark.integration
# Regression: this returned 500 for any row where documents.item_numbers is
# NULL. `get_document` validated the ORM object before the `or []` guard ran,
# so the guard was dead code. The list endpoint never carried the field, so
# the archive looked healthy right up until someone clicked the row.
def test_a_document_with_no_item_numbers_still_opens(viewer_client, make_document):
    document = make_document("34-04-01-M-U4-501", item_numbers=None)
    response = viewer_client.get(f"{DOCUMENTS}/{document.uuid}")
    assert response.status_code == 200
    assert response.json()["item_numbers"] == []


@pytest.mark.integration
def test_a_revision_is_addressable_through_its_document_and_code(
        viewer_client, ready_document):
    document, revision = ready_document
    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}/revisions/A").json()
    assert body["uuid"] == revision.uuid
    assert body["document_number"] == "34-04-01-M-U4-501"


@pytest.mark.integration
def test_the_first_issue_is_addressable_despite_having_an_empty_code(
        viewer_client, make_document, make_revision):
    """The first issue of a drawing has revision code "", which cannot go in a
    URL path. The endpoint accepts "-" for it; without that the very first
    revision of every drawing would be the one thing the panel could not link to."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="", status="ready")

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}/revisions/-").json()
    assert body["uuid"] == revision.uuid
    assert body["revision_code"] == ""


# ═════════════════════════════════════════════════════════════════════════════
# Correcting extracted output
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_an_edit_queues_the_graph_and_vector_re_sync(admin_client, ready_document,
                                                     celery_tasks):
    """PostgreSQL is the source of truth; Neo4j and Qdrant are projections.

    An edit that updates only PostgreSQL leaves the graph describing text that
    is no longer in the archive and the vector index answering searches with
    the pre-correction content. Both projections are refreshed asynchronously —
    the operator must not wait on Neo4j — so what the endpoint owes is the
    *dispatch*, and that is what is asserted here.
    """
    document, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}", json={
        "bill_of_material": [{"item": "1", "description": "فلنج", "qty": "4"}],
    })
    assert response.status_code == 200

    assert celery_tasks.was_queued("pipeline.sync_graph")
    assert celery_tasks.was_queued("pipeline.sync_vector")
    assert celery_tasks.args_for("pipeline.sync_graph") == [[document.id]]
    assert celery_tasks.args_for("pipeline.sync_vector") == [[document.id]]
    # Off the pipeline queue on purpose: a re-sync is seconds of CPU and must
    # not queue behind hours of GPU work.
    for call in celery_tasks.for_name("pipeline.sync_graph"):
        assert call.options.get("queue") == "graph"
    for call in celery_tasks.for_name("pipeline.sync_vector"):
        assert call.options.get("queue") == "graph"


@pytest.mark.integration
def test_an_edit_changes_only_the_fields_that_were_sent(admin_client, db, ready_document):
    """The correction UI submits one table at a time. Anything absent from the
    body has to survive untouched, or fixing a bill of material would wipe the
    reference list."""
    _, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}", json={
        "bill_of_material": [{"item": "1", "qty": "4"}]})

    db.refresh(revision)
    assert revision.text_structured["bill_of_material"] == [{"item": "1", "qty": "4"}]
    assert revision.text_structured["revision_list"] == READY_TEXT["revision_list"]
    assert revision.title_block["description"] == READY_TITLE_BLOCK["description"]


@pytest.mark.integration
def test_an_edited_revision_is_flagged_as_edited_and_attributed(
        admin_client, db, admin_user, ready_document):
    """Which numbers a human touched is not a detail — it is what the archive
    can be trusted on. It also decides what `reset` has to restore."""
    _, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                       json={"other_texts_raw": "یادداشت اصلاح‌شده"})

    db.refresh(revision)
    assert revision.is_edited is True
    assert revision.edited_by_id == admin_user.id
    assert revision.edited_at is not None


@pytest.mark.integration
def test_a_hand_typed_revision_code_is_normalised_before_it_is_stored(
        admin_client, db, ready_document):
    """The ordering of the whole version history is computed from this string.

    "a2" and "A 2" are what people type; only "A2" has a rank. Storing the raw
    text would put the revision outside the ordering entirely, and the document
    would show the wrong sheet as current.
    """
    _, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                       json={"title_block": {"revision": " a 2 "}})

    db.refresh(revision)
    assert revision.title_block["revision"] == "A2"


@pytest.mark.integration
def test_only_a_processed_revision_can_be_corrected(admin_client, make_document,
                                                    make_revision):
    """Editing a sheet the pipeline has not finished with means editing fields
    it is about to overwrite. The operator would watch their correction vanish
    minutes later with no explanation."""
    document = make_document("34-04-01-M-U4-501")
    pending = make_revision(document, revision_code="A", status="pending")

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{pending.uuid}",
                                  json={"other_texts_raw": "x"})
    assert response.status_code == 422


@pytest.mark.integration
def test_correcting_an_unknown_revision_is_a_404(admin_client):
    assert admin_client.patch(f"{DOCUMENTS}/revisions/no-such-uuid",
                              json={"other_texts_raw": "x"}).status_code == 404


@pytest.mark.integration
def test_reset_restores_the_pipeline_output_and_clears_the_edited_flag(
        admin_client, db, make_document, make_revision):
    """A correction has to be reversible. The pipeline's own output is kept in
    the `_raw` columns for exactly this, so an operator who mangles a table can
    get the machine's answer back without re-running the GPU."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(
        document, revision_code="A", status="ready", is_latest=True,
        title_block={"description": "ویرایش دستی"},
        title_block_raw={"description": "خروجی پردازش"},
        text_structured={"other_texts": ["دستی"]},
        text_structured_raw={"other_texts": ["پردازش"]},
        is_edited=True,
    )

    response = admin_client.post(f"{DOCUMENTS}/revisions/{revision.uuid}/reset")
    assert response.status_code == 200

    db.refresh(revision)
    assert revision.title_block == {"description": "خروجی پردازش"}
    assert revision.text_structured == {"other_texts": ["پردازش"]}
    assert revision.is_edited is False
    assert revision.edited_by_id is None


# ═════════════════════════════════════════════════════════════════════════════
# Housekeeping
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_retry_puts_the_sheet_back_in_the_pipeline_queue(admin_client, db,
                                                         make_document, make_revision,
                                                         celery_tasks):
    """The operator's answer to a failed sheet. It has to reset the status as
    well as dispatch, or the worker picks up a row that already claims to be
    finished."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="failed",
                             error_message="boom")

    response = admin_client.post(f"{DOCUMENTS}/revisions/{revision.uuid}/retry")
    assert response.status_code == 200
    assert response.json()["status"] == "queued"

    db.refresh(revision)
    assert revision.status == "pending"
    assert revision.error_message is None
    assert celery_tasks.args_for("pipeline.process_revision") == [[revision.id]]
    assert celery_tasks.for_name("pipeline.process_revision")[0].options["queue"] == "pipeline"


@pytest.mark.integration
def test_deleting_the_only_revision_takes_the_document_with_it(
        admin_client, db, make_document, make_revision, fake_storage):
    """A document with no sheets is an empty shell that still appears in the
    tree and in every count. It has to go, and so do its objects — an orphaned
    A0 scan is tens of megabytes nothing will ever reference again."""
    from app.models.document import Document

    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             minio_key_original="incoming/one.png")
    fake_storage.put("incoming/one.png")

    response = admin_client.delete(f"{DOCUMENTS}/revisions/{revision.uuid}")
    assert response.status_code == 200
    assert response.json()["document_deleted"] is True

    assert db.get(Document, document.id) is None
    assert "incoming/one.png" in fake_storage.deleted


@pytest.mark.integration
def test_deleting_the_latest_revision_promotes_the_one_below_it(
        admin_client, db, make_document, make_revision):
    """The graph, the tree and the list all read "the latest revision". Leaving
    them pointing at a row that no longer exists is the worst available outcome
    — worse than refusing the delete."""
    document = make_document("34-04-01-M-U4-501")
    older = make_revision(document, revision_code="A", status="ready")
    newest = make_revision(document, revision_code="B", status="ready", is_latest=True)

    body = admin_client.delete(f"{DOCUMENTS}/revisions/{newest.uuid}").json()
    assert body["document_deleted"] is False
    assert body["new_latest_revision"] == "A"

    db.refresh(older)
    db.refresh(document)
    assert older.is_latest is True
    assert document.latest_revision_id == older.id
    assert document.revision_count == 1


@pytest.mark.integration
def test_deleting_a_document_removes_its_revisions_and_its_objects(
        admin_client, db, make_document, make_revision, fake_storage):
    from app.models.document import Document, Revision

    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             minio_key_original="incoming/a.png",
                             minio_key_display="display/a.png")
    fake_storage.put("incoming/a.png")
    fake_storage.put("display/a.png")

    assert admin_client.delete(f"{DOCUMENTS}/{document.uuid}").status_code == 204

    assert db.get(Document, document.id) is None
    assert db.get(Revision, revision.id) is None
    assert set(fake_storage.deleted) == {"incoming/a.png", "display/a.png"}


@pytest.mark.integration
def test_deleting_a_document_drops_it_from_the_graph_and_the_vector_index(
        admin_client, make_document, make_revision, fake_graph, fake_vectors):
    """Deletion is the one operation the projections cannot be lazy about: a
    document that still exists in Neo4j or Qdrant keeps turning up in search
    results that lead nowhere."""
    document = make_document("34-04-01-M-U4-501")
    make_revision(document, revision_code="A", status="ready", is_latest=True)

    admin_client.delete(f"{DOCUMENTS}/{document.uuid}")

    assert fake_graph.payloads("drop_document")[0]["full_number"] == "34-04-01-M-U4-501"
    assert fake_vectors.payloads("drop_document")[0]["document_uuid"] == document.uuid


@pytest.mark.integration
def test_deleting_an_unknown_document_is_a_404(admin_client):
    assert admin_client.delete(f"{DOCUMENTS}/no-such-uuid").status_code == 404


# ═════════════════════════════════════════════════════════════════════════════
# Sheet images
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_sheet_image_is_streamed_through_the_api(viewer_client, make_document,
                                                   make_revision, fake_storage,
                                                   sheet_bytes):
    """Not a presigned MinIO link. Streaming through the API is what keeps
    object storage closed to the network and every image request subject to the
    same authentication as everything else."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             minio_key_original="incoming/a.png")
    fake_storage.put("incoming/a.png", sheet_bytes, "image/png")

    response = viewer_client.get(f"{DOCUMENTS}/revisions/{revision.uuid}/image")
    assert response.status_code == 200
    assert response.content == sheet_bytes
    assert response.headers["content-type"].startswith("image/png")


@pytest.mark.integration
def test_the_straightened_sheet_is_served_by_default_and_the_raw_one_on_request(
        viewer_client, make_document, make_revision, fake_storage):
    """A scan that arrived on its side was corrected during processing. Handing
    the viewer the raw one would make every operator rotate it by hand, every
    time — but the raw scan is still the archival record, so it stays reachable."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             minio_key_original="incoming/a.png",
                             minio_key_display="display/a.png")
    fake_storage.put("incoming/a.png", b"the-raw-scan")
    fake_storage.put("display/a.png", b"the-straightened-copy")

    default = viewer_client.get(f"{DOCUMENTS}/revisions/{revision.uuid}/image")
    original = viewer_client.get(f"{DOCUMENTS}/revisions/{revision.uuid}/image",
                                 params={"original": True})

    assert default.content == b"the-straightened-copy"
    assert default.headers["X-Sheet-Variant"] == "straightened"
    assert original.content == b"the-raw-scan"
    assert original.headers["X-Sheet-Variant"] == "original"


@pytest.mark.integration
def test_a_row_pointing_at_a_missing_object_is_a_404_not_a_500(
        viewer_client, make_document, make_revision):
    """Storage and PostgreSQL can disagree — a restore, a manual bucket
    cleanup. That is a missing image, which the panel can show; a 500 is an
    outage, which it cannot."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             minio_key_original="incoming/vanished.png")

    assert viewer_client.get(f"{DOCUMENTS}/revisions/{revision.uuid}/image") \
        .status_code == 404


# ═════════════════════════════════════════════════════════════════════════════
# Warnings in the listing
# ═════════════════════════════════════════════════════════════════════════════
# The badge and the filter count OPEN WARNINGS: a change the final pass made, or
# a rule the sheet still fails, that nobody has reviewed yet. The list is where
# an operator decides which sheet to open, so it has to count exactly the sheets
# that need one — not the ones whose OCR merely had a bad afternoon (info), and
# not the ones somebody already went through.

def warning(code="reference_invalid", status="open"):
    from app.pipeline.warnings import make_warning
    return {**make_warning(code, f"{code} happened"), "status": status}


@pytest.fixture()
def warned_document(db, make_document, make_revision):
    def _make(full_number: str, warnings):
        document = make_document(full_number, item_numbers=[])
        revision = make_revision(document, revision_code="A", status="ready",
                                 is_latest=True, warnings=warnings)
        document.latest_revision_id = revision.id
        db.commit()
        return document
    return _make


@pytest.mark.integration
def test_the_listing_reports_how_many_open_warnings_each_document_carries(
        viewer_client, warned_document):
    warned_document("34-04-01-M-U4-501", [warning("filename_mismatch"),
                                          warning("refine_revision_filled")])
    warned_document("34-04-01-M-U4-502", [])

    body = viewer_client.get(DOCUMENTS).json()
    counts = {i["full_number"]: i["warning_count"] for i in body["items"]}
    assert counts == {"34-04-01-M-U4-501": 2, "34-04-01-M-U4-502": 0}


@pytest.mark.integration
def test_info_and_reviewed_warnings_are_not_counted(viewer_client, warned_document):
    """A VLM fallback is the pipeline's business, and a confirmed warning has
    had its review. Neither puts the sheet back in anybody's queue."""
    warned_document("34-04-01-M-U4-501", [
        warning("title_block_vlm_fallback"),
        warning("refine_failed"),
        warning("reference_invalid", status="confirmed"),
        warning("refine_items_added", status="corrected"),
        warning("item_number_off_format"),
    ])

    [item] = viewer_client.get(DOCUMENTS).json()["items"]
    assert item["warning_count"] == 1


@pytest.mark.integration
def test_old_string_warnings_are_still_counted_by_what_they_were(
        viewer_client, warned_document):
    """Rows written before warnings had codes. Classified by their template:
    the rule failure counts, the OCR note does not."""
    warned_document("34-04-01-M-U4-501", [
        "item number(s) in neither the dot format nor [A-AAA-]XXNN[A], kept as read: 02",
        "neighbour region left OCR failed: timeout",
    ])

    [item] = viewer_client.get(DOCUMENTS).json()["items"]
    assert item["warning_count"] == 1


@pytest.mark.integration
def test_a_document_with_no_revision_yet_reports_no_warnings_rather_than_failing(
        viewer_client, make_document):
    """The outer join is what makes this safe: a document whose sheet has not
    been processed has no latest revision to read warnings from, and it must
    still appear in the list."""
    make_document("34-04-01-M-U4-501")

    body = viewer_client.get(DOCUMENTS).json()
    assert body["total"] == 1
    assert body["items"][0]["warning_count"] == 0

    assert viewer_client.get(DOCUMENTS, params={"has_warnings": False}).json()["total"] == 1


@pytest.mark.integration
def test_the_listing_can_be_narrowed_to_documents_that_need_attention(
        viewer_client, warned_document):
    """The point of the whole feature: an operator working through a backlog
    wants the sheets with open warnings, not all 800k."""
    warned_document("34-04-01-M-U4-501", [warning()])
    warned_document("34-04-01-M-U4-502", [])
    warned_document("34-04-01-M-U4-503", [warning("text_region_ocr_failed")])
    warned_document("34-04-01-M-U4-504", [warning(status="confirmed")])

    body = viewer_client.get(DOCUMENTS, params={"has_warnings": True}).json()
    assert [i["full_number"] for i in body["items"]] == ["34-04-01-M-U4-501"]

    body = viewer_client.get(DOCUMENTS, params={"has_warnings": False}).json()
    assert sorted(i["full_number"] for i in body["items"]) == [
        "34-04-01-M-U4-502", "34-04-01-M-U4-503", "34-04-01-M-U4-504"]


@pytest.mark.integration
def test_an_empty_warning_list_does_not_count_as_needing_attention(
        viewer_client, warned_document):
    warned_document("34-04-01-M-U4-501", [])
    warned_document("34-04-01-M-U4-502", None)

    assert viewer_client.get(DOCUMENTS, params={"has_warnings": True}).json()["total"] == 0
    assert viewer_client.get(DOCUMENTS, params={"has_warnings": False}).json()["total"] == 2


# ═════════════════════════════════════════════════════════════════════════════
# The key fields as an operator types them: kept as typed, or refused
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_hand_typed_sheet_number_is_kept_exactly_as_typed(admin_client, db, ready_document):
    """Sheet numbers are letters and digits - "AC2", "C02" - and the old repair
    padded and "corrected" them into "002". Typed is what is stored, and the
    sheet moves to the document that number names."""
    from app.models.document import Document

    _, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                                  json={"title_block": {"sheet_number": "AC2"}})

    assert response.status_code == 200
    db.refresh(revision)
    assert revision.title_block["sheet_number"] == "AC2"
    assert db.get(Document, revision.document_id).full_number == "34-04-01-M-U4-501-AC2"


@pytest.mark.integration
@pytest.mark.parametrize("typed", ["A-2", "123456789"])
def test_a_sheet_number_that_cannot_be_one_is_refused_not_changed(admin_client, db,
                                                                  ready_document, typed):
    _, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                                  json={"title_block": {"sheet_number": typed}})

    assert response.status_code == 422
    db.refresh(revision)
    assert revision.title_block["sheet_number"] == ""


@pytest.mark.integration
@pytest.mark.parametrize("typed, stored", [("12", "12"), ("0", "0"), (" b ", "B")])
def test_zero_and_two_digit_revisions_can_be_typed(admin_client, db, ready_document,
                                                   typed, stored):
    _, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                                  json={"title_block": {"revision": typed}})

    assert response.status_code == 200
    db.refresh(revision)
    assert revision.title_block["revision"] == stored
    assert revision.revision_code == stored


@pytest.mark.integration
@pytest.mark.parametrize("typed", ["REV X", "A12"])
def test_a_typed_revision_that_is_not_a_code_is_refused(admin_client, db, ready_document,
                                                        typed):
    """Storing "" for it would quietly turn a typed revision into a first issue."""
    _, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                                  json={"title_block": {"revision": typed}})

    assert response.status_code == 422
    db.refresh(revision)
    assert revision.title_block["revision"] == "A"


@pytest.mark.integration
def test_a_typed_drawing_number_keeps_every_character(admin_client, db, ready_document):
    """No letter/digit repair on the sheet's own number, typed or read: a digit
    at the department position is what the operator typed and what is kept -
    filed by its own groups, which here are the standard's six."""
    from app.models.document import Document

    _, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                       json={"title_block": {"drawing_number": "34-05-25-4-PE-805"}})

    db.refresh(revision)
    assert revision.title_block["drawing_number"] == "34-05-25-4-PE-805"
    assert revision.title_block["drawing_number_status"] == "off_standard"
    document = db.get(Document, revision.document_id)
    assert (document.full_number, document.tree_dept) == ("34-05-25-4-PE-805", "4")


@pytest.mark.integration
@pytest.mark.parametrize("value", ["", "  ", "---"])
def test_a_drawing_number_cannot_be_removed(admin_client, db, ready_document, value):
    """A sheet without a drawing number cannot be filed; the edit is refused,
    not stored as a document with no name."""
    _, revision = ready_document

    response = admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                                  json={"title_block": {"drawing_number": value}})

    assert response.status_code == 422
    db.rollback()
    db.refresh(revision)
    assert revision.title_block["drawing_number"] == "34-04-01-M-U4-501"


@pytest.mark.integration
def test_a_typed_contractor_is_stored_lower_case_and_never_matched(admin_client, db,
                                                                   ready_document):
    """One spelling per firm, so lower case like everything the pipeline stores
    - but an operator who types a name means that name, even one that resembles
    a firm the archive already knows."""
    _, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}",
                       json={"title_block": {"contractor": "  ITALIMPIANTI   GENOVA "}})

    db.refresh(revision)
    assert revision.title_block["contractor"] == "italimpianti genova"


@pytest.mark.integration
def test_the_bom_column_order_is_kept(admin_client, viewer_client, db, ready_document):
    """The rows are stored as JSONB, which reorders an object's keys; the order
    the operator left the columns in travels as a list beside them."""
    document, revision = ready_document

    admin_client.patch(f"{DOCUMENTS}/revisions/{revision.uuid}", json={
        "bill_of_material": [{"QTY": "2", "ITEM": "1", "DESCRIPTION": "FLANGE"}],
        "bill_of_material_columns": ["ITEM", "DESCRIPTION", "QTY"]})

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}").json()
    assert body["latest"]["text_structured"]["bill_of_material_columns"] == [
        "ITEM", "DESCRIPTION", "QTY"]


@pytest.mark.integration
def test_a_persian_file_name_does_not_break_the_sheet_image(viewer_client, make_document,
                                                            make_revision, fake_storage,
                                                            sheet_bytes):
    """HTTP headers are Latin-1: the plain filename="..." form raised on a scan
    uploaded under a Persian name, and the image of a good sheet was a 500."""
    from urllib.parse import quote

    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             source_filename="نقشه ۱.tif",
                             minio_key_original="incoming/a.png")
    fake_storage.put("incoming/a.png", sheet_bytes, "image/png")

    response = viewer_client.get(f"{DOCUMENTS}/revisions/{revision.uuid}/image")

    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("inline; filename=\"")
    assert f"filename*=UTF-8''{quote('نقشه ۱.tif', safe='')}" in disposition


@pytest.mark.integration
def test_the_revision_carries_its_original_file_name(viewer_client, ready_document):
    """Shown on the document page, in the drawing-info box."""
    document, _ = ready_document

    body = viewer_client.get(f"{DOCUMENTS}/{document.uuid}").json()

    assert body["latest"]["source_filename"] == "sheet.png"


@pytest.mark.integration
@pytest.mark.parametrize("what", ["revision", "document"])
def test_a_delete_the_database_refuses_keeps_the_files(
        admin_client, db, make_document, make_revision, fake_storage, monkeypatch, what):
    """The files used to go first: a refused delete left the sheet listed, empty."""
    document = make_document("34-04-01-M-U4-501")
    revision = make_revision(document, revision_code="A", status="ready",
                             minio_key_original="incoming/a.pdf")
    fake_storage.put("incoming/a.pdf")
    url = (f"{DOCUMENTS}/revisions/{revision.uuid}" if what == "revision"
           else f"{DOCUMENTS}/{document.uuid}")

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the database refused")

    monkeypatch.setattr(type(db), "commit", refuse)
    with pytest.raises(RuntimeError, match="refused"):
        admin_client.delete(url)
    assert fake_storage.deleted == []

