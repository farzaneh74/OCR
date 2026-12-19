"""A problem somebody reported about a sheet.

Any signed-in user can say "this sheet is wrong" - the data is wrong, the scan
is unreadable, it is a duplicate, it should not have been set aside - and the
technical experts work through those reports from گزارش اسناد. The reporter
sees their own reports and the answer to each in گزارش‌های من, and on the
document page.

A report is about a document (a processed sheet) or about a revision that was
set aside and so belongs to no document. The sheet's number and file name are
copied in, like the edit log: a report outlives a sheet that is deleted or
re-filed, and must still say what it was about.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


class ReportStatus:
    NEW = "new"                  # تازه
    IN_PROGRESS = "in_progress"  # در حال پیگیری
    CLOSED = "closed"            # بسته‌شده

    ALL = (NEW, IN_PROGRESS, CLOSED)


class ReportCategory:
    WRONG_DATA = "wrong_data"              # اطلاعات اشتباه
    UNREADABLE_IMAGE = "unreadable_image"  # تصویر ناخوانا
    DUPLICATE = "duplicate"                # سند تکراری
    WRONGLY_REJECTED = "wrongly_rejected"  # نباید کنار گذاشته می‌شد
    OTHER = "other"                        # سایر

    ALL = (WRONG_DATA, UNREADABLE_IMAGE, DUPLICATE, WRONGLY_REJECTED, OTHER)


class DocumentReport(Base):
    __tablename__ = "document_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True, index=True)
    # Copied in - see the module docstring.
    document_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    revision_code: Mapped[str | None] = mapped_column(String(4), nullable=True)

    category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False,
                                        default=ReportStatus.NEW, index=True)

    reporter_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    reporter_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reporter_full_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reporter_role: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # The technical expert's answer, which the reporter reads.
    reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    replied_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    replied_by_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    attachments: Mapped[list["ReportAttachment"]] = relationship(
        back_populates="report", cascade="all, delete-orphan", order_by="ReportAttachment.id")

    @property
    def code(self) -> str:
        """What people call it - R-0412."""
        return f"R-{self.id:04d}"

    def __repr__(self) -> str:
        return f"<DocumentReport {self.code} {self.category} {self.status}>"


class ReportAttachment(Base):
    __tablename__ = "report_attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("document_reports.id", ondelete="CASCADE"), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)

    report: Mapped[DocumentReport] = relationship(back_populates="attachments")
