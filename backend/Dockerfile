# ── API / worker image ───────────────────────────────────────────────────────
# One image serves both roles; the command decides which. That keeps the
# pipeline code identical on both sides, which matters because the API imports
# a few pure helpers out of it (drawing-number repair on user edits).
#
# CPU-only, deliberately. Nothing in here loads a model: detection, OCR,
# structuring and embedding are all separate containers.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ── No apt layer at all ────────────────────────────────────────────────────
# There used to be one, installing build-essential + libpq-dev + curl (and,
# before the detector moved out, libGL + glib for ultralytics/opencv). Every
# package it wanted is now unnecessary:
#
#   build-essential, libpq-dev  these compile psycopg2 from source, and this
#     image installs `psycopg2-binary`, which ships manylinux wheels. Nothing
#     left in requirements.txt needs a compiler.
#   libgl1, libglib2.0-0        ultralytics/opencv. Gone with the detector.
#   curl                        only ever used by the compose healthcheck,
#     which now makes the same request with the interpreter already in the
#     image. `mocks/model_server` has done it that way all along.
#
# Dropping the layer is not tidiness. On this network apt is intercepted and
# every .deb comes back as a ~930-byte block page ("File has unexpected size
# (931 != 237376)"), so `apt-get update` failed the build outright. No apt
# layer, no interception, no failed build — pip alone reaches PyPI, over HTTPS,
# through the CA installed below.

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
COPY docker/ca-certs/ /usr/local/share/ca-certificates/
RUN update-ca-certificates

# pip carries its own CA bundle and ignores the system store unless told
# otherwise, so installing the CA above is not by itself enough.
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt     REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt     SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

# One requirements file, and no torch in it. This image runs no model: every
# one of them — detection, OCR, structuring, embedding — is a separate
# container reached over HTTP, so nothing here wants a GPU.
COPY requirements.txt ./
# Retries/timeout: the link out of this network drops handshakes intermittently.
RUN pip install --retries 10 --timeout 60 -r requirements.txt

COPY app/ ./app/
# Reference logos shown to the model with the contractor list. Copied
# explicitly because this image takes named directories, not the whole
# context - a logo that never reaches the container is a prompt that
# silently carries no logo.
COPY assets/ ./assets/
COPY alembic/ ./alembic/
COPY alembic.ini manage.py ./
COPY docker/entrypoint.sh /entrypoint.sh
# Normalised here because Windows editors and checkouts break it in two ways:
# CRLF endings (core.autocrlf) make the shebang `bash\r` - exit 127 - and a
# UTF-8 byte-order mark in front of `#!` makes it no script at all - "exec
# format error", exit 255. Strip both, and run it through bash explicitly so
# the shebang line is not load-bearing either way.
RUN sed -i -e '1s/^\xEF\xBB\xBF//' -e 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

EXPOSE 8080
ENTRYPOINT ["bash", "/entrypoint.sh"]
CMD ["api"]
