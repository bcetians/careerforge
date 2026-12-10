from django.conf import settings
from django.db import models


class AISettings(models.Model):
    """Per-user AI provider and model preferences (never stores API keys)."""

    PROVIDER_GEMINI = "gemini"
    PROVIDER_GROQ = "groq"

    PROVIDER_CHOICES = [
        (PROVIDER_GROQ, "Groq"),
        (PROVIDER_GEMINI, "Google Gemini"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_settings",
    )
    default_provider = models.CharField(
        max_length=24,
        choices=PROVIDER_CHOICES,
        default=PROVIDER_GROQ,
    )
    default_model = models.CharField(max_length=120, blank=True)
    per_feature_preferences = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"AISettings({self.user.username}: {self.default_provider})"
