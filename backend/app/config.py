"""Runtime configuration. Every value can be overridden with an environment variable.

Nothing secret has a default: LLM keys and the demo password come only from the
environment (see .env.example).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "./data")).resolve())
    # Input limits (documented in README / LLD).
    max_file_bytes: int = field(default_factory=lambda: _int("MAX_FILE_MB", 25) * 1024 * 1024)
    max_pdfs_per_workspace: int = field(default_factory=lambda: _int("MAX_PDFS_PER_WORKSPACE", 50))
    max_images_per_workspace: int = field(default_factory=lambda: _int("MAX_IMAGES_PER_WORKSPACE", 100))
    max_files_per_batch: int = field(default_factory=lambda: _int("MAX_FILES_PER_BATCH", 20))
    max_pdf_pages: int = field(default_factory=lambda: _int("MAX_PDF_PAGES", 60))
    max_image_pixels: int = field(default_factory=lambda: _int("MAX_IMAGE_MEGAPIXELS", 40) * 1_000_000)
    # Rendering / OCR.
    render_dpi: int = field(default_factory=lambda: _int("RENDER_DPI", 150))
    ocr_dpi: int = field(default_factory=lambda: _int("OCR_DPI", 200))
    ocr_page_timeout_s: int = field(default_factory=lambda: _int("OCR_PAGE_TIMEOUT_S", 90))
    secondary_ocr: bool = field(default_factory=lambda: _bool("SECONDARY_OCR", True))
    # Jobs.
    worker_concurrency: int = field(default_factory=lambda: _int("WORKER_CONCURRENCY", 2))
    per_firm_concurrency: int = field(default_factory=lambda: _int("PER_FIRM_CONCURRENCY", 1))
    job_max_attempts: int = field(default_factory=lambda: _int("JOB_MAX_ATTEMPTS", 3))
    job_lease_s: int = field(default_factory=lambda: _int("JOB_LEASE_S", 300))
    retry_base_delay_s: float = field(default_factory=lambda: float(os.environ.get("RETRY_BASE_DELAY_S", "3")))
    embedded_worker: bool = field(default_factory=lambda: _bool("EMBEDDED_WORKER", False))
    demo_faults: bool = field(default_factory=lambda: _bool("DEMO_FAULTS", True))
    # Auth.
    # Self-serve sign-up stays open; these only stop scripted abuse of a public deployment.
    signup_per_ip_per_hour: int = field(default_factory=lambda: _int("SIGNUP_PER_IP_PER_HOUR", 5))
    max_workspaces_per_firm: int = field(default_factory=lambda: _int("MAX_WORKSPACES_PER_FIRM", 25))
    session_ttl_s: int = field(default_factory=lambda: _int("SESSION_TTL_HOURS", 12) * 3600)
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", False))
    # Query cache.
    cache_ttl_s: int = field(default_factory=lambda: _int("CACHE_TTL_S", 900))
    cache_max_entries_per_workspace: int = field(default_factory=lambda: _int("CACHE_MAX_PER_WORKSPACE", 200))
    # Optional LLM answer synthesis (off unless a key is configured).
    llm_provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "none"))  # none|anthropic|openai_compat
    llm_model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", ""))
    llm_base_url: str = field(default_factory=lambda: os.environ.get("LLM_BASE_URL", ""))
    llm_api_key: str = field(default_factory=lambda: os.environ.get("LLM_API_KEY", ""), repr=False)
    llm_timeout_s: int = field(default_factory=lambda: _int("LLM_TIMEOUT_S", 25))
    # Demo seeding.
    seed_demo: bool = field(default_factory=lambda: _bool("SEED_DEMO", False))
    demo_password: str = field(default_factory=lambda: os.environ.get("DEMO_PASSWORD", ""), repr=False)
    fixtures_dir: Path = field(default_factory=lambda: Path(os.environ.get("FIXTURES_DIR", "./fixtures")).resolve())

    @property
    def db_path(self) -> Path:
        return self.data_dir / "practice_desk.sqlite3"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def render_dir(self) -> Path:
        return self.data_dir / "renders"


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """Used by tests after changing environment variables."""
    global _settings
    _settings = None
