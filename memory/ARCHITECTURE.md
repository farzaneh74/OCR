# Architecture

React calls FastAPI. Redis routes ingest, pipeline and graph jobs to Celery. SQL Server holds authoritative records, MinIO holds sheets, Neo4j and Qdrant mirror derived data. Test Compose uses simulated models. Production splits detection, OCR and embeddings from structuring across two dual RTX 5090 machines. See backend/README.md and deployment/production_structure/.
