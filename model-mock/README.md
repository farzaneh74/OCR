# Model Mock

One small FastAPI app that stands in for all four GPU services of
دستیار هوشمند نقشه‌خوانی, so the whole stack runs with no GPU, no weights and no
network. `MOCK_ROLE` picks which one an instance plays:

| `MOCK_ROLE` | Stands in for | Route |
|---|---|---|
| `detector` | the detector repository | `POST /v1/detect` |
| `ocr` | dots.mocr on llama.cpp | `POST /v1/chat/completions` |
| `struct` | Qwen on vLLM | `POST /v1/chat/completions` |
| `embedding` | the embedding repository | `POST /v1/embeddings` |
| `auto` (default) | all four at once, picking the answer's shape from the request | every route above |

Every answer is canned and deterministic: the same request always gets the same
bytes. `/health` and `/v1/models` say `"mock": true`, so a mock is never mistaken
for a real model. Failure injection for the retry paths: `MOCK_FAIL_MODE`
(`timeout`, `malformed`, `empty`, `http500`, `truncated`, `repetition`),
`MOCK_FAIL_TIMES`, or an `X-Mock-Fail` header on one request. `app.py` documents
the rest.

The deployment repository builds this image for `docker-compose.dev.yml` and
`docker-compose.mock.yml`, and expects this one cloned next to it as `model-mock/`:
https://git.irisaco.com/aig/map-assistant/documentation/deployment

On a network that re-signs TLS, put its CA certificate (`.crt`) in `ca-certs/`
before building.
