# Project Structure Overview: Naghshekhani (دستیار هوشمند نقشه‌خوانی)

## Project Description
An intelligent map/drawing assistant platform for OCR processing and document understanding. Processes technical drawings and maps with AI-powered extraction and analysis. The Persian name translates to "Intelligent Map Reading Assistant."

---

## Directory Structure & Components

### 📁 **Root Level**
```
OCR/
├── backend/              # FastAPI backend application
├── frontend/             # React TypeScript frontend
├── detector/             # YOLO-based detection microservice
├── embedding/            # Jina embeddings microservice  
├── model-mock/           # Mock services for development
├── deployment/           # Docker Compose configuration
├── detector_training_results/  # Training outputs
├── test*.pdf            # Test documents (1-3)
├── warnings.xlsx        # Warning tracking
└── [Documentation files]
```

---

## 🔧 **Backend Architecture**

### Technology Stack
- **Framework**: FastAPI (Python)
- **Database**: PostgreSQL (primary), Neo4j (graph), MinIO (object storage)
- **ORM**: SQLAlchemy with Alembic migrations
- **Files**: 138 Python files

### Core Modules

#### **1. API Layer** (`backend/app/api/v1/`)
**Endpoints** (10 routers):
- `auth.py` - Authentication & tokens
- `documents.py` - Document CRUD operations
- `ingest.py` - Batch document ingestion
- `monitoring.py` - System health & metrics
- `reports.py` - Document analysis reports
- `runs.py` - Processing job tracking
- `system.py` - System configuration
- `tree.py` - Document tree/hierarchy
- `users.py` - User management

#### **2. Data Models** (`backend/app/models/`)
- **User** - User accounts & authentication
- **Document** - Core document records
- **IngestBatch** - Bulk upload batches
- **Revision** - Document version history
- **Run** - Processing execution tracking
- **Report** - Analysis results
- **ServiceCheck** - Health monitoring

#### **3. Business Services** (`backend/app/services/` - 15 services)
| Service | Purpose |
|---------|---------|
| `detection.py` | YOLO detector integration |
| `embeddings.py` | Vector embeddings via Jina |
| `pdf.py` | PDF parsing & extraction |
| `ocr.py` | Optical character recognition |
| `indexing.py` | Search index management |
| `graph.py` | Neo4j graph database ops |
| `storage.py` | MinIO object storage |
| `tree.py` | Document hierarchy logic |
| `edits.py` | Document modifications |
| `warnings.py` | Warning/error tracking |
| `monitoring.py` | Performance monitoring |
| `contractors.py` | External service integration |
| `runs.py` | Job execution management |
| `documents.py` | Document operations |
| `health.py` | Health check orchestration |

#### **4. Database** (`backend/app/db/`)
- SQLAlchemy session management
- Connection pooling

#### **5. Migrations** (`backend/alembic/versions/`)
11+ versioned migrations tracking schema evolution:
- Schema initialization
- Deduplication integrity
- Processing attempts tracking
- Warning reviews
- Revision ranking v2
- Panel redesign
- Source format handling

#### **6. Configuration** (`backend/app/core/`)
- `config.py` - Environment settings (app_env, app_version: 1.1.1)
- `logging.py` - Structured logging
- `middleware.py` - Request ID middleware
- `exceptions.py` - Error handling

#### **7. Task Workers** (`backend/app/tasks/`)
- Async background job processing
- Batch operations

#### **8. Data Schemas** (`backend/app/schemas/`)
- Request/response validation
- Pydantic models

---

## 🎨 **Frontend Architecture**

### Technology Stack
- **Framework**: React 18.3.1 with TypeScript
- **Build Tool**: Vite
- **Styling**: TailwindCSS 4.3.3
- **UI Components**: Radix UI, shadcn, Huge Icons
- **State**: Zustand 5.0.1
- **Routing**: React Router v6
- **Testing**: Vitest
- **Files**: 115+ TypeScript/TSX files

### Component Structure (`frontend/src/components/`)
- **71 component files** including:
  - `AppLayout.tsx` - Main layout wrapper
  - `DrawingViewer.tsx` - Document viewer
  - `EditableTable.tsx` - Inline table editing
  - `HistoryPanel.tsx` - Change tracking
  - `OtherTextBlocks.tsx` - Text extraction UI
  - `controls.tsx` - UI control components
  - `charts.tsx` - Data visualization
  - `drawing-number.tsx` - Drawing ID display

### Key Features
- Drawing/document viewing
- Real-time editing
- History tracking
- Text block management
- Data visualization
- Dark mode support (next-themes)
- Markdown rendering
- File upload (react-dropzone)
- Responsive design

---

## 🤖 **Microservices**

### **1. Detector Service** (`detector/`)
**Purpose**: Title block detection using YOLO

