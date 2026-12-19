"""HTTP-surface tests: what each endpoint promises to each caller.

Everything under here goes through the real FastAPI application via the
`client` / `viewer_client` / `admin_client` / `superadmin_client` fixtures in
tests/conftest.py. Nothing in here opens a socket — storage, Neo4j, Qdrant, the
embedding service and Celery are all replaced by autouse fakes.
"""
