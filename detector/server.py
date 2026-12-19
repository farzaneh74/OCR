"""YOLO region detection as a standalone service.

Runs the trained sheet detector (`best-26s.pt`, two classes: title_block and
text) and answers with boxes. Nothing in the main application imports
ultralytics or torch; the backend talks to this over HTTP like any other model
server, which is what keeps the api/worker image CPU-only.

Two deliberate differences from services/embedding:

  * The weights are MOUNTED, not baked into the image. They are the customer's
    own trained checkpoint, not something downloadable from a hub, so there is
    no build-time snapshot_download and no offline flags to set.
  * Only boxes come back — no crops. Cropping needs the full-resolution sheet
    that the caller already holds, and every crop it makes is fed to OCR
    locally; shipping them back would double the traffic to no purpose.
"""
import base64
import io
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from PIL import Image
from pydantic import BaseModel, Field

# Large-format A0 sheets at 300 dpi exceed Pillow's decompression-bomb guard.
# These are trusted internal scans, so the guard is disabled rather than tuned —
# the same choice app/pipeline/core.py makes on the calling side.
Image.MAX_IMAGE_PIXELS = None

MODEL_PATH = os.getenv("DETECTOR_MODEL_PATH", "/models/best-26s.pt")

# Confidence floor used when a request does not carry one. The application
# normally sends its own (YOLO_CONF), so this is only a fallback for a bare
# curl; it matches the pipeline's default rather than ultralytics' 0.25.
DEFAULT_CONF = float(os.getenv("DETECTOR_CONF", "0.01"))

model = None
device = "cpu"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global model, device
    import torch
    from ultralytics import YOLO

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Loading detector weights from {MODEL_PATH} on {device}...")
    model = YOLO(MODEL_PATH)
    model.to(device)
    print(f"Detector loaded successfully! classes={model.names}")
    yield
    print("Shutting down...")


app = FastAPI(title="YOLO region detector", lifespan=lifespan)


class DetectRequest(BaseModel):
    # Base64 PNG at full resolution. Not downscaled: the extraction chain is
    # calibrated against detections made on the original pixels.
    image: str
    # The caller's own view of the image size. Checked against the decode below
    # so a truncated upload fails loudly instead of being detected on quietly,
    # and — the reason it is a required field rather than an inference — it lets
    # mocks/model_server answer this route without decoding pixels at all.
    width: int
    height: int
    conf: Optional[float] = Field(default=None)


class Detection(BaseModel):
    label: str
    box: list[float]          # [x1, y1, x2, y2] in the sent image's pixels
    conf: float


class DetectResponse(BaseModel):
    detections: list[Detection]
    model: str
    names: dict[int, str]


@app.post("/v1/detect", response_model=DetectResponse)
async def detect(request: DetectRequest):
    if model is None:
        raise HTTPException(status_code=503, detail="model still loading")

    try:
        raw = base64.b64decode(request.image)
        image = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"undecodable image: {exc}")

    if image.size != (request.width, request.height):
        raise HTTPException(
            status_code=400,
            detail=f"declared {request.width}x{request.height}, "
                   f"decoded {image.size[0]}x{image.size[1]} — truncated upload?",
        )

    conf = DEFAULT_CONF if request.conf is None else request.conf

    try:
        results = model(image, conf=conf, verbose=False)
    except Exception as exc:
        # A failure here is the server's, not the caller's: 500 so the client
        # treats it as an outage and the sheet is requeued rather than condemned.
        raise HTTPException(status_code=500, detail=f"detection failed: {exc}")

    # The label is resolved here rather than returning class ids, so the client
    # never needs the model's class map to read the answer.
    detections = []
    for r in results:
        for box in r.boxes:
            cls_id = int(box.cls[0])
            detections.append(Detection(
                label=model.names[cls_id],
                box=box.xyxy[0].tolist(),
                conf=float(box.conf[0]),
            ))

    return DetectResponse(detections=detections, model=MODEL_PATH,
                          names=dict(model.names))


# --- Service metadata --------------------------------------------------------
# Same three-endpoint shape as the embedding service: the stack waits on
# /health, and /v1/models lets an operator see which checkpoint and which
# classes a running container actually has.
@app.get("/health")
async def health():
    if model is None:
        raise HTTPException(status_code=503, detail="model still loading")
    return {"status": "ok", "model": MODEL_PATH, "device": device,
            "names": dict(model.names)}


@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [{"id": MODEL_PATH, "object": "model", "owned_by": "local",
                  "names": dict(model.names) if model is not None else None}],
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000)
