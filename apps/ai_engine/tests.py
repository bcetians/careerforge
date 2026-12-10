import json
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.ai_engine.adapters.base import AIProviderError
from apps.ai_engine.catalog import get_supported_models
from apps.ai_engine.models import AISettings
from apps.ai_engine.services.manager import generate_structured, get_or_create_ai_settings
from apps.resumes.forms import ResumeAnalyzeForm

User = get_user_model()


class FakeAdapter:
    def __init__(self, response_text=None, error=None):
        self.response_text = response_text
        self.error = error

    def generate_json(self, prompt: str, model: str, timeout: int) -> str:
        if self.error:
            raise self.error
        return self.response_text


class AIEngineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="aiuser", password="Password123!")

    @override_settings(GEMINI_API_KEY="", GROQ_API_KEY="secret-groq-key-xyz")
    def test_missing_key_does_not_silently_fallback(self):
        res = generate_structured(
            prompt="Analyze resume",
            provider="gemini",
            model="gemini-3.5-flash",
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["provider"], "gemini")
        self.assertEqual(res["error_category"], "missing_key")
        self.assertNotIn("secret-groq-key-xyz", res["error_message"])

    def test_invalid_model_rejected(self):
        res = generate_structured(
            prompt="Analyze",
            provider="gemini",
            model="nonexistent-model-999",
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_category"], "invalid_model")

    def test_timeout_and_rate_limit_mapped_safely(self):
        timeout_res = generate_structured(
            prompt="Test",
            provider="gemini",
            model="gemini-3.5-flash",
            adapter_override=FakeAdapter(error=AIProviderError("timeout", "Timed out.")),
        )
        self.assertEqual(timeout_res["status"], "error")
        self.assertEqual(timeout_res["error_category"], "timeout")

        rate_res = generate_structured(
            prompt="Test",
            provider="groq",
            model="openai/gpt-oss-120b",
            adapter_override=FakeAdapter(error=AIProviderError("rate_limit", "Rate limit.")),
        )
        self.assertEqual(rate_res["status"], "error")
        self.assertEqual(rate_res["error_category"], "rate_limit")

    def test_invalid_json_handled_cleanly(self):
        res = generate_structured(
            prompt="Test",
            provider="gemini",
            model="gemini-3.5-flash",
            adapter_override=FakeAdapter(response_text="not valid json {{"),
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_category"], "invalid_json")

    def test_valid_json_fenced_parsed_and_validated(self):
        payload = {"score": 88}
        res = generate_structured(
            prompt="Test",
            schema=lambda d: ({"score": d["score"]}, []),
            provider="gemini",
            model="gemini-3.5-flash",
            adapter_override=FakeAdapter(response_text=f"```json\n{json.dumps(payload)}\n```"),
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["result"]["score"], 88)

    def test_switching_provider_auto_aligns_model_in_form_and_manager(self):
        # Selecting Groq while stale Gemini model string is submitted must cleanly resolve to Groq's working default
        form = ResumeAnalyzeForm(
            data={
                "provider": "groq",
                "model": "gemini-3.5-flash",
                "target_job_description": "",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIn(form.cleaned_data["model"], get_supported_models("groq"))

        # Verify all catalog models for both providers are recognized
        for mid in get_supported_models("groq"):
            ok = generate_structured(
                prompt="Test",
                provider="groq",
                model=mid,
                adapter_override=FakeAdapter(response_text='{"ok": true}'),
            )
            self.assertEqual(ok["status"], "success")
        for mid in get_supported_models("gemini"):
            ok = generate_structured(
                prompt="Test",
                provider="gemini",
                model=mid,
                adapter_override=FakeAdapter(response_text='{"ok": true}'),
            )
            self.assertEqual(ok["status"], "success")

    @override_settings(GEMINI_API_KEY="AIzaFakeSecretNeverRender", GROQ_API_KEY="")
    def test_ai_settings_page_never_leaks_api_keys(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ai_settings"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Configured on Server")
        self.assertNotContains(resp, "AIzaFakeSecretNeverRender")

        save_resp = self.client.post(
            reverse("ai_settings"),
            {
                "default_provider": "groq",
                "default_model": "openai/gpt-oss-120b",
            },
        )
        self.assertRedirects(save_resp, reverse("ai_settings"))
        prefs = AISettings.objects.get(user=self.user)
        self.assertEqual(prefs.default_provider, "groq")
        self.assertEqual(prefs.default_model, "openai/gpt-oss-120b")

    def test_default_ai_provider_is_groq_for_new_users_and_guests(self):
        new_user = User.objects.create_user(username="fresh_groq_user", password="Password123!")
        prefs = get_or_create_ai_settings(new_user)
        self.assertEqual(prefs.default_provider, AISettings.PROVIDER_GROQ)
        self.assertEqual(prefs.default_model, "openai/gpt-oss-120b")

        guest_client = self.client_class()
        resp = guest_client.get(reverse("ai_settings"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<option value="groq" selected>')
