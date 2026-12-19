"""Client for the embedding service.

The model runs in its own container and speaks the OpenAI `/v1/embeddings`
shape. Nothing here imports torch or transformers — this module only makes HTTP
calls, so the API and worker images stay small and the embedding model can be
swapped, restarted or moved to another host without touching the application.

What gets embedded: one vector per *document*, built from the latest revision,
carrying BOTH the extracted text and the sheet image.

The text is assembled from the fields that actually identify a drawing — its
number, description, contractor, item numbers, and the content of its three
tables — rather than from the raw OCR dump, which is full of dimension strings
and stray characters that carry no meaning for retrieval.

The image matters because these are drawings. Two sheets can carry almost
identical text and show completely different things, and a purely textual vector
cannot tell them apart. The model is multimodal, so text and image are fused
into a single vector rather than stored as two.
"""
from __future__ import annotations

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger(__name__)


class EmbeddingError(RuntimeError):
    pass


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=settings.embedding_base_url.rstrip("/"),
        timeout=settings.embedding_timeout_seconds,
    )


# ─── Building the text ───────────────────────────────────────────────────────
def build_document_text(document, revision) -> str:
    """Flatten a document's latest revision into one retrieval-friendly string.

    Order matters a little: identity first, then description, then table
    content, so that a truncated embedding still carries the parts that
    identify the drawing.
    """
    tb = revision.title_block or {}
    ts = revision.text_structured or {}
    parts: list[str] = []

    parts.append(f"Drawing number: {document.full_number}")
    if document.description:
        parts.append(f"Title: {document.description}")
    if document.contractor:
        parts.append(f"Contractor: {document.contractor}")
    if document.size or document.scale:
        parts.append(f"Sheet: size {document.size or '-'}, scale {document.scale or '-'}")
    if document.item_numbers:
        parts.append("Item numbers: " + ", ".join(str(i) for i in document.item_numbers))
    if revision.revision_code:
        parts.append(f"Revision: {revision.revision_code}")

    bom = ts.get("bill_of_material") or []
    if bom:
        rows = []
        for row in bom[:60]:
            if isinstance(row, dict):
                cells = [str(v).strip() for v in row.values() if str(v).strip()]
                if cells:
                    rows.append(" | ".join(cells))
        if rows:
            parts.append("Bill of material:\n" + "\n".join(rows))

    refs = ts.get("reference_dwg") or []
    if refs:
        rows = []
        for row in refs[:60]:
            if isinstance(row, dict):
                number = str(row.get("drawing_number") or "").strip()
                desc = str(row.get("description") or "").strip()
                if number or desc:
                    rows.append(f"{number} {desc}".strip())
        if rows:
            parts.append("Referenced drawings:\n" + "\n".join(rows))

    revisions = ts.get("revision_list") or []
    if revisions:
        rows = []
        for row in revisions[:30]:
            if isinstance(row, dict):
                desc = str(row.get("description") or "").strip()
                if desc:
                    rows.append(f"{row.get('revision', '')} {desc}".strip())
        if rows:
            parts.append("Revision history:\n" + "\n".join(rows))

    other = [t for t in (ts.get("other_texts") or []) if str(t).strip()]
    if other:
        parts.append("Notes:\n" + "\n".join(str(t) for t in other))

    text = "\n\n".join(parts)
    # The service caps input at 4096 tokens; trimming here keeps the request
    # from being silently truncated at a point we do not control.
    limit = settings.embedding_max_chars
    return text[:limit] if len(text) > limit else text


# ─── Calling the service ─────────────────────────────────────────────────────
# ─── Building the multimodal payload ─────────────────────────────────────────
def build_document_blocks(text: str, image_b64: str | None) -> list[dict] | str:
    """Interleave the text and the sheet image for the embedding service.

    Returns a plain string when there is no image, which is the shape the
    service expects for text-only input.
    """
    if not image_b64:
        return text
    return [
        {"type": "text", "value": text},
        {"type": "image", "format": "base64", "value": image_b64},
    ]


def embed_document(text: str, image_b64: str | None = None) -> list[float]:
    """Embed one document as text, or as text fused with its sheet image."""
    payload = build_document_blocks(text, image_b64)
    return _embed([payload], prompt_name="document")[0]


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embed a batch of document texts. `prompt_name` marks them as documents
    rather than queries, which the model treats asymmetrically."""
    if not texts:
        return []
    return _embed(texts, prompt_name="document")


def embed_query(text: str) -> list[float]:
    """Embed a search string. Kept here so that when search is built, the query
    side already matches how the documents were indexed."""
    return _embed([text], prompt_name="query")[0]


def _embed(inputs: list, prompt_name: str) -> list[list[float]]:
    payload = {
        "input": inputs,
        "model": settings.embedding_model_name,
        "task": "retrieval",
        "prompt_name": prompt_name,
    }
    try:
        with _client() as client:
            response = client.post("/v1/embeddings", json=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        raise EmbeddingError(f"embedding service unreachable: {exc}") from exc

    rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
    vectors = [r["embedding"] for r in rows]
    if len(vectors) != len(inputs):
        raise EmbeddingError(
            f"expected {len(inputs)} vectors, got {len(vectors)}")
    return vectors


def probe_dimension() -> int | None:
    """Ask the service how wide its vectors are.

    The collection is created from this rather than from a constant, so
    swapping the embedding model does not require editing the application.
    """
    try:
        with _client() as client:
            response = client.get("/v1/models")
            response.raise_for_status()
            entries = response.json().get("data") or []
            dim = entries[0].get("dimension") if entries else None
        if dim:
            return int(dim)
    except Exception as exc:
        log.debug("Could not read embedding dimension from /v1/models: %s", exc)

    # The service only learns its own width after the first embedding, so fall
    # back to measuring one.
    try:
        return len(_embed(["dimension probe"], prompt_name="document")[0])
    except Exception as exc:
        log.warning("Could not probe embedding dimension: %s", exc)
        return None
