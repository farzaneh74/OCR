# Model weights

| File | Used by | How it gets here |
|---|---|---|
| `best-26s.pt` | `detector` (title-block detection) | your own trained checkpoint — copy it here |
| `ocr/dotsmocr-1.8b-bf16.gguf` | llama.cpp OCR server | `scripts/download-models.sh ocr` |
| `ocr/mmproj-dotsmocr-bf16.gguf` | llama.cpp OCR server | `scripts/download-models.sh ocr` |
| `vllm/` | vLLM structuring model | `scripts/download-models.sh vllm` |

None of these is baked into an image. `docker-compose.yml` mounts this
directory read-only into `detector`, `ocr/` into `llama` and `vllm/` into
`vllm`, so all of them must be present before `docker compose up`.

The embedding model is not here: it is baked into the `embedding` image during
its own build.
