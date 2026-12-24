"""Runtime settings, read from environment variables (or a local .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_KEYS = {"", "replace_with_your_own_key"}


@dataclass
class Settings:
    api_key: str = field(default="", repr=False)  # repr=False keeps it out of logs
    model: str = "gemini-flash-latest"
    fallback_model: str = ""  # used only when `model` is overloaded, rate limited or too slow
    data_dir: Path = ROOT / "data"
    timeout_s: float = 40.0
    max_retries: int = 2
    max_context_chars: int = 14_000
    base_url: str | None = None  # optional proxy; the tests point it at a local stub


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    return Settings(
        api_key="" if key in PLACEHOLDER_KEYS else key,
        model=os.getenv("GEMINI_MODEL") or "gemini-flash-latest",
        fallback_model=os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite").strip(),
        data_dir=Path(os.getenv("DATA_DIR") or ROOT / "data"),
        timeout_s=float(os.getenv("GEMINI_TIMEOUT_S") or 40),
        max_retries=int(os.getenv("GEMINI_MAX_RETRIES") or 2),
        base_url=os.getenv("GEMINI_BASE_URL") or None,
        max_context_chars=int(os.getenv("MAX_CONTEXT_CHARS") or 14_000),
    )
