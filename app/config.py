from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent.parent

if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


DEFAULT_MISTRAL_MODEL = "mistral-large-4"
MISTRAL_MODEL_PRESETS = {
    "large4": DEFAULT_MISTRAL_MODEL,
    "flash": "mistral-5-0-flash",
    "mistral-5-flash": "mistral-5-0-flash",
    "nano": "mistral-5-0-nano",
    "mistral-5-nano": "mistral-5-0-nano",
}


def _resolve_mistral_model(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized:
        return DEFAULT_MISTRAL_MODEL
    return MISTRAL_MODEL_PRESETS.get(normalized, normalized)


class Settings:
    BASE_DIR = BASE_DIR

    APP_NAME: str = "exo"
    SECRET_KEY: str = _env("SECRET_KEY", "dev-secret-change-me")
    DATABASE_URL: str = _env(
        "DATABASE_URL",
        "postgresql://postgres:postgres@localhost:5432/postgres",
    )

    MISTRAL_API_KEY: str = _env("MISTRAL_API_KEY", "")
    MISTRAL_BASE_URL: str = _env(
        "MISTRAL_BASE_URL", "https://api.mistral.ai/v1")
    MISTRAL_MODEL: str = _resolve_mistral_model(
        _env("MISTRAL_MODEL", DEFAULT_MISTRAL_MODEL)
    )
    MISTRAL_MAX_TOKENS: int = int(_env("MISTRAL_MAX_TOKENS", "1500"))

    LANGFUSE_PUBLIC_KEY: str = _env("LANGFUSE_PUBLIC_KEY", "")
    LANGFUSE_SECRET_KEY: str = _env("LANGFUSE_SECRET_KEY", "")
    LANGFUSE_HOST: str = _env("LANGFUSE_HOST", "https://cloud.langfuse.com")
    # Par défaut, les traces Langfuse sont réduites aux métadonnées (pas de contenu,
    # ids hachés) : LANGFUSE_LOG_CONTENT=true journalise le contenu complet et des
    # ids lisibles (login) — réservé au débogage enseignant.
    LANGFUSE_LOG_CONTENT: bool = _env("LANGFUSE_LOG_CONTENT", "false").lower() in ("1", "true", "yes")

    IMAGE_MAX_DIM: int = int(_env("IMAGE_MAX_DIM", "1280"))
    IMAGE_JPEG_QUALITY: int = int(_env("IMAGE_JPEG_QUALITY", "70"))

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.LANGFUSE_PUBLIC_KEY and self.LANGFUSE_SECRET_KEY)

    @property
    def langfuse_log_content(self) -> bool:
        return self.LANGFUSE_LOG_CONTENT


settings = Settings()
