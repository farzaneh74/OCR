# Detector

The YOLO title-block detector of دستیار هوشمند نقشه‌خوانی, behind
`POST /v1/detect`. torch and ultralytics live in this image so that the backend
image carries neither; the backend only ever talks to it over HTTP
(`DETECTOR_BASE_URL`).

| Route | |
|---|---|
| `POST /v1/detect` | the detected regions of one sheet |
| `GET /health` | 503 until the checkpoint is loaded, then the checkpoint, the device and the class names |
| `GET /v1/models` | the loaded checkpoint |

| Variable | Default | |
|---|---|---|
| `DETECTOR_MODEL_PATH` | `/models/best-26s.pt` | the trained checkpoint. Mounted, not baked in |
| `DETECTOR_CONF` | `0.01` | confidence floor |

It runs as the `detector` service of `docker-compose.yml` in the deployment
repository, which expects this one cloned next to it as `detector/` and mounts
its own `models/` (with `best-26s.pt` in it) at `/models`:
https://git.irisaco.com/aig/map-assistant/documentation/deployment

The development stacks use the mock in `model-mock` instead and never build this
image.
