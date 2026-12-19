# ── MOCK model server ────────────────────────────────────────────────────────
# Stands in for llama.cpp (OCR), vLLM (structuring) and the embedding service.
# One image serves all three; MOCK_ROLE decides which. See app.py.
#
# A plain slim base, not a CUDA one: this image is what makes the stack runnable
# on a laptop and in CI, so it must not depend on a driver, a runtime, or a
# multi-gigabyte layer. It builds in seconds and carries no model weights.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    MOCK_ROLE=auto \
    MOCK_PORT=8000

WORKDIR /app

# ── Corporate TLS inspection ─────────────────────────────────────────────────
# This network terminates TLS at a Sophos appliance, so PyPI is served with a
# re-signed certificate. The host trusts that CA because it is in the Windows
# store; a container has no idea about it, and pip fails every download with
# "unable to get local issuer certificate".
#
# Anything dropped in ca-certs/ is installed into the system trust store here.
# The directory ships empty, so on a normal network this is a no-op. The point
# is that verification stays ON: --trusted-host would have been one line, and
# would have disabled certificate checking in the image permanently.
COPY ca-certs/ /usr/local/share/ca-certificates/
RUN update-ca-certificates

# pip carries its own CA bundle and ignores the system store unless told
# otherwise, so installing the CA above is not by itself enough.
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt     REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt     SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

COPY requirements.txt .
# No `pip install --upgrade pip` here. That step, and only that step, failed
# repeatedly against files.pythonhosted.org while ordinary installs through the
# same pip on the same image succeeded — so it was never a CA or a proxy
# problem, and --trusted-host would have disabled verification to work around
# something that was not broken. The base image's pip installs these three
# packages perfectly well.
#
# Retries and a longer timeout are kept because the link out of this network
# does drop the occasional handshake.
RUN pip install --retries 10 --timeout 60 -r requirements.txt

COPY app.py .

EXPOSE 8000

# Python, not curl: curl is not in the slim base and installing it would mean an
# apt layer for one HTTP call the interpreter can already make.
HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=5s \
    CMD python -c "import os,urllib.request; \
urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('MOCK_PORT','8000'))" \
    || exit 1

# Shell form so MOCK_PORT is expanded: the same image has to listen on 8080 when
# it replaces llama.cpp and on 8000 when it replaces vLLM or the embedder,
# because the application's base URLs name the port the real service used.
CMD uvicorn app:app --host 0.0.0.0 --port ${MOCK_PORT}
