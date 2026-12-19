# ── YOLO region detector service ─────────────────────────────────────────────
# Runs standalone and speaks /v1/detect; the application only ever talks to it
# over HTTP. This container is where torch and ultralytics live now — moving
# them out of the api/worker image is the entire point of the service.
#
# The one thing it shares with services/embedding on purpose is the cu132 wheel
# index: the default PyPI torch is a different build, and two GPU containers in
# one stack loading different CUDA runtimes is a bad afternoon. The rest differs
# — that image is CUDA 13.2 base on Ubuntu 22.04 installing system-wide, this
# one is cudnn-runtime on 24.04 in a venv.
#
# NOTE: this is a big image and it is NOT part of the development stack. For
# day-to-day work use docker-compose.dev.yml, which serves /v1/detect from
# mocks/model_server instead and builds nothing larger than a slim Python base.
FROM nvidia/cuda:13.2.1-cudnn-runtime-ubuntu24.04

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DETECTOR_MODEL_PATH=/models/best-26s.pt

# libGL and glib are ultralytics/opencv dependencies. They used to be installed
# into the application image for exactly this reason; this is where they belong.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.12 python3-pip python3.12-venv libgl1 libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# No CA-certificate layer here, unlike the api image and the mock server. Those
# two install a corporate TLS-inspection CA so pip can verify PyPI on a network
# that re-signs it; this image needs no such thing at run time — the weights are
# mounted, and it makes no outbound connection at all. If pip fails the layer
# below with "unable to get local issuer certificate", you are building behind
# an intercepting proxy: build somewhere with a clean route, or copy the CA
# block out of the root Dockerfile. Do not reach for --trusted-host, which turns
# verification off permanently.
COPY requirements.txt .
# Retries/timeout: the link out of this network drops handshakes intermittently,
# and this layer pulls the torch stack, so a single transient failure costs the
# whole multi-gigabyte download.
RUN pip install --upgrade pip && \
    pip install --retries 10 --timeout 60 -r requirements.txt

# No weights are baked in — unlike the embedding service, which downloads its
# model at build time. `best-26s.pt` is the customer's own trained checkpoint,
# so it is bind-mounted at /models by docker-compose.yml and versions
# independently of this image.
COPY server.py .

EXPOSE 8000
# start-period covers loading a .pt onto the GPU — seconds, not the ten minutes
# vLLM needs, but long enough that the worker does not start against a detector
# that is still coming up.
HEALTHCHECK --interval=30s --timeout=10s --retries=10 --start-period=60s \
    CMD curl -fsS http://localhost:8000/health || exit 1

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
