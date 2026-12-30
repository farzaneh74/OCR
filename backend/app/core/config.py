"""Application settings.

Every tunable from pipeline_v3.ipynb is exposed here so the notebook values stay
the defaults and can be overridden per-environment without touching the code.

This deployment is fully air-gapped and internal: there are deliberately NO
upload size limits, NO request rate limits and NO per-batch caps anywhere in the
stack. Anything that would throttle a ~800k document bulk ingest is a bug.
"""
from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Settings such as model_health_timeout_seconds start with "model_",
        # which pydantic reserves by default and warns about on every start.
        protected_namespaces=("settings_",),
    )

    # ── App ──────────────────────────────────────────────────────────────────
    app_env: str = "development"
    app_version: str = "1.1.1"
    secret_key: str = "change-me-in-production"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 7

    # Comma-separated list of origins allowed to call the API from a browser.
    # "*" is only honoured outside production — see the validator below, and
    # note that "*" together with credentials is invalid per the CORS spec.
    cors_allowed_origins: str = "*"

    # Where the panel's days begin and end: the workbench's trend counts a sheet
    # on the day it happened for the people reading it, not on the UTC day. In
    # minutes east of UTC; Iran Standard Time (+03:30) keeps no daylight saving
    # since 2022, so a fixed offset is exact.
    display_utc_offset_minutes: int = 210

    # ── First-run bootstrap ──────────────────────────────────────────────────
    # The API used to seed `admin` / `admin123` whenever the users table was
    # empty — on every startup, so deleting all users silently recreated a
    # well-known superadmin. Now nothing is seeded unless a password is
    # supplied here. An empty users table with no password set is a hard startup
    # failure in EVERY environment, not only production: the alternative is an
    # archive whose first account has a password that is in a git history.
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str = ""

    # ── SQL Server: the archive's database ───────────────────────────────────
    mssql_host: str = "localhost"
    mssql_port: int = 1433
    mssql_database: str = "naghshekhani"
    mssql_user: str = "sa"
    mssql_password: str = ""
    # The ODBC driver installed in the image (backend/docker/odbc).
    mssql_driver: str = "ODBC Driver 18 for SQL Server"
    # Driver 18 encrypts by default. "yes" encrypts, "no" does not, "strict"
    # is TDS 8 (SQL Server 2022). TrustServerCertificate accepts the server's
    # own self-signed certificate, which is what an internal SQL Server has;
    # set it to "no" once the server has a certificate your CA signed.
    mssql_encrypt: str = "yes"
    mssql_trust_server_certificate: str = "yes"
    # PER PROCESS: every API worker and every Celery child builds its own pool.
    # The old PG_POOL_SIZE / PG_MAX_OVERFLOW are still read when these are unset.
    db_pool_size: int = Field(20, validation_alias=AliasChoices("DB_POOL_SIZE", "PG_POOL_SIZE"))
    db_max_overflow: int = Field(40, validation_alias=AliasChoices("DB_MAX_OVERFLOW", "PG_MAX_OVERFLOW"))
    # A full SQLAlchemy URL wins over the MSSQL_* parts when set (tests, tools).
    database_url_override: str = Field("", validation_alias=AliasChoices("DATABASE_URL"))

    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return self.database_url_override
        return self.mssql_url(self.mssql_database)

    def mssql_url(self, database: str) -> str:
        """The SQL Server URL for `database` (the app's, or `master` to create
        it). URL.create escapes a password with @, : or / in it."""
        return URL.create(
            "mssql+pyodbc", username=self.mssql_user, password=self.mssql_password,
            host=self.mssql_host, port=self.mssql_port, database=database,
            query={
                "driver": self.mssql_driver,
                "Encrypt": self.mssql_encrypt,
                "TrustServerCertificate": self.mssql_trust_server_certificate,
                # Strings over 4000 characters (a sheet's OCR text as JSON) are
                # sent as NVARCHAR(max), not the deprecated NTEXT.
                "LongAsMax": "Yes",
            },
        ).render_as_string(hide_password=False)

    # ── PostgreSQL: the OLD database, read only by `manage.py copy-from-postgres`
    # to move existing data into SQL Server once. Nothing else connects to it.
    pg_host: str = "postgres"
    pg_port: int = 5432
    pg_dbname: str = "naghshekhani"
    pg_user: str = "admin"
    pg_password: str = "admin"

    @property
    def postgres_url(self) -> str:
        return URL.create(
            "postgresql+psycopg2", username=self.pg_user, password=self.pg_password,
            host=self.pg_host, port=self.pg_port, database=self.pg_dbname,
        ).render_as_string(hide_password=False)

    # ── Redis / Celery ───────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"
    # These have to outlast the struct schedule, which now lengthens per attempt
    # (240s, 480s, 1440s by default = 2160s for one stage, and a sheet runs
    # several). A sheet killed by the time limit is redelivered rather than
    # judged, so a limit that is too short reads as the pipeline looping —
    # which is precisely the fault `processing_attempts` was added to bound.
    celery_soft_time_limit: int = 7200
    celery_time_limit: int = 7500

    # How many times a sheet may be attempted while the model servers keep
    # coming back unreachable, before it is set aside as `failed`.
    #
    # This branch used to retry 999_999 times, which is not a policy, it is an
    # absence of one: a sheet that raises ModelServerUnavailable on every
    # attempt looped for the life of the deployment, re-entering the queue every
    # two minutes and never appearing in any worklist a human reads. Waiting out
    # a real outage is right; waiting forever is not.
    #
    # Raise it if your model servers are slow to come back — vLLM's own health
    # check allows a 600 s start_period, so a restart during an import can
    # outlast the default window and push good sheets into the rejected queue.
    # They are recoverable from there with the retry endpoint.
    pipeline_outage_max_attempts: int = 3
    # Base backoff; each attempt doubles it, capped at 10 minutes.
    pipeline_outage_retry_seconds: int = 120

    # ── MinIO ────────────────────────────────────────────────────────────────
    # MinIO is reachable only from the API and the workers. It is never exposed
    # to the browser, so there is no "public" endpoint to configure.
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_bucket: str = "naghshekhani"
    minio_secure: bool = False

    # ── Neo4j (knowledge graph — worker-side only, never exposed in the UI) ──
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "admin1234"
    graph_enabled: bool = True

    # ── Embedding service (standalone container, OpenAI-compatible) ─────────
    # The model is never imported here; the backend only makes HTTP calls.
    embedding_base_url: str = "http://embedding:8000"
    embedding_model_name: str = "jinaai/jina-embeddings-v5-omni-small-retrieval"
    embedding_timeout_seconds: int = 120
    embedding_max_chars: int = 12_000
    # Fuse the sheet image into the vector. These are drawings — two sheets can
    # carry near-identical text and show entirely different things.
    embedding_use_image: bool = True
    # The scan is downscaled to this long edge before being sent. A 32 MP A0
    # sheet base64-encoded is tens of megabytes; the vision encoder does not
    # use anything like that resolution.
    embedding_image_max_edge: int = 1024

    # ── Detector service (standalone container) ──────────────────────────────
    # YOLO region detection. Like the embedding model it runs in its own
    # container; the application posts a sheet and reads back boxes, and imports
    # neither torch nor ultralytics. The weights path is the service's own
    # setting (DETECTOR_MODEL_PATH), not the application's.
    detector_base_url: str = "http://detector:8000"
    # Generous, and deliberately so: a full-resolution A0 sheet is a large
    # request body, and the detector may be sharing its GPU with the OCR and
    # structuring servers.
    detector_timeout_seconds: int = 120

    # ── Qdrant (vector store) ────────────────────────────────────────────────
    # Written from the moment documents arrive so the archive is already indexed
    # when search is switched on. Nothing reads from it yet.
    qdrant_url: str = "http://qdrant:6333"
    qdrant_collection: str = "documents"
    qdrant_timeout_seconds: int = 30
    vectors_enabled: bool = True
    # Deferred indexing during the bulk import; raised by `manage.py finalize-vectors`.
    qdrant_indexing_threshold: int = 0

    # ── Service health ───────────────────────────────────────────────────────
    # The API checks every service the archive depends on - the four models,
    # PostgreSQL, Redis, Neo4j, Qdrant - once per interval, and keeps the
    # results for the status page's current state and uptime history.
    service_checks_enabled: bool = True
    service_check_interval_seconds: int = 60
    service_check_timeout_seconds: int = 5
    service_history_days: int = 30
    # The panel as the API reaches it: through nginx, the way users reach it.
    frontend_url: str = "http://nginx:80"

    # ── Monitoring (پایش) ────────────────────────────────────────────────────
    # The servers', GPUs', containers' and models' own metrics come from a
    # Prometheus that scrapes node exporter, DCGM exporter, cAdvisor and the
    # model servers' /metrics. Empty: the monitoring pages show what the API
    # knows by itself (health checks, the run history) and say Prometheus is
    # not configured.
    prometheus_url: str = ""
    prometheus_timeout_seconds: int = 10
    # Which servers to show, as JSON:
    #   [{"name": "gpu-01", "address": "10.20.0.31", "role": "VLM · OCR (vLLM)"}]
    # Empty: every host node exporter reports (`node_uname_info`).
    monitoring_servers: str = ""
    # Which model servers to read vLLM metrics from, as JSON:
    #   [{"key": "ocr_model", "job": "ocr", "host": "gpu-01", "gpu": "GPU1"}]
    # `key` is the model's key on the status page. Empty: the four models, by
    # the Prometheus job names ocr, struct, embedding, detector.
    monitoring_models: str = ""
    # Above these the overview raises a warning.
    monitoring_gpu_temp_warning_c: int = 80
    monitoring_usage_warning_percent: int = 90

    # ── Bulk ingest ──────────────────────────────────────────────────────────
    # Directory scanned by the folder-ingest endpoint. Mount the archive here.
    ingest_root: str = "/data/archive"
    # `.pdf` is accepted like any image: a PDF's first page is rasterised to a
    # PNG and that PNG goes through the pipeline (app/services/pdf.py). The
    # original PDF is kept in storage; the rendered PNG is the display image.
    ingest_extensions: str = ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp,.pdf"

    # Dots-per-inch the first page of a PDF is rasterised at before the pipeline
    # sees it. 300 matches the archive's 300 dpi scans, so a PDF drawing reaches
    # the detector and OCR at the resolution they were calibrated on. Lower it to
    # trade legibility of small print for memory and speed on very large pages.
    pdf_render_dpi: int = 300
    # The picture of a PDF the panel shows, saved in MinIO beside the PDF. Smaller
    # than the one the models read: at 300 dpi in colour an A0 sheet takes tens of
    # MB, many times its PDF, and filled the disk. At this size it is also stored
    # in shades of grey. 0, or pdf_render_dpi and above, keeps full size and colour.
    pdf_display_dpi: int = 150

    # ═════════════════════════════════════════════════════════════════════════
    # PIPELINE — values below are the notebook defaults, verbatim.
    # ═════════════════════════════════════════════════════════════════════════

    # ---- YOLO ----
    # Detection confidence floor, forwarded to the detector service and passed
    # from there straight to ultralytics. Ultralytics' own default is 0.25;
    # 0.01 keeps very nearly every box the detector proposes, so a faint title
    # block on a washed-out scan still surfaces.
    #
    # The cost lands in select_title_block(): extra low-confidence title-block
    # boxes that do not overlap the largest one are read as the detector
    # contradicting itself and the sheet is classified "no_overlap" -> dirty.
    # Watch the rejected count after changing this.
    yolo_conf: float = 0.02

    # ── Issue state ──────────────────────────────────────────────────────────
    # The purpose a sheet was issued for: "AS BUILT", "FOR CONSTRUCTION",
    # "FOR APPROVAL", and so on. Free text, because the wording printed in a
    # title block varies by contractor and era and forcing it into an enum
    # would lose the original.
    #
    # PHASE 1: the archive being loaded is entirely as-built, and the
    # structuring prompt does not ask for this field, so every sheet is stamped
    # with this default. PHASE 2 trains the model to read it off the sheet; at
    # that point set this to "" so an empty answer stays empty instead of being
    # silently overwritten with an assumption.
    default_issue: str = "AS BUILT"
    title_block_label: str = "title_block"

    # ---- OCR: dots.mocr on llama.cpp (OpenAI-compatible) ----
    # Compose service name and its INTERNAL port. The notebook pointed at a
    # hard-coded LAN address, which the worker container cannot reach.
    ocr_base_url: str = "http://llama:8080/v1"
    ocr_api_key: str = "not-needed"
    ocr_model_name: str = "model"

    # ---- Structuring LLM: Arash-LLM on vLLM (OpenAI-compatible) ----
    struct_base_url: str = "http://vllm:8000/v1"
    struct_api_key: str = "not-needed"
    struct_model_name: str = "Arash-LLM"

    disable_thinking: bool = True

    # ---- OCR input budget ----
    ocr_ctx_tokens: int = 32_000
    ocr_reserved_output_tokens: int = 8_000
    ocr_reserved_prompt_tokens: int = 400
    min_safe_scale: float = 0.55

    # ---- Orientation ----
    strip_width_ratio: float = 0.55
    orient_margin: float = 0.05

    # ---- How the title block is read ----
    # "image_only"  the title block is cropped with a generous margin and handed
    #               to the vision model as ONE image, which writes the fields
    #               itself. No OCR pass, no neighbour bands.
    # "ocr_text"    the original chain: OCR the title block and two geometric
    #               neighbour bands, then send that text alongside the crop.
    #
    # image_only is the default. Reading a title block is a layout problem as
    # much as a character problem - which cell a value sits in is most of what
    # identifies it - and handing the model OCR text plus an image asked it to
    # reconcile two views of the same thing, where the text had already lost the
    # layout. It is also three model calls fewer per sheet.
    #
    # ocr_text is kept because it is what the archive was calibrated against,
    # and it is what production actually runs — the default here said
    # image_only while every deployment set ocr_text, so the committed value
    # described nothing. Corrected rather than left as a trap for whoever next
    # reads it to find out what the pipeline does.
    title_block_mode: str = "ocr_text"
    # Padding for the image_only crop, as a fraction of the WHOLE SHEET. The
    # satellite fields - item numbers, issue, notes - sit outside the ruled
    # border, which is what the neighbour bands used to go and fetch; a wide
    # crop reaches them without a second pass.
    title_block_image_pad_ratio: float = 0.15

    # Reference logos shown to the model alongside the contractor list. The
    # directory is the configuration: each file is labelled by its own name, so
    # adding a contractor's mark is copying a file in. Absent directory = no
    # logos = everything works as before.
    contractor_logo_dir: str = "assets/contractor-logos"

    # ---- Title block padding (ocr_text mode) ----
    # Raised 10% over the notebook's values. The detector's box hugs the block's
    # ruled border, and on these sheets the contractor name and the drawing
    # number often sit just outside it. NOT used by image_only, which has its
    # own much wider ratio above - these are calibrated for the OCR chain and
    # must not move.
    title_block_pad_ratio: float = 0.033          # was 0.03
    title_block_pad_sheet_ratio: float = 0.0055  # was 0.005
    title_block_pad_inward: float = 1.0
    title_block_pad_max_sheet: float = 0.30

    # ---- Title block neighbour bands ----
    # `overlap` is how far each band reaches INTO the title block, as a fraction
    # of the sheet. It was 0.02, and that seam was losing item numbers: a table
    # ruled flush against the block's border is too far in for a band cut at the
    # edge, while the block's own OCR reads it as part of the frame. The value
    # is therefore the width of the crack a row can fall down, and it is now
    # wide enough to cover the tables seen doing it.
    #
    # The cost of raising it is duplicate content, not lost content — the same
    # rows appear in both crops — and the title block prompt now tells the model
    # to expect that and report each item once.
    #
    # NOTE: 0.06 is a starting value, not a measured one. It wants calibrating
    # against the sheets where this was seen, with PIPELINE_SAVE_DEBUG=true and
    # a look at 03_band_above.png / 03_band_left.png.
    neighbor_band_depth_ratio: float = 0.12
    neighbor_band_min_ratio: float = 0.02
    neighbor_band_overlap: float = 0.06
    send_neighbor_images: bool = True

    # ---- Text printed sideways ----
    # Item-number tables are often printed rotated by 90 degrees in the narrow
    # strip beside the title block, and the OCR reads text the way it lies. So
    # the bands named here are read a second time, turned each way listed, and
    # a turned reading that finds item-table content is handed to the title
    # block pass (ocr_text mode). Every direction is one more OCR call per
    # sheet; an empty list switches the extra reads off.
    side_strip_rotations: str = "cw,ccw"
    side_strip_bands: str = "left"
    # A text region at least this many times taller than it is wide is read
    # turned as well - a table rotated to fit a narrow strip is exactly that
    # shape. 0 switches it off.
    rotated_text_aspect: float = 2.0

    # ---- Reference refinement ----
    # A second, unconditional pass over the extracted reference list, with the
    # sheet image and the whole table in front of the model. References are
    # read from OCR text one row at a time, which is the worst possible way to
    # resolve them: a table abbreviates a shared prefix precisely because the
    # rows around it spell it out, and the retry loop never fires on a
    # reference that is merely wrong rather than malformed.
    #
    # One extra model call per sheet, which on a bulk import is the largest
    # deliberate cost in the pipeline. The flag exists so a run can be made
    # cheaper without a redeploy, not because the pass is optional in normal
    # operation.
    extraction_refine_enabled: bool = True

    # ---- Detection sanity / "dirty sheet" rules ----
    # A sheet is dirty only when one of its three key fields - drawing number,
    # revision, title - is printed but illegible, or when there is no title block
    # at all. A drawing number that does not follow GS-Y-00 is NOT dirty: it is
    # filed, whole, under the non-standard branch.
    dirty_on_unreadable_title_block: bool = True
    title_block_overlap_min: float = 0.30

    # ---- Error handling / timeouts ----
    # PERF (guide §2.2): two attempts, not three, and timeouts set a little above
    # the slowest *successful* call rather than at the old worst-case ceiling. A
    # content retry (bad JSON, a looped answer) is still worth one more try at a
    # higher temperature; a third attempt with a very long timeout was not.
    ocr_timeout_seconds: int = 90
    struct_timeout_seconds: int = 120
    ocr_temperature_schedule: str = "0.0,0.3"
    struct_temperature_schedule: str = "0.0,0.4"
    # One multiplier per attempt, applied to `struct_timeout_seconds`. A model
    # that timed out at the base is not going to answer in the same time on the
    # retry; the point of trying again is to give it longer. 120s, 240s against
    # the default two-attempt schedule.
    struct_timeout_multipliers: str = "1,2"
    ocr_repetition_threshold: float = 0.25

    # PERF (guide §2.3): a ceiling on the structuring model's answer so a runaway
    # generation cannot run until the timeout. Well above a real BOM/revision
    # answer; it only cuts off a model that will not stop.
    struct_max_output_tokens: int = 8_000
    # PERF (guide §2.3): stream the OCR answer and abort the moment it starts
    # repeating itself, instead of writing all `ocr_reserved_output_tokens` first
    # and rejecting it afterwards. The ratio is checked every this-many new
    # characters once the answer is long enough to judge.
    ocr_stream_enabled: bool = True
    ocr_stream_check_every_chars: int = 400
    ocr_stream_min_chars: int = 600

    # PERF (guide §4.1): OCR every crop of a sheet at once instead of in a `for`
    # loop. The gain needs the OCR server to serve requests in parallel
    # (llama.cpp `--parallel`, guide §1.2); `ocr_parallel` should match it. Set
    # `pipeline_parallel_ocr=false` to fall back to the sequential path.
    pipeline_parallel_ocr: bool = True
    ocr_parallel: int = 8
    # PERF (guide §4.2): start the text-structuring LLM call as soon as the text
    # OCR is ready, overlapping it with the title-block OCR and sideways reads.
    pipeline_overlap_llm: bool = True

    # PERF (guide §2.5): before a sheet's image is loaded, one quick GET to the
    # OCR and LLM servers; if either is down the sheet is requeued without doing
    # any work. This is the per-request timeout for that probe.
    model_health_timeout_seconds: float = 4.0

    # ---- VLM fallback when OCR gives up ----
    # One extra read of the same crop by the structuring VLM, using the OCR
    # model's own prompt. Runs once per crop, never retried, and never for an
    # infrastructure failure (a down OCR server is requeued instead).
    ocr_vlm_fallback_enabled: bool = True
    ocr_vlm_fallback_timeout_seconds: int = 300
    ocr_vlm_fallback_temperature: float = 0.0

    # ---- Debug artefacts ----
    pipeline_verbose: bool = True
    pipeline_save_debug: bool = False        # off by default at 800k scale
    pipeline_debug_dir: str = "/tmp/debug_out"

    # ── Derived helpers ──────────────────────────────────────────────────────
    @property
    def ingest_suffixes(self) -> set[str]:
        """The file suffixes ingest accepts, lower-case, each with its dot.

        `.pdf` is always among them. PDF intake is built into the worker, not
        an optional extra, and deployments whose `.env` predates it carry an
        INGEST_EXTENSIONS line without `.pdf`; that line silently overrode the
        default, so every PDF in the archive picker read «قابل پردازش نیست».
        A value written without the leading dot ("pdf") is accepted too.
        """
        suffixes = {e.strip().lower() for e in self.ingest_extensions.split(",") if e.strip()}
        suffixes = {e if e.startswith(".") else f".{e}" for e in suffixes}
        return suffixes | {".pdf"}

    @staticmethod
    def _floats(raw: str) -> list[float]:
        return [float(v) for v in raw.split(",") if v.strip()]

    @staticmethod
    def _words(raw: str) -> tuple[str, ...]:
        return tuple(v.strip().lower() for v in raw.split(",") if v.strip())

    @property
    def side_strip_rotation_list(self) -> tuple[str, ...]:
        return tuple(v for v in self._words(self.side_strip_rotations) if v in ("cw", "ccw"))

    @property
    def side_strip_band_list(self) -> tuple[str, ...]:
        return self._words(self.side_strip_bands)

    @property
    def ocr_temperatures(self) -> list[float]:
        return self._floats(self.ocr_temperature_schedule)

    @property
    def struct_temperatures(self) -> list[float]:
        return self._floats(self.struct_temperature_schedule)

    @property
    def struct_timeouts(self) -> list[int]:
        """Timeout per attempt, padded to the temperature schedule's length.

        Padded with its own last value rather than falling back to the base
        timeout: a schedule shorter than the temperature list would otherwise
        make the final, longest attempts the *shortest* ones.
        """
        base = self.struct_timeout_seconds
        multipliers = self._floats(self.struct_timeout_multipliers) or [1.0]
        attempts = len(self._floats(self.struct_temperature_schedule)) or 1
        while len(multipliers) < attempts:
            multipliers.append(multipliers[-1])
        return [int(base * m) for m in multipliers[:attempts]]



# Placeholders that have appeared in this repo and in .env.example. A JWT
# signing key that is public knowledge is not a signing key: anyone who has
# seen the repository can mint a superadmin token.
_PLACEHOLDER_SECRETS = {
    "change-me-in-production",
    "change-me-to-a-long-random-string",
    "secret",
    "changeme",
    "",
}


def _validate_production_settings(settings: "Settings") -> None:
    """Refuse to start with development-grade secrets in a real deployment.

    Raised at import time rather than logged: a warning in a container log is
    read once, by nobody, after the incident.
    """
    if settings.app_env == "development":
        return

    problems: list[str] = []
    if settings.secret_key.strip().lower() in _PLACEHOLDER_SECRETS:
        problems.append(
            "SECRET_KEY is unset or still a placeholder. Generate one with: "
            "python -c \"import secrets; print(secrets.token_urlsafe(64))\""
        )
    elif len(settings.secret_key) < 32:
        problems.append("SECRET_KEY must be at least 32 characters.")

    if problems:
        joined = "\n  - ".join(problems)
        raise RuntimeError(
            f"Refusing to start with APP_ENV={settings.app_env}:\n  - {joined}"
        )


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    _validate_production_settings(settings)
    return settings
