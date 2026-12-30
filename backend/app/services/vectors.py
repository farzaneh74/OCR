"""Vector store (Qdrant).

One point per document, carrying a multimodal vector of its latest revision —
extracted text fused with the sheet image — plus enough payload to filter
without a round trip to the database.

Nothing reads from this yet — search is not built. It is kept current from the
moment documents start arriving so that when search is switched on, the archive
is already indexed instead of needing an 800k-document backfill.

Like the graph, this is a projection: the database (SQL Server) is the source of truth and the
collection can be rebuilt from it at any time.
"""
from __future__ import annotations

import base64
import io
import uuid as uuid_mod
from functools import lru_cache

from qdrant_client import QdrantClient, models

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger("pipeline.vectors")


@lru_cache
def get_client() -> QdrantClient:
    return QdrantClient(url=settings.qdrant_url, timeout=settings.qdrant_timeout_seconds)


def point_id(document_uuid: str) -> str:
    """Qdrant wants a UUID or an integer, and the document's own uuid is both
    stable and unique — so re-indexing a document overwrites its point instead
    of accumulating duplicates."""
    return str(uuid_mod.UUID(document_uuid))


def ensure_collection(dimension: int | None = None) -> bool:
    """Create the collection if it is missing. Returns whether it is usable.

    The dimension comes from the embedding service rather than a constant, so
    changing the model does not mean editing the application.
    """
    if not settings.vectors_enabled:
        return False

    client = get_client()
    name = settings.qdrant_collection

    try:
        if client.collection_exists(name):
            return True
    except Exception as exc:
        log.warning("Qdrant unreachable: %s", exc)
        return False

    if dimension is None:
        from app.services import embeddings
        dimension = embeddings.probe_dimension()
    if not dimension:
        log.warning("Cannot create collection %r without a vector dimension", name)
        return False

    try:
        client.create_collection(
            collection_name=name,
            vectors_config=models.VectorParams(
                size=dimension, distance=models.Distance.COSINE),
            # Indexing is deferred during the bulk import and switched on once
            # the archive has landed; building an HNSW graph while 800k points
            # stream in is far slower than building it once at the end.
            optimizers_config=models.OptimizersConfigDiff(
                indexing_threshold=settings.qdrant_indexing_threshold),
        )
        for field, schema in [
            ("full_number", models.PayloadSchemaType.KEYWORD),
            ("tree_group", models.PayloadSchemaType.KEYWORD),
            ("tree_unit", models.PayloadSchemaType.KEYWORD),
            ("tree_section", models.PayloadSchemaType.KEYWORD),
            ("tree_dept", models.PayloadSchemaType.KEYWORD),
            ("tree_subdept", models.PayloadSchemaType.KEYWORD),
            ("item_numbers", models.PayloadSchemaType.KEYWORD),
        ]:
            client.create_payload_index(name, field_name=field, field_schema=schema)
        log.info("Created Qdrant collection %r (dim=%d)", name, dimension)
        return True
    except Exception as exc:
        log.error("Could not create collection %r: %s", name, exc)
        return False


def prepare_image(raw: bytes) -> str | None:
    """Shrink a sheet scan to something worth sending to the embedding service.

    The source is a 32 MP A0 scan. Sent as-is and base64-encoded, one document
    would be tens of megabytes on the wire, and across 800k documents that is
    the difference between an index that builds overnight and one that never
    finishes. The vision encoder works from a few hundred thousand pixels
    anyway, so the long edge is capped and the rest is thrown away.

    Grayscale, because these are line drawings: colour costs three times the
    bytes and carries nothing.
    """
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None

    try:
        image = Image.open(io.BytesIO(raw)).convert("L")
    except Exception as exc:
        log.warning("could not decode sheet for embedding: %s", exc)
        return None

    longest = max(image.size)
    limit = settings.embedding_image_max_edge
    if longest > limit:
        scale = limit / longest
        image = image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
            Image.LANCZOS,
        )

    buffer = io.BytesIO()
    # WEBP at this size is a fraction of PNG and the encoder cannot tell.
    image.save(buffer, format="WEBP", quality=80, method=4)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def upsert_document(document, revision, image_bytes: bytes | None = None) -> dict:
    """Index one document from its latest revision, image included."""
    if not settings.vectors_enabled:
        return {"skipped": "vectors disabled"}

    from app.services import embeddings

    image_b64 = None
    if image_bytes and settings.embedding_use_image:
        image_b64 = prepare_image(image_bytes)

    try:
        text = embeddings.build_document_text(document, revision)
        if not text.strip() and not image_b64:
            return {"skipped": "no text and no image"}
        vector = embeddings.embed_document(text, image_b64)
    except Exception as exc:
        log.error("embedding failed for %s: %s", document.full_number, exc)
        return {"ok": False, "error": str(exc)[:200]}

    if not ensure_collection(len(vector)):
        return {"ok": False, "error": "collection unavailable"}

    payload = {
        "document_uuid": document.uuid,
        "full_number": document.full_number,
        "sheet_number": document.sheet_number or "",
        "revision": revision.revision_code or "",
        "description": document.description or "",
        "contractor": document.contractor or "",
        "size": document.size or "",
        "scale": document.scale or "",
        "tree_group": document.tree_group,
        "tree_unit": document.tree_unit,
        "tree_section": document.tree_section,
        "tree_dept": document.tree_dept,
        "tree_subdept": document.tree_subdept,
        "item_numbers": [str(i) for i in (document.item_numbers or [])],
        "reference_count": document.reference_count,
        # Records whether this point was built from text alone, so a later
        # backfill can find the ones that predate image embedding.
        "has_image": bool(image_b64),
    }

    try:
        get_client().upsert(
            collection_name=settings.qdrant_collection,
            points=[models.PointStruct(
                id=point_id(document.uuid), vector=vector, payload=payload)],
            wait=False,
        )
    except Exception as exc:
        log.error("vector upsert failed for %s: %s", document.full_number, exc)
        return {"ok": False, "error": str(exc)[:200]}

    log.info("vector indexed %s rev=%r (%d chars, image=%s, %d dims)",
             document.full_number, revision.revision_code, len(text),
             "yes" if image_b64 else "no", len(vector))
    return {"ok": True, "dimension": len(vector), "chars": len(text),
            "image": bool(image_b64)}


def drop_document(document_uuid: str) -> None:
    """Remove a document's point. Unlike the graph there is no stub concept — a
    vector for a document that no longer exists would only produce results the
    user cannot open."""
    if not settings.vectors_enabled:
        return
    try:
        get_client().delete(
            collection_name=settings.qdrant_collection,
            points_selector=models.PointIdsList(points=[point_id(document_uuid)]),
            wait=False,
        )
        log.info("vector removed for document %s", document_uuid)
    except Exception as exc:
        log.warning("vector delete failed for %s: %s", document_uuid, exc)


def finalize_index() -> dict:
    """Turn indexing back on after a bulk import.

    Called manually once the archive has landed — see `manage.py finalize-vectors`.
    """
    if not settings.vectors_enabled:
        return {"enabled": False}
    try:
        get_client().update_collection(
            collection_name=settings.qdrant_collection,
            optimizer_config=models.OptimizersConfigDiff(indexing_threshold=20_000),
        )
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def stats() -> dict:
    if not settings.vectors_enabled:
        return {"enabled": False}
    try:
        info = get_client().get_collection(settings.qdrant_collection)
        return {
            "enabled": True,
            "points": info.points_count,
            "indexed": info.indexed_vectors_count,
            "status": str(info.status),
        }
    except Exception as exc:
        return {"enabled": True, "error": str(exc)[:200]}
