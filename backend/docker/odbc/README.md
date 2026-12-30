# Microsoft ODBC Driver 18 for SQL Server, for the backend image

The backend image reaches SQL Server through `pyodbc` and Microsoft's ODBC
Driver 18. These `.deb` files are that driver and the unixODBC it plugs into,
for Debian 12 (bookworm) on amd64 — the base of `python:3.11-slim-bookworm`.

They are kept here because `apt-get` cannot run on the network that builds the
image: apt downloads are intercepted, and every `.deb` comes back as a block
page. The Dockerfile installs these with `dpkg -i`, which needs no network.

They are exactly what the base image is missing; everything else the driver
needs (Kerberos, OpenSSL 3, libstdc++) is already in it. The driver uses the
image's OpenSSL 3, which does not run Red Hat's FIPS self-test, so it is safe on
the FIPS-enabled servers (the Dockerfile checks this on every build).

| File | From | SHA-256 |
|---|---|---|
| `msodbcsql18_18.7.2.1-1_amd64.deb` | packages.microsoft.com/debian/12/prod | `c739ba71614ca757ff8946d1c5723725c326720906b410daee155ce79fa816fa` |
| `libodbc2_2.3.11-2+deb12u1_amd64.deb` | deb.debian.org bookworm | `0af106cc7545f86bfa2d6f4fe644b98470704e73568feb395e07d5d60eeaefe4` |
| `libodbcinst2_2.3.11-2+deb12u1_amd64.deb` | deb.debian.org bookworm | `416463622a35f7e981577f0c817a3d6148a7eb99225d5f9cf433187be3f91c33` |
| `odbcinst_2.3.11-2+deb12u1_amd64.deb` | deb.debian.org bookworm | `eb714b2ed87f24fd683f8eea8dbd1a3ac63eff06666df33e119962681f7c1600` |
| `unixodbc_2.3.11-2+deb12u1_amd64.deb` | deb.debian.org bookworm | `94489ee2a1cde711ef96075b4a2506ccf2005f2c472b5361b77b07f3164a081d` |
| `unixodbc-common_2.3.11-2+deb12u1_all.deb` | deb.debian.org bookworm | `3e212d254f50c0310406255dc71e038682b0a02b66aed06df323273be53d9123` |
| `libltdl7_2.4.7-7~deb12u1_amd64.deb` | deb.debian.org bookworm | `8070b550321d4bd1c298f52f75374898d39112b709026d2ea5362ef1277b775a` |

Each was checked against the SHA-256 in its repository's signed package index
when it was downloaded.

The driver is Microsoft's, under its licence: <https://aka.ms/odbc18eula>. The
Dockerfile accepts it (`ACCEPT_EULA=Y`), as installing it with apt would ask to.

## Refreshing them

On a machine with ordinary internet access:

```bash
cd backend/docker/odbc
rm -f *.deb
curl -fLO https://packages.microsoft.com/debian/12/prod/pool/main/m/msodbcsql18/msodbcsql18_18.7.2.1-1_amd64.deb
for p in u/unixodbc/libodbc2_2.3.11-2+deb12u1_amd64.deb \
         u/unixodbc/libodbcinst2_2.3.11-2+deb12u1_amd64.deb \
         u/unixodbc/odbcinst_2.3.11-2+deb12u1_amd64.deb \
         u/unixodbc/unixodbc_2.3.11-2+deb12u1_amd64.deb \
         u/unixodbc/unixodbc-common_2.3.11-2+deb12u1_all.deb \
         libt/libtool/libltdl7_2.4.7-7~deb12u1_amd64.deb; do
  curl -fLO "https://deb.debian.org/debian/pool/main/$p"
done
sha256sum -c <<'EOF'
c739ba71614ca757ff8946d1c5723725c326720906b410daee155ce79fa816fa  msodbcsql18_18.7.2.1-1_amd64.deb
0af106cc7545f86bfa2d6f4fe644b98470704e73568feb395e07d5d60eeaefe4  libodbc2_2.3.11-2+deb12u1_amd64.deb
416463622a35f7e981577f0c817a3d6148a7eb99225d5f9cf433187be3f91c33  libodbcinst2_2.3.11-2+deb12u1_amd64.deb
eb714b2ed87f24fd683f8eea8dbd1a3ac63eff06666df33e119962681f7c1600  odbcinst_2.3.11-2+deb12u1_amd64.deb
94489ee2a1cde711ef96075b4a2506ccf2005f2c472b5361b77b07f3164a081d  unixodbc_2.3.11-2+deb12u1_amd64.deb
3e212d254f50c0310406255dc71e038682b0a02b66aed06df323273be53d9123  unixodbc-common_2.3.11-2+deb12u1_all.deb
8070b550321d4bd1c298f52f75374898d39112b709026d2ea5362ef1277b775a  libltdl7_2.4.7-7~deb12u1_amd64.deb
EOF
```

A newer driver version means a new file name and checksum here; the Dockerfile
picks the files up by pattern (`msodbcsql18_*.deb`), so it needs no change.
