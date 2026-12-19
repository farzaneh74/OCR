from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "naghshekhani",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.pipeline_task", "app.tasks.ingest_task"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,

    # ── Sizing for a ~800k sheet import ──────────────────────────────────────
    # Each task is minutes long and GPU-bound, so a worker that hoards tasks
    # just starves its neighbours. One at a time, acknowledged only on success.
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,

    # A single A0 sheet can take several minutes across OCR + two structuring
    # passes with retries; the limits are generous on purpose.
    task_soft_time_limit=settings.celery_soft_time_limit,
    task_time_limit=settings.celery_time_limit,

    # Results are only used for live progress, so they need not linger.
    result_expires=6 * 3600,
    task_ignore_result=False,

    # Long-running vision workloads leak; recycling keeps RSS flat over a
    # multi-day import.
    worker_max_tasks_per_child=200,

    # Every task is routed explicitly. `sync_vector` used to be missing here and
    # fell through to task_default_queue - i.e. onto the GPU sheet queue. It
    # worked only because both call sites happened to pass queue="graph" by
    # hand; the first dispatch that forgot would have put an embedding call
    # behind minutes of sheet processing, and nothing would have reported it.
    task_routes={
        "pipeline.process_revision": {"queue": "pipeline"},
        "pipeline.sync_graph": {"queue": "graph"},
        "pipeline.sync_vector": {"queue": "graph"},
        "ingest.scan_folder": {"queue": "ingest"},
    },
    task_default_queue="pipeline",
)
