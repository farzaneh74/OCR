"""Fail the image build if any shared library would abort on a FIPS host.

A library built from Red Hat's OpenSSL sources carries a FIPS self-test that
runs when the kernel is in FIPS mode (/proc/sys/crypto/fips_enabled = 1, as on
the production servers) and cannot pass outside a Red Hat system, so it aborts
the whole process:

    crypto/fips/fips.c:154: OpenSSL internal error: FATAL FIPS SELFTEST FAILURE

pymssql's wheels bundle such a libcrypto (1.1.1k). The build machine is not in
FIPS mode, so nothing would show it until the server ran the image. This looks
for that message inside every shared library the image ships and names the
package it came from.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARKER = b"FATAL FIPS SELFTEST FAILURE"
ROOTS = [Path(sys.prefix) / "lib", Path("/usr/lib"), Path("/usr/local/lib"), Path("/opt/microsoft")]


def libraries():
    seen = set()
    for root in ROOTS:
        if not root.is_dir():
            continue
        for path in root.rglob("*.so*"):
            if path.is_file() and not path.is_symlink() and path.resolve() not in seen:
                seen.add(path.resolve())
                yield path


def main() -> int:
    bad = []
    for path in libraries():
        try:
            if MARKER in path.read_bytes():
                bad.append(path)
        except OSError:
            continue
    if bad:
        print("These libraries run Red Hat's FIPS self-test and abort the process on a "
              "FIPS-enabled server ('FATAL FIPS SELFTEST FAILURE'):", file=sys.stderr)
        for path in bad:
            print(f"  {path}", file=sys.stderr)
        print("Remove the Python package that ships them (pymssql does; use pyodbc with "
              "Microsoft's ODBC driver).", file=sys.stderr)
        return 1
    print("FIPS check: no library carries the Red Hat FIPS self-test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
