"""Every warning code the backend can write has Persian text in the panel.

The panel renders a warning from its code; a code it does not know falls back to
the pipeline's English message. That fallback keeps the page working, but an
operator reading English on a Persian panel is a translation somebody forgot —
so a new code has to arrive in both places at once.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.pipeline.warnings import LOG_ONLY, WARNING, WarningCode, category_of, severity_of

# The frontend is its own repository, cloned next to this one as frontend/.
FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "warnings.ts"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(not FRONTEND.is_file(),
                       reason="the frontend repository is not cloned next to this one"),
]


def _object_keys(source: str, name: str) -> set[str]:
    block = re.search(rf"const {name}: Record<[^\n]*?> = \{{(.*?)\n\}}", source, re.S)
    assert block, f"{name} not found in {FRONTEND}"
    return set(re.findall(r"^\s{2}([a-z_]+):", block.group(1), re.M))


def backend_codes() -> set[str]:
    return {v for k, v in vars(WarningCode).items() if k.isupper()} - {WarningCode.LEGACY}


def carded_codes() -> set[str]:
    """The codes the panel can actually render: a hidden (LOG_ONLY) note never
    reaches it, so it needs no Persian text."""
    return {c for c in backend_codes() if category_of(c) != LOG_ONLY}


def test_every_shown_code_has_a_persian_title():
    titles = _object_keys(FRONTEND.read_text(encoding="utf-8"), "TITLES")

    assert carded_codes() - titles == set()


def test_the_panel_knows_no_code_the_backend_does_not_write():
    """The panel may still list a hidden code's title (harmless), but never one
    the backend cannot produce at all."""
    titles = _object_keys(FRONTEND.read_text(encoding="utf-8"), "TITLES")

    assert titles - backend_codes() == set()


def test_every_shown_warning_has_a_log_label():
    """The log names a warning after the sheet may have been reprocessed and the
    warning itself is gone, so every reviewable code needs its short name."""
    labels = _object_keys(FRONTEND.read_text(encoding="utf-8"), "LABELS")
    reviewable = {c for c in carded_codes() if severity_of(c) == WARNING}

    assert reviewable - labels == set()
