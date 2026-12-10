import json
from django import forms
from django.core.exceptions import ValidationError

from apps.ai_engine.catalog import (
    BASE_MODELS,
    get_default_model,
    get_model_choices,
    get_supported_models,
)
from apps.ai_engine.models import AISettings


def all_model_choices() -> list[tuple[str, str]]:
    """Combined valid choices across Groq and Gemini for server-side ChoiceField validation."""
    return [("", "Auto (Recommended default for provider)")] + get_model_choices("groq") + get_model_choices("gemini")


def provider_models_json() -> str:
    return json.dumps({p: get_model_choices(p) for p in BASE_MODELS})


def normalize_provider_model_pair(provider: str | None, model: str | None) -> str:
    """
    Validate (provider, model). If model belongs to the other provider or a retired default,
    auto-select the working default for the chosen provider so provider switching never fails.
    """
    if not provider:
        return ""
    supported = get_supported_models(provider)
    cleaned_model = (model or "").strip()
    if not cleaned_model:
        return get_default_model(provider)
    if cleaned_model in supported:
        return cleaned_model

    other_models = set(get_supported_models("gemini") + get_supported_models("groq"))
    retired_models = {
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "mixtral-8x7b-32768",
        "gemma2-9b-it",
    }
    if cleaned_model in other_models or cleaned_model in retired_models:
        return get_default_model(provider)

    raise ValidationError(
        f"Model '{cleaned_model}' is not supported for {provider}. Supported: {', '.join(supported)}"
    )


class AISettingsForm(forms.Form):
    """Form for choosing default provider/model and optional per-feature overrides."""

    default_provider = forms.ChoiceField(
        choices=AISettings.PROVIDER_CHOICES,
        label="Default AI Provider",
        widget=forms.Select(attrs={"data-provider-select": "true"}),
    )
    default_model = forms.ChoiceField(
        choices=all_model_choices,
        required=False,
        label="Default Model",
        help_text="Automatically filters to verified working models for the chosen provider.",
        widget=forms.Select(attrs={"data-model-select": "true", "data-models-map": provider_models_json()}),
    )
    resume_analysis_provider = forms.ChoiceField(
        choices=[("", "Use default")] + AISettings.PROVIDER_CHOICES,
        required=False,
        label="Resume Analysis provider override",
    )
    linkedin_provider = forms.ChoiceField(
        choices=[("", "Use default")] + AISettings.PROVIDER_CHOICES,
        required=False,
        label="LinkedIn Optimizer provider override",
    )
    job_match_provider = forms.ChoiceField(
        choices=[("", "Use default")] + AISettings.PROVIDER_CHOICES,
        required=False,
        label="Job Matcher provider override",
    )

    def __init__(self, *args, ai_settings: AISettings | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if ai_settings is not None and not self.is_bound:
            self.fields["default_provider"].initial = ai_settings.default_provider
            cur_model = ai_settings.default_model
            if cur_model not in get_supported_models(ai_settings.default_provider):
                cur_model = get_default_model(ai_settings.default_provider)
            self.fields["default_model"].initial = cur_model
            prefs = ai_settings.per_feature_preferences or {}
            self.fields["resume_analysis_provider"].initial = (prefs.get("resume_analysis") or {}).get("provider", "")
            self.fields["linkedin_provider"].initial = (prefs.get("linkedin") or {}).get("provider", "")
            self.fields["job_match_provider"].initial = (prefs.get("job_match") or {}).get("provider", "")

    def clean(self):
        cleaned = super().clean()
        provider = cleaned.get("default_provider")
        model = cleaned.get("default_model")
        if provider:
            cleaned["default_model"] = normalize_provider_model_pair(provider, model)
        return cleaned