| Component | Details |
|-----------|---------|
| **Model** | YOLO trained checkpoint (best-26s.pt) |
| **API** | OpenAI-shaped `POST /v1/detect` |
| **Config** | `DETECTOR_CONF: 0.01` (confidence threshold) |
| **Hardware** | GPU-accelerated |
| **Health** | `GET /health` returns checkpoint status |

**Docker**: Custom image with torch & ultralytics

### **2. Embedding Service** (`embedding/`)
**Purpose**: Vector embeddings for semantic search

| Component | Details |
|-----------|---------|
| **Model** | `jinaai/jina-embeddings-v5-omni-small-retrieval` |
| **API** | OpenAI-shaped `POST /v1/embeddings` |
| **Hardware** | GPU accelerated |
| **Health** | `GET /health` returns model & device info |
| **Weights** | Downloaded at build time |

**Docker**: Lightweight, no runtime downloads needed

### **3. Model Mock** (`model-mock/`)
- Development-only service mock
- Replaces detector & embedding for local dev
- Avoids GPU/model download overhead

---

## 🚀 **Deployment** (`deployment/`)

### Docker Compose Setup (`docker-compose.yml`)
**Services** (12+ containers):

#### Data Services
- **postgres:16-alpine** - Main database
- **neo4j** - Graph database
- **minio** - Object storage

#### ML Services (GPU-enabled)
- **vLLM** - Qwen 3.6-35B structuring model (~35 GB)
- **llama.cpp** - OCR model
- **detector** - YOLO detection
- **embedding** - Jina embeddings

#### Application Services
- **api** - FastAPI backend (CPU)
- **worker** - Async task processor (CPU)
- **ingest-worker** - Bulk ingestion (CPU)
- **frontend** - React app

#### Support Services
- **redis** - Caching/messaging
- **nginx** - Reverse proxy

### GPU Configuration
- Supports 1, 2, or 4 GPU setups
- Detailed allocation for RTX 5090 dual-GPU target
- Tensor parallelism for large models
- Memory utilization tuning

---

## 📊 **Data Flow**

```
User Upload (PDF)
      ↓
Ingest Worker (batch processing)
      ↓
PDF Service (extract pages)
      ↓
Detector Service (YOLO) → Find title blocks
      ↓
OCR Service (llama.cpp) → Extract text
      ↓
Embedding Service → Vector embeddings
      ↓
Indexing Service → Store in search index
      ↓
Graph Service → Relationships in Neo4j
      ↓
Storage Service → Archive in MinIO
      ↓
Database → Document records + revisions
      ↓
Frontend → Display results
```

---

## 🔐 **Key Features**

### Document Processing
- PDF ingestion (batch & single)
- OCR with llama.cpp
- Title block detection
- Text extraction & normalization

### Analysis & Indexing
- Vector embeddings for semantic search
- Full-text search
- Graph-based relationships
- Warning detection & categorization

### UI/UX
- Real-time document viewing
- Editable extracted fields
- Change history tracking
- Multi-language support (Persian/English)

### Infrastructure
- Air-gapped deployment (no external model downloads)
- Multi-GPU orchestration
- Health monitoring
- Async job processing

---

## 📝 **Configuration**

### Environment Settings
- **App Version**: 1.1.1
- **Database**: PostgreSQL, Neo4j, MinIO
- **API**: RESTful with OpenAI-shaped microservice APIs
- **Auth**: Token-based (60 min expiry, 7 day refresh)

### Build Scripts
- `frontend/package.json` - Vite + TypeScript + tests
- `backend/alembic` - Database versioning
- `deployment/docker-compose.yml` - Full orchestration

---

## 🧪 **Testing**

### Frontend
- Vitest unit tests
- Component testing (DrawingViewer, EditableTable, HistoryPanel, etc.)
- Coverage reporting

### Backend
- pytest framework (inferred from structure)
- Database migration tests
- API integration tests

---

## 📚 **Documentation**

- `README.md` - Project intro
- `PERFORMANCE_OPTIMIZATION_GUIDE.md` - Performance tuning
- `PERFORMANCE_CHANGES.md` - Recent optimizations
- `PERFORMANCE_ADDITIONAL_FINDINGS.md` - Additional improvements
- `PIPELINE_SPEEDUP.md` - Pipeline efficiency
- `Frontend_summary.md` - Frontend architecture
- Embedding & Detector service READMEs

---

## 🔗 **Git Info**

- **Current Branch**: developer
- **Main Branch**: main
- **Status**: `.gitignore` untracked
- **Latest Commit**: "upload project"

---

## 📊 **Project Statistics**

| Metric | Count |
|--------|-------|
| Backend Python files | 138 |
| Frontend TypeScript files | 115+ |
| Frontend components | 71 |
| API endpoints | 10 routers |
| Database migrations | 11+ versions |
| Services | 15 business services |
| Microservices | 2 (detector, embedding) + 1 mock |
| Docker containers | 12+ |
