import os
import io
import base64
import tempfile
import torch
import librosa
from PIL import Image
from contextlib import asynccontextmanager
from typing import List, Union, Optional, Dict, Any, Tuple
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from transformers import AutoModel, AutoProcessor, WhisperFeatureExtractor

# --- Global Variables for Model ---
device = "cuda" if torch.cuda.is_available() else "cpu"
REPO = "jinaai/jina-embeddings-v5-omni-small-retrieval"
model = None
proc = None
whisper_extractor = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global model, proc, whisper_extractor
    print(f"Loading {REPO} on {device}...")
    model = AutoModel.from_pretrained(REPO).eval().to(device)
    proc = AutoProcessor.from_pretrained(REPO)
    whisper_extractor = WhisperFeatureExtractor(feature_size=128)
    print("Model loaded successfully!")
    yield
    print("Shutting down...")

app = FastAPI(title="Jina Omni-Embeddings (Interleaved Multimodal)", lifespan=lifespan)

# --- OpenAI-like Flexible Pydantic Schemas ---
class EmbeddingRequest(BaseModel):
    # Input can be a plain string, list of strings, a single multimodal array, or a batch of multimodal arrays
    input: Union[str, List[str], List[Dict[str, Any]], List[List[Dict[str, Any]]]] 
    model: str = Field(default=REPO)
    task: Optional[str] = Field(default="retrieval")
    prompt_name: Optional[str] = Field(default="query") # 'query' or 'document'

class EmbeddingData(BaseModel):
    object: str = "embedding"
    embedding: List[float]
    index: int

class Usage(BaseModel):
    prompt_tokens: int = 0
    total_tokens: int = 0

class EmbeddingResponse(BaseModel):
    object: str = "list"
    data: List[EmbeddingData]
    model: str
    usage: Usage

# --- Helper Function for Base64 Decoding ---
def decode_base64_to_bytes(b64_string: str) -> bytes:
    if "," in b64_string:
        b64_string = b64_string.split(",")[1]
    return base64.b64decode(b64_string)

