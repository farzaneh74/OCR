"""Client for the region-detection service.

The YOLO detector runs in its own container and speaks `/v1/detect`. Nothing
here imports torch or ultralytics — this module only makes HTTP calls, so the
API and worker images carry no GPU stack at all and the detector can be swapped,
restarted or moved to another host without touching application code.

Why only boxes come back: the pipeline crops the sheet itself. A crop is a PIL
image that is fed to OCR moments later, and the caller already holds the
full-resolution sheet the crop is taken from — returning crops over the wire
would double the traffic and buy nothing.

Why the sheet is sent at full resolution: the extraction chain is calibrated
against detections made on the original pixels. Downscaling first would put a
second resample in front of the one ultralytics already does internally, and the
boxes would move — invisibly, since nothing would error.
"""
from __future__ import annotations

import base64
import io

import httpx
from PIL import Image

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger(__name__)


class DetectionError(RuntimeError):
    """The detector service could not be reached, or answered an error.

    The pipeline turns this into `ModelServerUnavailable`, so a sheet is
    requeued rather than condemned when the detector is down.
    """


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=settings.detector_base_url.rstrip("/"),
        timeout=settings.detector_timeout_seconds,
    )


def encode_png(image: Image.Image) -> str:
    """Base64 PNG of the sheet, losslessly and at full size.

    `compress_level=1` rather than Pillow's default 6: this is a hop to a
    container on the same host, so the CPU spent squeezing a 140 MP scan costs
    more wall time than the bytes it saves.
    """
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def detect(image: Image.Image, conf: float | None = None) -> list[dict]:
    """Detect regions on one sheet.

    Returns `[{"label": str, "box": [x1, y1, x2, y2], "conf": float}]` in the
    pixel coordinates of the image passed in. Raises `DetectionError` when the
    service is unreachable or fails.
    """
    width, height = image.size
    payload = {
        "image": encode_png(image),
        # Sent, not inferred, so a truncated upload is rejected by the service
        # instead of being detected on. It is also what lets the mock server
        # answer this route without decoding pixels.
        "width": width,
        "height": height,
        "conf": conf,
    }

    try:
        with _client() as client:
            response = client.post("/v1/detect", json=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        raise DetectionError(f"detector service unreachable: {exc}") from exc

    detections = data.get("detections")
    if detections is None:
        raise DetectionError(f"detector service returned no detections field: {data}")

    return [
        {"label": d["label"], "box": list(d["box"]), "conf": float(d["conf"])}
        for d in detections
    ]


def probe_labels() -> dict | None:
    """Ask the service which classes its checkpoint has.

    Not used by the pipeline — it reads labels straight off each detection — but
    it makes "which weights is this container actually running?" answerable
    without a shell in the container.
    """
    try:
        with _client() as client:
            response = client.get("/v1/models")
            response.raise_for_status()
            entries = response.json().get("data") or []
        return entries[0].get("names") if entries else None
    except Exception as exc:
        log.debug("Could not read detector classes from /v1/models: %s", exc)
        return None
