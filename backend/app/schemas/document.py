"""API schemas.

The panel only ever sees final, corrected output: title-block metadata, the
three tables, and the free text. Per-stage OCR traces stay server-side.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


# ─── Title block ─────────────────────────────────────────────────────────────
class TitleBlock(BaseModel):
    drawing_number: str = ""
    drawing_number_core: str = ""
    sheet_number: str = ""
    revision: str = ""
    size: str = ""
    scale: str = ""
    description: str = ""
    contractor: str = ""
    # Free text: the wording printed in a title block varies by contractor and
    # era, and an enum would lose the original.
    issue: str = ""
    item_number: list[str] = Field(default_factory=list)
    drawing_number_status: str | None = None
    drawing_number_raw: str | None = None

    model_config = {"extra": "allow"}


# ─── The three tables + free text ────────────────────────────────────────────
class RevisionRow(BaseModel):
    revision: str = ""
    date: str = ""
    description: str = ""
    by: str = ""

    model_config = {"extra": "allow"}


class ReferenceRow(BaseModel):
    drawing_number: str = ""
    drawing_number_raw: str = ""
    description: str = ""
    drawing_number_status: str | None = None

    model_config = {"extra": "allow"}


class TextStructured(BaseModel):
    # BOM columns mirror whatever the source table used, so rows stay free-form.
    bill_of_material: list[dict[str, Any]] = Field(default_factory=list)
    # The BOM's column order as printed on the sheet. A list, because the rows
    # are stored as JSONB and JSONB does not keep the order of an object's keys.
    # Empty for sheets processed before it was recorded: the panel then falls
    # back to the order the keys arrive in.
    bill_of_material_columns: list[str] = Field(default_factory=list)
    revision_list: list[RevisionRow] = Field(default_factory=list)
    reference_dwg: list[ReferenceRow] = Field(default_factory=list)
    other_texts: list[str] = Field(default_factory=list)


# ─── Warnings ────────────────────────────────────────────────────────────────
class RevisionWarning(BaseModel):
    """One note about a sheet. `severity` is "warning" (for the operator, open
    until reviewed) or "info" (the pipeline's own run, superadmins only)."""
    id: str
    code: str
    severity: Literal["warning", "info"]
    message: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    status: Literal["open", "confirmed", "corrected", "rejected"] = "open"
    # The warning reports a change that can be taken back. The operations that
    # do it stay on the server.
    rejectable: bool = False
    resolved_by_id: int | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    note: str | None = None


class WarningReviewOut(BaseModel):
    id: int
    warning_id: str
    warning_code: str
    warning_message: str | None = None
    action: Literal["confirmed", "corrected", "rejected", "reopened"]
    user_id: int | None = None
    username: str | None = None
    user_full_name: str | None = None
    note: str | None = None
    created_at: datetime
    # False once the sheet has been reprocessed and no longer carries the
    # warning this entry was about.
    current: bool = True


class WarningReviewRequest(BaseModel):
    # `rejected` takes the reported change back. `corrected` is normally not
    # sent here: saving an edit closes every open warning as corrected.
    action: Literal["confirmed", "corrected", "rejected"]
    note: str | None = Field(None, max_length=2000)


class WarningReopenRequest(BaseModel):
    note: str | None = Field(None, max_length=2000)


class RetryRequest(BaseModel):
    # Required to process a sheet somebody corrected by hand: the run replaces
    # the corrections with a fresh reading.
    discard_corrections: bool = False


class RevisionEditOut(BaseModel):
    """One change a person made to a sheet's content. `changes` holds each
    field that changed, with its value before and after."""
    id: int
    action: Literal["edit", "reset", "reject", "unreject", "reprocess", "delete"]
    changes: list[dict[str, Any]] = Field(default_factory=list)
    warning_id: str | None = None
    warning_code: str | None = None
    user_id: int | None = None
    username: str | None = None
    user_full_name: str | None = None
    note: str | None = None
    created_at: datetime


# ─── Revision ────────────────────────────────────────────────────────────────
class RevisionSummary(BaseModel):
    uuid: str
    revision_code: str
    is_latest: bool
    status: str
    is_edited: bool
    source_filename: str | None
    # "pdf" or "image" — what the sheet was uploaded as. A PDF is read from its
    # rendered first page; this says so without opening the file.
    source_format: str = "image"
    created_at: datetime

    model_config = {"from_attributes": True}


class RevisionDetail(RevisionSummary):
    # The drawing number as read from the file name (FSS/NSC/WCS stripped,
    # formatted NN-NN-NN-A-XX-NNN). Display only — the title block stays the
    # archive's key. "" / None when the name carries no standard number.
    display_number: str | None = None
    # Who uploaded this sheet (the ingest batch's creator), or None.
    uploaded_by: str | None = None
    # Who last corrected this sheet by hand (revisions.edited_by_id), or None.
    edited_by: str | None = None
    document_uuid: str | None = None
    document_number: str | None = None
    title_block: TitleBlock | None = None
    text_structured: TextStructured | None = None
    # Filtered by role: info is included for superadmins only.
    warnings: list[RevisionWarning] = Field(default_factory=list)
    open_warning_count: int = 0
    warning_log: list[WarningReviewOut] = Field(default_factory=list)
    edit_log: list[RevisionEditOut] = Field(default_factory=list)
    dirty_reason: str | None = None
    dirty_detail: str | None = None
    error_message: str | None = None
    image_width: int | None = None
    image_height: int | None = None
    rotated_degrees_cw: int | None = None
    duration_seconds: int | None = None
    # How many times the pipeline has started on it since its last success.
    processing_attempts: int = 0
    processed_at: datetime | None = None
    image_url: str | None = None
    updated_at: datetime


# ─── Document ────────────────────────────────────────────────────────────────
class DocumentListItem(BaseModel):
    uuid: str
    full_number: str
    sheet_number: str
    description: str | None
    size: str | None
    scale: str | None
    latest_revision_code: str
    revision_count: int
    reference_count: int
    updated_at: datetime
    # How many OPEN warnings the latest revision carries — never info, never a
    # warning somebody already reviewed. A count rather than the notes
    # themselves: the list is what an operator scans to decide WHICH sheets
    # need attention, and the text only matters once they have opened one.
    warning_count: int = 0
    # The latest revision's, so a list can say "processing" or "corrected"
    # without opening each sheet.
    contractor: str | None = None
    is_edited: bool = False
    status: str | None = None
    # The item numbers read from the sheet. Shown in compact lists (e.g. the
    # dashboard's latest-documents panel) without opening each sheet.
    item_numbers: list[str] = Field(default_factory=list)
    # The drawing number as read from the latest revision's file name
    # (FSS/NSC/WCS stripped, formatted). Display only; None when none.
    display_number: str | None = None
    # The drawing number the OCR read from the title block, without the sheet -
    # shown under the file name in the archive's list. The archive's own key.
    drawing_number_core: str | None = None
    # The name the latest revision was uploaded under - the list's main title.
    source_filename: str | None = None
    # Who uploaded the latest revision (the ingest batch's creator), or None.
    uploaded_by: str | None = None
    # Who last corrected the latest revision by hand, or None.
    edited_by: str | None = None
    # The latest revision's file kind: "pdf" or "image". Lets the archive show a
    # PDF badge and filter by format without opening the sheet.
    source_format: str = "image"

    model_config = {"from_attributes": True}

    @field_validator("item_numbers", mode="before")
    @classmethod
    def _items_default(cls, v: Any) -> Any:
        # Document.item_numbers is a nullable JSONB column; a row that never went
        # through recompute_latest holds NULL. Coerce it to [] so validating a
        # list row (not just the detail page) never raises on it.
        return v or []


class DocumentDetail(DocumentListItem):
    drawing_number_core: str | None
    # item_numbers is inherited from DocumentListItem (with its None→[] coercion).
    tree_path: list[dict[str, str | None]] = Field(default_factory=list)
    revisions: list[RevisionSummary] = Field(default_factory=list)
    latest: RevisionDetail | None = None
    created_at: datetime


class PaginatedDocuments(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[DocumentListItem]


# ─── Final review ────────────────────────────────────────────────────────────
class FinalReviewDocument(BaseModel):
    """One drawing on the «اسناد بازنگری نهایی» card: a document whose latest
    revision is filed and not held for a key-field review. It carries ALL of its
    revisions so the panel can show the version history with the latest — the one
    the database already records as latest_revision_id — marked as final."""
    uuid: str
    full_number: str
    # The drawing number read from the latest revision's file name (display only).
    display_number: str | None = None
    # The drawing number and sheet the OCR read from the title block, and the
    # name the latest revision was uploaded under: the card's title is the file
    # name, with the extracted number and its sheet under it.
    drawing_number_core: str | None = None
    sheet_number: str = ""
    source_filename: str | None = None
    description: str | None = None
    # Mirrors Document.latest_revision_code: the revision marked `is_latest` in
    # `revisions`, kept here so a caller need not scan the list to find it.
    latest_revision_code: str
    revision_count: int
    updated_at: datetime
    # The latest (final) revision's file kind: "pdf" or "image". Lets the card
    # mark a PDF drawing, next to the latest-revision marker it already carries.
    source_format: str = "image"
    revisions: list[RevisionSummary] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class PaginatedFinalReview(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[FinalReviewDocument]


# ─── Editing (final output only — there is no OCR-correction surface) ────────
class TitleBlockUpdate(BaseModel):
    drawing_number: str | None = None
    sheet_number: str | None = None
    revision: str | None = None
    size: str | None = None
    scale: str | None = None
    description: str | None = None
    contractor: str | None = None
    issue: str | None = None
    item_number: list[str] | None = None


class RevisionContentUpdate(BaseModel):
    """Everything a user is allowed to correct on a processed sheet."""
    title_block: TitleBlockUpdate | None = None
    bill_of_material: list[dict[str, Any]] | None = None
    # The column order the operator left the BOM in. Optional: without it the
    # order the row keys arrive in is kept.
    bill_of_material_columns: list[str] | None = None
    revision_list: list[RevisionRow] | None = None
    reference_dwg: list[ReferenceRow] | None = None
    # Free text is edited as one raw block, not row by row.
    other_texts_raw: str | None = None
    # Saving closes every open warning as `corrected` - see update_revision.
    # The old `resolve_warnings` list is no longer read; an older panel that
    # still sends it is not refused, it just no longer needs to.


# ─── Tree ────────────────────────────────────────────────────────────────────
class TreeNode(BaseModel):
    key: str
    code: str
    label: str
    document_count: int
    path: list[str]


class TreeResponse(BaseModel):
    kind: Literal["folders", "documents"]
    level: dict[str, str] | None = None
    breadcrumb: list[dict[str, Any]] = Field(default_factory=list)
    children: list[TreeNode] = Field(default_factory=list)


class TreeRoot(BaseModel):
    total: int


# ─── Ingest ──────────────────────────────────────────────────────────────────
class FolderIngestRequest(BaseModel):
    relative_path: str = ""
    note: str | None = None


class IngestBatchOut(BaseModel):
    uuid: str
    source: str
    root_path: str | None
    note: str | None
    discovered: int
    queued: int
    skipped_duplicate: int
    skipped_empty: int = 0
    created_at: datetime
    finished_scan_at: datetime | None

    model_config = {"from_attributes": True}


class DuplicateInfo(BaseModel):
    """A file that was rejected as already-present, and what it collided with.

    The status matters to the operator: a duplicate of a `dirty`/`failed`
    revision means the sheet IS in the system but needs a retry, which is a
    completely different action from "you already have this".
    """

    filename: str
    revision_uuid: str
    status: str


class UploadResult(BaseModel):
    accepted: int
    duplicates: int
    revisions: list[str]
    batch_uuid: str | None = None
    # Added rather than replacing `duplicates`: existing clients keep working.
    skipped_empty: int = 0
    duplicate_details: list[DuplicateInfo] = Field(default_factory=list)


# ─── Stats ───────────────────────────────────────────────────────────────────
class SystemStats(BaseModel):
    documents: dict[str, int]
    revisions: dict[str, int]
    queue: dict[str, Any]
    graph: dict[str, Any]
    vectors: dict[str, Any] = Field(default_factory=dict)
