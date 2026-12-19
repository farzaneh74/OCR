"""Reference logos, and the field that must never come back empty.

Two corrections live here, and the second is a retraction.

On smaller sheets the contractor is printed as a mark rather than spelled out,
and a model has no way to know what an unfamiliar monogram stands for. So the
mark is shown to it alongside the firm it belongs to. The directory is the
configuration: the filename carries the label, so adding a contractor is
copying a file in rather than editing code.

The retraction is the subcontractor filter. It told the model that if the only
company name it could find was a subcontractor it should leave `contractor`
**empty**, and dropped such names in code as well. That looked conservative and
was the opposite: every sheet in this archive has a contractor, so an empty
field records nothing, and the field emptied far more often than it corrected.
Nothing blanks it now.
"""
from __future__ import annotations

import pytest
from PIL import Image

from app.pipeline import core
from app.pipeline.core import contractor_logos, validate_title_block

pytestmark = pytest.mark.unit


@pytest.fixture()
def logo_dir(tmp_path, monkeypatch):
    """Point the loader at a directory this test owns, cache cleared."""
    monkeypatch.setattr(core, "CONTRACTOR_LOGO_DIR", str(tmp_path))
    contractor_logos.cache_clear()
    yield tmp_path
    contractor_logos.cache_clear()


def write_logo(directory, name: str) -> None:
    Image.new("RGB", (24, 24), "white").save(directory / name)


# ─── The directory is the configuration ──────────────────────────────────────

def test_a_logo_is_labelled_by_its_filename(logo_dir):
    """Adding a contractor's mark should be copying a file in, not a code
    change — so the filename has to be the label."""
    write_logo(logo_dir, "italimpianti.png")

    logos = contractor_logos()

    assert [name for name, _ in logos] == ["italimpianti"]


def test_separators_in_a_filename_become_spaces(logo_dir):
    write_logo(logo_dir, "kobe-steel.png")
    write_logo(logo_dir, "another_firm.png")

    labels = sorted(name for name, _ in contractor_logos())

    assert labels == ["another firm", "kobe steel"]


def test_the_order_is_stable(logo_dir):
    """The prompt is assembled from this list, and a prompt that reshuffles
    between sheets is one more thing changing when a result changes."""
    for name in ("c.png", "a.png", "b.png"):
        write_logo(logo_dir, name)

    assert [n for n, _ in contractor_logos()] == ["a", "b", "c"]


# ─── A hint, never a dependency ──────────────────────────────────────────────

def test_a_missing_directory_is_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "CONTRACTOR_LOGO_DIR", str(tmp_path / "nope"))
    contractor_logos.cache_clear()
    try:
        assert contractor_logos() == []
    finally:
        contractor_logos.cache_clear()


def test_a_file_that_is_not_an_image_is_skipped_not_fatal(logo_dir):
    """One bad file must not cost the prompt every other logo — or the sheet."""
    write_logo(logo_dir, "good.png")
    (logo_dir / "notes.txt").write_text("not a logo")
    (logo_dir / "broken.png").write_bytes(b"this is not a PNG")

    assert [name for name, _ in contractor_logos()] == ["good"]


def test_the_real_logo_in_the_repo_loads():
    """The one that ships. A logo that never reaches the container is a prompt
    that silently carries no logo, which is indistinguishable from working."""
    contractor_logos.cache_clear()
    try:
        labels = [name for name, _ in contractor_logos()]
    finally:
        contractor_logos.cache_clear()

    assert "italimpianti" in labels


# ─── The field is never blanked ──────────────────────────────────────────────

@pytest.mark.parametrize("name", ["NISIC", "NISCO", "TOSS", "ITALIMPIANTI"])
def test_validation_never_empties_the_contractor(name):
    """The retraction, pinned.

    A filter used to blank names it judged to be subcontractors. Every sheet has
    a contractor, so an empty field does not record doubt — it loses the fact,
    and it loses it in a way that looks like a clean read.
    """
    result, _problems = validate_title_block({
        "is_readable": True,
        "drawing_number": "34-04-01-S-Z4-010",
        "contractor": name,
    })

    assert result["contractor"] == name


def test_a_contractor_is_still_trimmed():
    result, _ = validate_title_block({
        "is_readable": True,
        "drawing_number": "34-04-01-S-Z4-010",
        "contractor": "  ITALIMPIANTI  ",
    })

    assert result["contractor"] == "ITALIMPIANTI"
