# Embedding

The embedding service of دستیار هوشمند نقشه‌خوانی: `jinaai/jina-embeddings-v5-omni-small-retrieval`
behind an OpenAI-shaped `POST /v1/embeddings`, on a GPU when there is one. The
backend only ever talks to it over HTTP (`EMBEDDING_BASE_URL`).

| Route | |
|---|---|
| `POST /v1/embeddings` | one vector per input |
| `GET /health` | 503 until the weights are loaded, then the model and the device |

The weights are downloaded while the image builds, so the build needs internet
access and the running container does not.

It runs as the `embedding` service of `docker-compose.yml` in the deployment
repository, which expects this one cloned next to it as `embedding/`:
https://git.irisaco.com/aig/map-assistant/documentation/deployment

The development stacks use the mock in `model-mock` instead and never build this
image.
