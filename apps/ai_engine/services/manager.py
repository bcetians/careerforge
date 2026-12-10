"""
Shared AI Provider Manager (Blueprint Section 7).
All AI features call generate_structured(); provider SDKs remain isolated in adapters.
"""

import json
import re
from typing import Callable

from django.conf import settings

from apps.ai_engine.adapters.base import AIProviderError
from apps.ai_engine.adapters.gemini_adapter import GeminiAdapter
from apps.ai_engine.adapters.groq_adapter import GroqAdapter
from apps.ai_engine.catalog import (
    get_default_model,
    get_supported_models,
    is_provider_configured,
)
from apps.ai_engine.models import AISettings

ADAPTERS = {
    "gemini": GeminiAdapter(),
    "groq": GroqAdapter(),
}


def get_or_create_ai_settings(user) -> AISettings:
    """Return user's AISettings record, creating sensible defaults if missing."""
    obj, _ = AISettings.objects.get_or_create(
        user=user,
        defaults={
            "default_provider": AISettings.PROVIDER_GROQ,
            "default_model": get_default_model("groq"),
        },
    )
    return obj


def resolve_user_provider_and_model(
    user=None,
    feature_key: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """Resolve provider and model from explicit choice -> per-feature -> user default."""
    resolved_provider = (provider or "").strip().lower()
    resolved_model = (model or "").strip()

    if user is not None and getattr(user, "is_authenticated", False):
        ai_prefs = get_or_create_ai_settings(user)
        feature_map = ai_prefs.per_feature_preferences or {}
        if not resolved_provider and feature_key and isinstance(feature_map.get(feature_key), dict):
            resolved_provider = (feature_map[feature_key].get("provider") or "").strip().lower()
            if not resolved_model:
                resolved_model = (feature_map[feature_key].get("model") or "").strip()
        if not resolved_provider:
            resolved_provider = (ai_prefs.default_provider or "groq").strip().lower()
        if not resolved_model and resolved_provider == ai_prefs.default_provider:
            resolved_model = (ai_prefs.default_model or "").strip()

    if not resolved_provider:
        resolved_provider = "groq"
    supported_for_provider = get_supported_models(resolved_provider)
    if not resolved_model or (
        supported_for_provider
        and resolved_model not in supported_for_provider
        and (
            resolved_model in get_supported_models("gemini")
            or resolved_model in get_supported_models("groq")
            or resolved_model in ("gemini-2.5-flash", "gemini-2.5-pro", "llama-3.3-70b-versatile", "llama-3.1-8b-instant", "mixtral-8x7b-32768", "gemma2-9b-it")
        )
    ):
        # Auto-align if user switched provider or had a retired default stored
        resolved_model = get_default_model(resolved_provider)
    return resolved_provider, resolved_model


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _error_envelope(provider: str, model: str, category: str, message: str) -> dict:
    return {
        "status": "error",
        "provider": provider,
        "model": model,
        "result": {},
        "warnings": [],
        "error_category": category,
        "error_message": message,
    }


def generate_structured(
    prompt: str,
    schema: Callable[[dict], tuple[dict, list[str]]] | None = None,
    provider: str | None = None,
    model: str | None = None,
    timeout: int | None = None,
    user=None,
    feature_key: str | None = None,
    adapter_override=None,
) -> dict:
    """
    Execute a structured AI request through the configured provider adapter.
    Does NOT silently fall back between Gemini and Groq.
    """
    resolved_provider, resolved_model = resolve_user_provider_and_model(
        user=user,
        feature_key=feature_key,
        provider=provider,
        model=model,
    )
    req_timeout = timeout or getattr(settings, "AI_REQUEST_TIMEOUT_SECONDS", 60)

    if resolved_provider not in ADAPTERS:
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "invalid_provider",
            f"Unsupported AI provider '{resolved_provider}'. Choose Gemini or Groq.",
        )

    supported_models = get_supported_models(resolved_provider)
    if resolved_model not in supported_models:
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "invalid_model",
            f"Model '{resolved_model}' is not in the configured catalog for {resolved_provider}.",
        )

    if adapter_override is None and not is_provider_configured(resolved_provider):
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "missing_key",
            f"{resolved_provider.capitalize()} API key is not configured on the server. "
            f"Please add the server key in .env or choose another configured provider.",
        )

    adapter = adapter_override or ADAPTERS[resolved_provider]

    try:
        raw_text = adapter.generate_json(prompt=prompt, model=resolved_model, timeout=req_timeout)
    except AIProviderError as exc:
        return _error_envelope(resolved_provider, resolved_model, exc.category, exc.user_message)
    except Exception:
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "provider_error",
            "An unexpected error occurred while contacting the AI provider.",
        )

    try:
        parsed = json.loads(_strip_json_fences(raw_text))
    except (json.JSONDecodeError, TypeError):
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "invalid_json",
            "The AI provider returned malformed JSON output. Please retry.",
        )

    if not isinstance(parsed, dict):
        return _error_envelope(
            resolved_provider,
            resolved_model,
            "schema_error",
            "The AI provider response did not match the expected JSON object structure.",
        )

    warnings: list[str] = []
    if schema is not None:
        try:
            validated_result, warnings = schema(parsed)
        except ValueError as exc:
            return _error_envelope(
                resolved_provider,
                resolved_model,
                "schema_error",
                str(exc),
            )
    else:
        validated_result = parsed

    return {
        "status": "success",
        "provider": resolved_provider,
        "model": resolved_model,
        "result": validated_result,
        "warnings": warnings,
        "error_category": "",
        "error_message": "",
    }
