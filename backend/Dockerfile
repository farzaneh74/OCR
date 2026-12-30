# ── API / worker image ───────────────────────────────────────────────────────
# One image serves both roles; the command decides which. That keeps the
# pipeline code identical on both sides, which matters because the API imports
# a few pure helpers out of it (drawing-number repair on user edits).
#
# CPU-only, deliberately. Nothing in here loads a model: detection, OCR,
# structuring and embedding are all separate containers.
# Debian 12 (bookworm), named rather than implied: the SQL Server ODBC driver in
# docker/odbc is the Debian 12 build, and `python:3.11-slim` alone now follows
# whichever Debian is newest.
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ── No apt-get: the SQL Server driver comes from docker/odbc ────────────────
# On this network apt is intercepted and every .deb comes back as a ~930-byte
# block page ("File has unexpected size (931 != 237376)"), so `apt-get update`
# fails the build outright. The one system package this image needs - Microsoft's
# ODBC Driver 18 for SQL Server, with the unixODBC it plugs into - is therefore
# kept in the repository as .deb files (docker/odbc, with the script that
# refreshes them) and installed with dpkg, which touches no network.
#
# Those seven packages are exactly what python:3.11-slim-bookworm lacks: the
# driver's other needs (Kerberos, OpenSSL 3, libstdc++) are already in the base
# image. The driver links against that OpenSSL 3, which does not run Red Hat's
# FIPS self-test - see the check after `pip install`.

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
COPY docker/odbc/ /tmp/odbc/
# unixODBC first: the driver's install script registers it with `odbcinst`.
# ACCEPT_EULA=Y accepts Microsoft's licence for the driver
# (https://aka.ms/odbc18eula), as `apt-get install msodbcsql18` would ask to.
RUN DEBIAN_FRONTEND=noninteractive dpkg -i \
        /tmp/odbc/libltdl7_*.deb /tmp/odbc/libodbc2_*.deb /tmp/odbc/unixodbc-common_*.deb \
        /tmp/odbc/libodbcinst2_*.deb /tmp/odbc/unixodbc_*.deb /tmp/odbc/odbcinst_*.deb \
 && ACCEPT_EULA=Y DEBIAN_FRONTEND=noninteractive dpkg -i /tmp/odbc/msodbcsql18_*.deb \
 && odbcinst -q -d -n "ODBC Driver 18 for SQL Server" \
 && rm -rf /tmp/odbc

COPY requirements.txt ./
# Retries/timeout: the link out of this network drops handshakes intermittently.
RUN pip install --retries 10 --timeout 60 -r requirements.txt

# ── FIPS: refuse a library that would abort the process ─────────────────────
# The servers run with the kernel in FIPS mode. A library built from Red Hat's
# OpenSSL sources (pymssql's wheel bundles one, libcrypto 1.1.1k) sees that,
# runs a FIPS self-test it cannot pass outside a Red Hat system, and kills the
# process: "crypto/fips/fips.c:154: OpenSSL internal error: FATAL FIPS SELFTEST
# FAILURE ... Aborted (core dumped)". Nothing on a build machine without FIPS
# shows it, so the image is searched for that code here, and the build stops
# with the culprit's name instead of the server crashing later.
COPY docker/check_fips.py /usr/local/bin/check_fips.py
RUN python /usr/local/bin/check_fips.py \
 && python -c "import pyodbc; d = pyodbc.drivers(); assert 'ODBC Driver 18 for SQL Server' in d, d; print('pyodbc sees', d)"

# For a SQL Server older than 2016 that speaks only TLS 1.0/1.1 or offers a
# weak certificate: MSSQL_LEGACY_TLS=true points OpenSSL at this file
# (docker/entrypoint.sh). Not used otherwise.
COPY docker/openssl-legacy-tls.cnf /etc/ssl/openssl-legacy-tls.cnf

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
