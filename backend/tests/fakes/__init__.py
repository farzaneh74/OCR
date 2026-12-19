"""Offline stand-ins for everything in this system that needs a GPU.

Four dependencies cannot run in CI, on a laptop, or in the test suite: region
detection (YOLO), OCR (dots.mocr on llama.cpp), structuring (Qwen on vLLM) and
the embedding service. All four are separate containers now, and the pipeline
reaches three of them through the module-level names `detect_regions`,
`ocr_client` and `struct_client` in `app/pipeline/core.py` — so replacing those
three names replaces every model call the pipeline makes:

    from tests.fakes import FakeDetector, fake_ocr_client, fake_struct_client

    monkeypatch.setattr(core, "detect_regions", FakeDetector())
    monkeypatch.setattr(core, "ocr_client", fake_ocr_client())
    monkeypatch.setattr(core, "struct_client", fake_struct_client())

These are in-process and involve no sockets. When a test needs the models to be
reachable over HTTP instead — an end-to-end run through the worker, or the
embedding service, which the backend only ever talks to over the wire — use the
standalone mock server in `mocks/model_server/` and the
`docker-compose.mock.yml` override.
"""
from __future__ import annotations

from tests.fakes.models import (
    DEFAULT_BOXES,
    DEFAULT_OCR_ELEMENTS,
    DEFAULT_STRUCT_PAYLOAD,
    SAMPLE_DRAWING_NUMBER,
    FakeChatClient,
    FakeCompletion,
    FakeDetector,
    fake_ocr_client,
    refine_reply,
    fake_struct_client,
)
from tests.fakes.sheets import blank_png, synthetic_sheet

__all__ = [
    "DEFAULT_BOXES",
    "DEFAULT_OCR_ELEMENTS",
    "DEFAULT_STRUCT_PAYLOAD",
    "SAMPLE_DRAWING_NUMBER",
    "FakeChatClient",
    "FakeCompletion",
    "FakeDetector",
    "blank_png",
    "fake_ocr_client",
    "refine_reply",
    "fake_struct_client",
    "synthetic_sheet",
]
