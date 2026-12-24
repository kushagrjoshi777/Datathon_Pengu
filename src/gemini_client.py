"""Thin wrapper around the google-genai SDK: structured output, retries, safe errors."""
from __future__ import annotations

import re
import time
from dataclasses import replace

from google import genai
from google.genai import errors, types

from .config import Settings
from .prompts import SYSTEM_PROMPT
from .response import Analysis, ResponseFormatError, parse_analysis

RETRYABLE = {429, 500, 502, 503, 504}
MAX_WAIT_S = 20.0
COOLDOWN_S = 120.0
_busy_until: dict[str, float] = {}  # models that recently failed, so users do not wait on them again


class GeminiError(RuntimeError):
    """An error whose message is safe to show to the user."""

    def __init__(self, message: str, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary  # another model might succeed


def redact(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "[redacted]")
    return re.sub(r"AIza[\w-]{20,}", "[redacted]", text)


def _suggested_wait(exc: errors.APIError) -> float | None:
    m = re.search(r"retry(?:Delay'?\"?:\s*'?\"?| in )(\d+(?:\.\d+)?)s", f"{exc.details} {exc.message}")
    return float(m.group(1)) if m else None


def _explain(exc: errors.APIError, model: str, key: str) -> str:
    message = redact(str(exc.message or ""), key)[:300]
    if exc.code in (401, 403) or "api key" in message.lower():
        return "Gemini rejected the API key. Check it in the sidebar or in .env."
    if exc.code == 404:
        return f"Model '{model}' was not found or is not available to this key."
    if exc.code == 429:
        wait = _suggested_wait(exc)
        return "Gemini rate limit or quota reached." + (f" Try again in about {wait:.0f} s." if wait else " Try again shortly.")
    if exc.code in RETRYABLE:
        return f"Gemini is temporarily unavailable (HTTP {exc.code}). Try again shortly."
    return f"Gemini API error {exc.code}: {message}"


def generate_analysis(settings: Settings, prompt: str, sleep=time.sleep) -> Analysis:
    if not settings.api_key:
        raise GeminiError("No Gemini API key is configured.")
    client = genai.Client(
        api_key=settings.api_key,
        # "-latest" model aliases return 404 on v1, the SDK's default.
        http_options=types.HttpOptions(api_version="v1beta", timeout=int(settings.timeout_s * 1000),
                                       base_url=settings.base_url))
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT, response_mime_type="application/json", response_schema=Analysis)
    started = time.monotonic()
    attempt = 0
    while True:
        try:
            response = client.models.generate_content(model=settings.model, contents=prompt, config=config)
            if not response.text:
                raise ResponseFormatError("Gemini returned an empty response, possibly because it was blocked.")
            return parse_analysis(response.text)
        except errors.APIError as exc:
            wait = _suggested_wait(exc) or 2.0 * 2 ** attempt
            retryable, message = exc.code in RETRYABLE, _explain(exc, settings.model, settings.api_key)
        except ResponseFormatError as exc:
            wait, retryable, message = 0.0, True, str(exc)
        except Exception as exc:  # transport errors: timeouts, DNS, TLS
            slow = "Timeout" in exc.__class__.__name__
            wait, retryable = 0.0, slow
            message = f"Gemini did not answer within {settings.timeout_s:.0f} s." if slow else f"Could not reach Gemini ({exc.__class__.__name__}). Check the network connection."
        out_of_time = time.monotonic() - started + wait > settings.timeout_s
        if not retryable or attempt >= settings.max_retries or wait > MAX_WAIT_S or out_of_time:
            raise GeminiError(message, temporary=retryable) from None  # the original may contain request details
        sleep(wait)
        attempt += 1


def generate_with_fallback(settings: Settings, prompt: str, sleep=time.sleep) -> tuple[Analysis, str]:
    """Try the main model once, then the fallback, and skip a busy main model for a while. Returns the answer and the model that wrote it."""
    fallback = settings.fallback_model
    if not fallback or fallback == settings.model:
        return generate_analysis(settings, prompt, sleep), settings.model
    if time.monotonic() >= _busy_until.get(settings.model, 0):
        try:
            return generate_analysis(replace(settings, max_retries=0), prompt, sleep), settings.model
        except GeminiError as exc:
            if not exc.temporary:
                raise
            _busy_until[settings.model] = time.monotonic() + COOLDOWN_S
    return generate_analysis(replace(settings, model=fallback), prompt, sleep), fallback
