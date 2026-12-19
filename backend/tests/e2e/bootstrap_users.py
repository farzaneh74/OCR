#!/usr/bin/env python
"""Create the two accounts the e2e suite logs in as.

    python tests/e2e/bootstrap_users.py

Run once against a stack before `pytest --e2e`. Idempotent: it resets the
passwords of accounts that already exist rather than failing on them.

Dedicated accounts, not the deployment's own `admin`: the suite would otherwise
need that account's password in an environment variable, and a test run that
changes a password or deactivates a user would lock a real operator out.

The roles are the ones `app/schemas/user.py` will serialize —
`^(superadmin|admin|viewer)$`. `require_admin_or_above` only asks whether the
role is `superadmin` or `admin`, so a viewer with any other value *behaves*
read-only and every permission test still passes, but `GET /users/me` then
fails its own response model with a 500. Write `viewer`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# repo root, so `import app...` resolves when run as a plain script
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PG_URL = os.getenv(
    "E2E_PG_URL", "postgresql+psycopg2://admin:admin@localhost:5432/naghshekhani")

# All THREE roles, not two. `e2e_admin` is a superadmin despite its name, so
# for a long time the plain `admin` role in the middle had no account and
# therefore no test — which is how a page the rail shows to admins ended up
# calling an endpoint only superadmins could reach.
ACCOUNTS = [
    (os.getenv("E2E_ADMIN_USER", "e2e_admin"),
     os.getenv("E2E_ADMIN_PASSWORD", "e2e-Passw0rd!"), "superadmin"),
    (os.getenv("E2E_MANAGER_USER", "e2e_manager"),
     os.getenv("E2E_MANAGER_PASSWORD", "e2e-Passw0rd!"), "admin"),
    (os.getenv("E2E_VIEWER_USER", "e2e_viewer"),
     os.getenv("E2E_VIEWER_PASSWORD", "e2e-Passw0rd!"), "viewer"),
]


def main() -> int:
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from app.core.security import hash_password
    from app.models.user import User

    engine = create_engine(PG_URL)
    session = sessionmaker(bind=engine)()
    try:
        for username, password, role in ACCOUNTS:
            user = session.execute(
                select(User).where(User.username == username)
            ).scalar_one_or_none()
            action = "updated"
            if user is None:
                user = User(username=username)
                session.add(user)
                action = "created"
            user.hashed_password = hash_password(password)
            user.role = role
            if hasattr(user, "is_active"):
                user.is_active = True
            print(f"{action}: {username} ({role})")
        session.commit()
    finally:
        session.close()
        engine.dispose()
    print("\nready — run: pytest e2e/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
