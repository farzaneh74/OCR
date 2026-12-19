"""MinIO object storage.

Objects are keyed by document rather than by upload, so the layout on disk
mirrors the tree the panel shows:

    <group>/<unit>/<section>/<dept>/<subdept>/<full_number>/<revision>/original.<ext>
    dirty/<revision_uuid>.<ext>

There are no size limits anywhere in this module. The archive holds 300 dpi A0
scans and the deployment is internal, so capping upload size would only ever
reject legitimate sheets.
"""
from __future__ import annotations

import io
from functools import lru_cache

from minio import Minio
from minio.error import S3Error

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger(__name__)


@lru_cache
def get_client() -> Minio:
    return Minio(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )


def ensure_bucket() -> None:
    client = get_client()
    if not client.bucket_exists(settings.minio_bucket):
        client.make_bucket(settings.minio_bucket)


def object_key(document, revision_code: str, filename: str,
               variant: str = "original") -> str:
    """Build the tree-shaped key for a stored sheet.

    `variant` is "original" for the untouched scan and "display" for the
    straightened copy the panel is served.
    """
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ".png"
    if variant == "display":
        ext = ".png"        # lossless; a 90-degree turn must not re-compress
    rev = revision_code or "_"
    name = f"{variant}{ext}"
    if document is None:
        return f"unfiled/{rev}/{name}"
    return "/".join([
        document.tree_group or "_", document.tree_unit or "_",
        document.tree_section or "_", document.tree_dept or "_",
        document.tree_subdept or "_", document.full_number, rev, name,
    ])


def put_bytes(data: bytes, key: str, content_type: str = "application/octet-stream") -> str:
    client = get_client()
    client.put_object(
        bucket_name=settings.minio_bucket,
        object_name=key,
        data=io.BytesIO(data),
        length=len(data),
        # part_size only matters above 5 MiB; 64 MiB parts keep A0 scans to a
        # handful of round trips.
        part_size=64 * 1024 * 1024,
        content_type=content_type,
    )
    return key


def get_bytes(key: str) -> bytes:
    response = get_client().get_object(settings.minio_bucket, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def move_object(src: str, dst: str) -> str:
    """Copy then delete. Used once the pipeline learns the drawing number and
    the sheet can be filed under its real tree path."""
    if src == dst:
        return dst
    from minio.commonconfig import CopySource
    client = get_client()
    client.copy_object(settings.minio_bucket, dst,
                       CopySource(settings.minio_bucket, src))
    delete_object(src)
    return dst


def delete_object(key: str | None) -> None:
    if not key:
        return
    try:
        get_client().remove_object(settings.minio_bucket, key)
    except S3Error as exc:
        log.warning("Could not delete object %s: %s", key, exc)


def open_stream(key: str, chunk_size: int = 1024 * 1024):
    """Open an object for streaming through the API.

    Returns (generator, content_type, length). The generator closes and releases
    the connection when it is exhausted or the client disconnects, which matters
    here: a browser that navigates away mid-download would otherwise hold a
    MinIO connection open for the rest of the pool's life.

    There is deliberately no presigned-URL variant. Object storage is not
    reachable from the browser in this deployment, so every byte of every scan
    goes through an authenticated API call.
    """
    client = get_client()
    try:
        response = client.get_object(settings.minio_bucket, key)
    except S3Error as exc:
        log.warning("Could not open %s: %s", key, exc)
        raise FileNotFoundError(key) from exc

    content_type = response.headers.get("Content-Type") or _guess_type(key)
    raw_length = response.headers.get("Content-Length")
    length = int(raw_length) if raw_length and raw_length.isdigit() else None

    def iterator():
        try:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            response.close()
            response.release_conn()

    return iterator(), content_type, length


def _guess_type(key: str) -> str:
    ext = key.rsplit(".", 1)[-1].lower() if "." in key else ""
    return {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "tif": "image/tiff", "tiff": "image/tiff", "bmp": "image/bmp",
        "webp": "image/webp", "pdf": "application/pdf",
    }.get(ext, "application/octet-stream")