# --- Core Multimodal Fusion Processing Logic ---
def process_single_input(item: Union[str, List[Dict[str, Any]]], task: str, prompt_name: str) -> Tuple[List[float], int]:
    global model, proc, whisper_extractor, device

    prefix = "Query: " if prompt_name == "query" else "Document: "

    # Case 1: Input is a standard plain text string
    if isinstance(item, str):
        full_text = prefix + item
        with torch.no_grad():
            inputs = proc(text=full_text, return_tensors="pt").to(device)
            token_count = inputs["input_ids"].shape[-1]
            vec = model.embed(**inputs)
            return vec[0].tolist(), token_count

    # Case 2: Input is an interleaved multimodal structure (array of blocks)
    if isinstance(item, list):
        text_content = ""
        image_obj = None
        video_path = None
        audio_path = None
        
        # Variables to track temporary files for secure disk cleanup
        temp_video_file = None
        temp_audio_file = None

        try:
            # 1. Extract content from the interleaved blocks
            for block in item:
                b_type = block.get("type")
                # Dynamically retrieve value from potential naming conventions
                b_val = block.get("value") or block.get("text") or block.get("base64") or block.get("path")
                b_fmt = block.get("format")

                if b_type == "text":
                    text_content += (b_val or "")
                    
                elif b_type == "image":
                    if b_fmt == "base64" or (b_val and (b_val.startswith("data:") or len(b_val) > 500)):
                        img_bytes = decode_base64_to_bytes(b_val)
                        image_obj = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                    else:
                        image_obj = Image.open(b_val).convert("RGB")
                        
                elif b_type == "video":
                    if b_fmt == "base64" or (b_val and len(b_val) > 500):
                        video_bytes = decode_base64_to_bytes(b_val)
                        temp_video_file = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
                        temp_video_file.write(video_bytes)
                        temp_video_file.close()
                        video_path = temp_video_file.name
                    else:
                        video_path = b_val
                        
                elif b_type == "audio":
                    if b_fmt == "base64" or (b_val and len(b_val) > 500):
                        audio_bytes = decode_base64_to_bytes(b_val)
                        temp_audio_file = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
                        temp_audio_file.write(audio_bytes)
                        temp_audio_file.close()
                        audio_path = temp_audio_file.name
                    else:
                        audio_path = b_val

            # 2. Multimodal Fusion and Tokenization
            with torch.no_grad():
                # Process: Text + Image Fusion
                if image_obj:
                    full_text = f"{prefix}{text_content}\n<|vision_start|><|image_pad|><|vision_end|>"
                    inputs = proc(images=image_obj, text=full_text, return_tensors="pt", max_length=4096).to(device)
                    token_count = inputs["input_ids"].shape[-1]
                    vec = model.embed(**inputs)
                    return vec[0].tolist(), token_count

                # Process: Text + Video Fusion
                elif video_path:
                    full_text = f"{prefix}{text_content}\n<|vision_start|><|video_pad|><|vision_end|>"
                    inputs = proc(videos=video_path, text=full_text, return_tensors="pt", max_length=4096).to(device)
                    token_count = inputs["input_ids"].shape[-1]
                    vec = model.embed(**inputs)
                    return vec[0].tolist(), token_count

                # Process: Text + Audio Fusion
                elif audio_path:
                    audio, _ = librosa.load(audio_path, sr=16000)
                    feat = whisper_extractor(audio, sampling_rate=16000, return_tensors="pt")["input_features"]
                    cfg = model.config
                    n = feat.shape[-1] // 4
                    audio_ids = torch.tensor([[cfg.audio_start_token_id, *[cfg.audio_token_id]*n, cfg.audio_end_token_id]]).to(device)
                    
                    # Tokenize text segment independently
                    full_text = prefix + text_content
                    text_inputs = proc(text=full_text, return_tensors="pt").to(device)
                    text_ids = text_inputs["input_ids"]
                    
                    # Concatenate text tokens and audio token sequences
                    combined_ids = torch.cat([text_ids, audio_ids], dim=-1)
                    combined_mask = torch.ones_like(combined_ids).to(device)
                    token_count = combined_ids.shape[-1]
                    
                    vec = model.embed(
                        input_ids=combined_ids,
                        attention_mask=combined_mask,
                        input_features=feat.to(device, dtype=next(model.parameters()).dtype),
                    )
                    return vec[0].tolist(), token_count

                # Fallback: Array contains only text blocks
                else:
                    full_text = prefix + text_content
                    inputs = proc(text=full_text, return_tensors="pt").to(device)
                    token_count = inputs["input_ids"].shape[-1]
                    vec = model.embed(**inputs)
                    return vec[0].tolist(), token_count

        finally:
            # 3. Clean up temporary files to avoid storage leakage
            if temp_video_file and os.path.exists(temp_video_file.name):
                os.unlink(temp_video_file.name)
            if temp_audio_file and os.path.exists(temp_audio_file.name):
                os.unlink(temp_audio_file.name)

    raise ValueError("Invalid input format.")

# --- API Endpoint ---
@app.post("/v1/embeddings", response_model=EmbeddingResponse)
async def create_embedding(request: EmbeddingRequest):
    try:
        raw_input = request.input
        inputs = []
        
        # Normalize input structures to ensure compatibility with single or batch requests
        if isinstance(raw_input, str):
            inputs = [raw_input]
        elif isinstance(raw_input, list):
            if len(raw_input) == 0:
                inputs = []
            elif isinstance(raw_input[0], (str, list)):
                inputs = raw_input
            elif isinstance(raw_input[0], dict):
                # Wrap single multimodal block list into an outer list to treat as batch size 1
                inputs = [raw_input]
        
        response_data = []
        total_tokens = 0
        
        for index, item in enumerate(inputs):
            embedding_vector, token_count = process_single_input(item, request.task, request.prompt_name)
            total_tokens += token_count
            
            response_data.append(
                EmbeddingData(
                    index=index,
                    embedding=embedding_vector
                )
            )
            
        return EmbeddingResponse(
            data=response_data,
            model=request.model,
            usage=Usage(
                prompt_tokens=total_tokens, 
                total_tokens=total_tokens
            )
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# --- Health Endpoint ---
# The compose healthcheck gates the workers on this, and the status page polls
# it; 503 until the weights are loaded so neither sees the container as up early.
@app.get("/health")
async def health():
    if model is None:
        raise HTTPException(status_code=503, detail="model still loading")
    return {"status": "ok", "model": REPO, "device": device}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000)
