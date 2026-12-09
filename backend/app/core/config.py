from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="APP_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    name: str = "Enterprise Agent Platform"
    env: str = "dev"
    debug: bool = True
    api_prefix: str = "/api/v1"

    secret_key: str = "dev-secret-change-me-in-production"
    access_token_ttl_minutes: int = 720
    refresh_token_ttl_days: int = 14

    database_url: str = "sqlite+aiosqlite:///./data/platform.db"
    auto_create_tables: bool = True
    sql_echo: bool = False

    storage_backend: str = "local"
    storage_dir: str = "./data/files"
    max_upload_mb: int = 50

    # Generated artifacts (create_artifact). Content is validated JSON rendered
    # by platform-owned generators; no model code is ever executed.
    artifact_max_mb: int = 25
    artifact_generation_timeout_seconds: int = 45
    # Embed a local CJK font for PDF output. Empty means search common system
    # paths, then fall back to ReportLab's built-in STSong-Light CID font.
    artifact_pdf_font_path: str = ""

    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
    ]

    # Outbound egress for the platform_http_request tool. Empty means disabled.
    # Exact host names, or a leading-dot suffix such as ".example.com".
    http_tool_allowed_hosts: Annotated[list[str], NoDecode] = []
    http_tool_max_response_kb: int = 256

    # SearXNG-compatible JSON endpoint for platform_web_search. Empty disables it.
    search_url: str = ""
    search_api_key: str = ""
    search_timeout_seconds: int = 20
    search_max_results: int = 5

    # Public web page reader. Empty allowlist means public hosts are allowed;
    # private/loopback/link-local targets are always blocked.
    web_fetch_allowed_hosts: Annotated[list[str], NoDecode] = []
    web_fetch_timeout_seconds: int = 20
    web_fetch_max_kb: int = 512
    web_fetch_max_chars: int = 12000
    # Fake-IP ranges used by transparent proxies (198.18.0.0/15) are not
    # routable on the public internet; allow them when the host uses such a proxy.
    web_fetch_allow_benchmark_ips: bool = True

    # Headless Chromium automation for platform_browser. High risk: the policy
    # layer requires approval. Requires Chromium and a matching chromedriver.
    browser_enabled: bool = True
    browser_timeout_seconds: int = 30
    browser_max_text_chars: int = 12000

    # Native image input for vision-capable models. Images are read from the
    # execution workspace (same ACL as tools) and sent as bounded data URIs;
    # OCR remains the fallback when the model does not declare vision support.
    vision_enabled: bool = True
    vision_max_images: int = 4
    vision_image_max_mb: int = 8
    # OpenCode-style inline media budget: trim oldest images when total bytes
    # cross the trigger, down to the target.
    vision_total_trigger_mb: int = 25
    vision_total_target_mb: int = 15

    # Scanned-PDF OCR. Requires pdftoppm/tesseract and the configured language
    # data (install chi_sim for Chinese).
    ocr_enabled: bool = True
    ocr_languages: str = "chi_sim"
    ocr_max_pages: int = 20
    ocr_dpi: int = 300

    bootstrap_admin_username: str | None = None
    bootstrap_admin_password: str | None = None
    bootstrap_token: str | None = None

    default_embedding_dim: int = 384
    rag_top_k: int = 5
    rag_chunk_size: int = 900
    rag_chunk_overlap: int = 120
    embedding_provider: str = "hash"
    embedding_model: str = "hash-384"
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    # Request shaping for the OpenAI-compatible embedding provider. One logical
    # embed() call is split into ``embedding_batch_size`` inputs per request;
    # ``embedding_max_concurrency`` bounds concurrent HTTP requests.
    embedding_timeout_seconds: float = 30.0
    embedding_batch_size: int = 32
    embedding_max_input_chars: int = 8000
    embedding_max_retries: int = 2
    embedding_retry_backoff_seconds: float = 0.5
    embedding_max_concurrency: int = 4
    # Reject responses whose vector length differs from default_embedding_dim
    # instead of silently mutating the provider dimension (mixed vector spaces
    # are never queryable together).
    embedding_enforce_dimension: bool = True
    # The deterministic hash provider is a dev/test fallback only. Production
    # deployments must point at a semantic embedding model; set this true only
    # for an explicit, temporary offline deployment.
    embedding_allow_hash_in_production: bool = False

    # Qdrant vector index. Empty qdrant_url disables the vector path and leaves
    # authorized keyword retrieval active. Collections are addressed through
    # aliases; physical collections are generation-scoped.
    qdrant_url: str = ""
    qdrant_api_key: str | None = None
    # official = qdrant-client adapter (default); rest = httpx fallback.
    qdrant_client_mode: str = "official"
    qdrant_timeout_seconds: float = 10.0
    qdrant_prefer_grpc: bool = False
    qdrant_knowledge_collection: str = "knowledge_chunks_v1"
    qdrant_memory_collection: str = "user_memories_v1"
    qdrant_batch_size: int = 64
    qdrant_max_retries: int = 2
    qdrant_retry_backoff_seconds: float = 0.5

    # Unified retrieval. Vector and keyword candidates are fused with
    # reciprocal-rank fusion (RRF); ``retrieval_rrf_k`` is the RRF constant.
    retrieval_vector_enabled: bool = True
    retrieval_rrf_k: int = 60
    retrieval_vector_candidates: int = 20
    retrieval_keyword_candidates: int = 20
    retrieval_memory_candidates: int = 20
    retrieval_memory_top_k: int = 8
    retrieval_write_candidates: int = 10
    retrieval_keyword_scan_limit: int = 5000
    retrieval_metrics_enabled: bool = True
    retrieval_metrics_retention_days: int = 30
    # Retrieval pins the SQL-committed generation and fails closed when the
    # Qdrant alias does not point at that physical collection. Alias lookups are
    # cached for this many seconds per logical collection.
    retrieval_alias_check_seconds: int = 30
    # POST /admin/retrieval/generations/{id}/rebuild?wait=true upper bound.
    retrieval_rebuild_wait_seconds: int = 300
    # Keep serving authorized keyword hits when the vector store or embedding
    # provider fails. Set false to surface an explicit empty/degraded result.
    retrieval_keyword_fallback: bool = True
    knowledge_search_mode: str = "hybrid"
    knowledge_top_k: int = 5
    knowledge_relevance_threshold: float = 0.12
    knowledge_vector_weight: float = 0.7
    knowledge_keyword_weight: float = 0.3
    knowledge_adjacent_merge: bool = True
    knowledge_max_evidence_tokens: int = 3000
    knowledge_rerank: bool = False
    embedding_index_version: str = "1"
    knowledge_max_pages: int = 500
    knowledge_max_chunks: int = 5000
    knowledge_context_chars: int = 6000
    # Unified skill repository. ``skill_root`` is the only managed root; the
    # legacy ``skill_scan_root`` is accepted as a fallback/legacy import source.
    skill_root: str = ""
    skill_scan_root: str = ""
    skill_builtin_dir: str = ""
    skill_legacy_scan_roots: Annotated[list[str], NoDecode] = []
    skill_auto_seed: bool = True
    skill_auto_migrate: bool = True
    skill_migration_backup: bool = True
    skill_package_max_mb: int = 20
    skill_max_files: int = 2000
    skill_front_matter_max_kb: int = 64
    skill_job_ttl_seconds: int = 3600
    skill_max_loaded: int = 4
    skill_context_char_budget: int = 12000
    skill_reference_max_kb: int = 512
    skill_allow_local_install: bool = True
    skill_allowed_source_hosts: Annotated[list[str], NoDecode] = [
        "github.com",
        "codeload.github.com",
        "api.github.com",
    ]
    skill_download_timeout_seconds: int = 30
    mcp_call_timeout_seconds: int = 60
    rate_limit_enabled: bool = True
    rate_limit_login_per_minute: int = 100
    rate_limit_execution_per_minute: int = 30
    rate_limit_upload_per_minute: int = 20
    user_storage_quota_mb: int = 200
    audit_log_enabled: bool = True

    execution_max_iterations: int = 12
    execution_timeout_seconds: int = 600
    # Single-process scheduler limits.  Per-agent limits come from the agent
    # record; these defaults apply before an agent has been scheduled.
    execution_global_max_concurrency: int = 8
    execution_user_max_concurrency: int = 2
    execution_agent_default_max_concurrency: int = 4
    execution_agent_default_queue_size: int = 20
    execution_queue_timeout_seconds: int = 1800
    execution_metrics_window_minutes: int = 60
    # Optional fixed resource guard per execution. 0 disables it; normal runs
    # are bounded by context compaction and max_iterations instead.
    execution_token_budget: int = 0
    # On-demand knowledge retrieval during the Agent loop. ``extra_calls`` is
    # the number of supplemental searches after the initial one; 0 disables
    # them. ``extra_total_seconds``/``single_timeout_seconds`` of 0 mean no
    # time limit (the per-call timeout is still bounded by the model run).
    retrieval_extra_calls: int = 3
    retrieval_extra_total_seconds: float = 15.0
    retrieval_single_timeout_seconds: float = 10.0
    # Token cap for chunks handed to the prompt from one retrieval result;
    # 0 disables the cap (ContextEngine soft limits still apply).
    retrieval_candidate_max_tokens: int = 3000
    # Upper bound on concurrently running tool calls in one batch.
    tool_max_parallel: int = 8
    # Char-based proxy for the model context budget. Older tool results are
    # compacted (summarized deterministically) once the transcript exceeds it.
    context_char_budget: int = 60_000
    context_keep_recent_messages: int = 6
    # Per-resource cap for workspace reads (bytes); protects the runner.
    environment_max_resource_bytes: int = 10 * 1024 * 1024
    # Docker-backed code sandbox for platform_run_code. Code never runs on the host.
    sandbox_enabled: bool = True
    sandbox_image: str = "python:3.12-slim"
    sandbox_node_image: str = ""
    sandbox_timeout_seconds: int = 10
    sandbox_max_output_chars: int = 20_000
    sandbox_memory_mb: int = 512
    sandbox_cpus: float = 1.0

    tool_default_timeout_seconds: int = 60
    tool_secret_env_prefix: str = "TOOL_SECRET_"
    worker_inline: bool = True
    sse_keepalive_seconds: int = 15

    telemetry_sink: str = "database"

    # Optional OpenAI-compatible endpoint used by the demo/seed provider.
    llm_base_url: str = "http://127.0.0.1:8000/v1"
    # Host directories exposed to the server-side workspace picker. In Docker
    # these correspond to bind mounts; native dev can set APP_WORKSPACE_ROOTS=$HOME.
    workspace_roots: Annotated[list[str], NoDecode] = []

    llm_api_key: str = "not-needed"
    llm_model: str = "local-model"

    @field_validator(
        "cors_origins",
        "http_tool_allowed_hosts",
        "workspace_roots",
        "skill_legacy_scan_roots",
        "skill_allowed_source_hosts",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Settings:
        if self.env in {"dev", "test"}:
            return self
        insecure_secrets = {
            "",
            "dev-secret-change-me",
            "dev-secret-change-me-in-production",
            "change-me-in-production",
        }
        if self.secret_key in insecure_secrets or len(self.secret_key) < 32:
            raise ValueError(
                "APP_SECRET_KEY must be a random value of at least 32 characters outside dev"
            )
        if self.bootstrap_admin_password in {"admin-pass-123", "change-me"}:
            raise ValueError("APP_BOOTSTRAP_ADMIN_PASSWORD must not use a default value")
        provider = (self.embedding_provider or "").strip().lower()
        if provider in {"hash", "local", "deterministic"} and not (
            self.embedding_allow_hash_in_production
        ):
            raise ValueError(
                "APP_EMBEDDING_PROVIDER=hash is a dev/test fallback and is disabled "
                "outside dev/test; configure a semantic embedding endpoint or set "
                "APP_EMBEDDING_ALLOW_HASH_IN_PRODUCTION=true explicitly"
            )
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def fernet_key(self) -> bytes:
        import base64
        import hashlib

        digest = hashlib.sha256(self.secret_key.encode()).digest()
        return base64.urlsafe_b64encode(digest)


@lru_cache
def get_settings() -> Settings:
    return Settings()
