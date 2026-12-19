FROM nvidia/cuda:13.2.1-base-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV HF_HOME=/app/hf_cache

RUN apt-get update && apt-get install -y \
    python3 \
    python3-pip \
    ffmpeg \
    libsndfile1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY . /app/

RUN pip3 install --no-cache-dir -r requirements.txt

RUN python3 -c "\
from transformers import AutoModel, AutoProcessor; \
REPO = 'jinaai/jina-embeddings-v5-omni-small-retrieval'; \
print('Downloading model to Docker image...'); \
AutoModel.from_pretrained(REPO, trust_remote_code=True); \
AutoProcessor.from_pretrained(REPO, trust_remote_code=True); \
print('Model downloaded successfully!')"

EXPOSE 8000

CMD ["sh", "-c", "printf 'y\ny\ny\ny\ny\ny\ny\ny\ny\ny\ny\ny\n' | python3 server.py"]
