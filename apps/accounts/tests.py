from django.contrib.auth import get_user_model
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.accounts.errors import (
    bad_request_view,
    csrf_failure_view,
    page_not_found_view,
    permission_denied_view,
    server_error_view,
)
from apps.profiles.models import UserProfile

User = get_user_model()


class AuthenticationAndOnboardingTests(TestCase):
    def test_landing_page_accessible(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CareerForge AI")
        self.assertContains(response, "@rishabhsahill")

    def test_legal_pages_accessible(self):
        for name in ("privacy_policy", "terms_of_service"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "@rishabhsahill")

    def test_signup_creates_profile_and_redirects_to_onboarding(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "rishabhsahil",
                "first_name": "Rishabh",
                "last_name": "Kumar",
                "email": "rishabhsahil@example.com",
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )
        self.assertRedirects(response, reverse("onboarding"))
        user = User.objects.get(username="rishabhsahil")
        self.assertTrue(UserProfile.objects.filter(user=user).exists())

    def test_login_invalid_credentials_rejected(self):
        User.objects.create_user(username="bob", password="ValidPassword123!")
        response = self.client.post(
            reverse("login"),
            {"username": "bob", "password": "WrongPassword"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter a correct username and password")

    def test_login_persists_session_and_logout_clears_it(self):
        user = User.objects.create_user(username="carol", password="ValidPassword123!")
        UserProfile.objects.create(user=user, onboarding_status=UserProfile.ONBOARDING_SKIPPED)

        login_resp = self.client.post(
            reverse("login"),
            {"username": "carol", "password": "ValidPassword123!"},
        )
        self.assertRedirects(login_resp, reverse("dashboard"))

        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)

        logout_resp = self.client.post(reverse("logout"))
        self.assertRedirects(logout_resp, reverse("home"))

        # Registered-only route still redirects to login after logout
        after_logout_account_del = self.client.get(reverse("account_delete"))
        self.assertRedirects(after_logout_account_del, f"{reverse('login')}?next={reverse('account_delete')}")

        # Workspace routes open an isolated Guest session without leaking Carol's data
        after_logout_dash = self.client.get(reverse("dashboard"))
        self.assertEqual(after_logout_dash.status_code, 200)
        self.assertContains(after_logout_dash, "Guest Session")
        self.assertNotContains(after_logout_dash, "Welcome, carol")

    def test_onboarding_choice_persists(self):
        user = User.objects.create_user(username="dave", password="ValidPassword123!")
        self.client.force_login(user)

        resp = self.client.post(reverse("onboarding"), {"choice": "build_from_scratch"})
        self.assertRedirects(resp, reverse("profile_edit"))

        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.onboarding_status, UserProfile.ONBOARDING_SCRATCH)

    def test_account_deletion_removes_user(self):
        user = User.objects.create_user(username="eve", email="eve@example.com", password="ValidPassword123!")
        UserProfile.objects.create(user=user)
        self.client.force_login(user)

        resp = self.client.post(
            reverse("account_delete"),
            {"confirm_phrase": "DELETE", "password": "ValidPassword123!"},
        )
        self.assertRedirects(resp, reverse("home"))
        self.assertFalse(User.objects.filter(username="eve").exists())

    def test_guest_mode_works_without_login_and_migrates_on_signup(self):
        # Guest accesses dashboard directly without logging in
        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertIn("cf_guest_token", self.client.cookies)
        self.assertContains(dash, "Guest Session")

        # Guest adds a skill and creates a resume without logging in
        self.client.post(reverse("skill_add"), {"name": "FastAPI", "category": "Backend", "sort_order": 0})
        self.client.post(
            reverse("resume_create"),
            {"title": "Guest Draft Resume", "source_mode": "from_profile", "selected_template": "modern_minimal"},
        )

        # Guest signs up -> guest data transfers to the new registered account
        signup_resp = self.client.post(
            reverse("signup"),
            {
                "username": "upgraded_user",
                "first_name": "Upgraded",
                "last_name": "Dev",
                "email": "upgraded@example.com",
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )
        self.assertRedirects(signup_resp, reverse("dashboard"))
        new_user = User.objects.get(username="upgraded_user")
        self.assertTrue(new_user.skills.filter(name="FastAPI").exists())
        self.assertTrue(new_user.resumes.filter(title="Guest Draft Resume").exists())

    def test_guest_clear_removes_guest_user(self):
        self.client.get(reverse("guest_start"))
        guest_count_before = User.objects.filter(username__startswith="guest_").count()
        self.assertGreaterEqual(guest_count_before, 1)
        resp = self.client.post(reverse("guest_clear"))
        self.assertRedirects(resp, reverse("home"))
        self.assertEqual(User.objects.filter(username__startswith="guest_").count(), guest_count_before - 1)

    def test_seo_meta_og_jsonld_robots_and_sitemap(self):
        with override_settings(GOOGLE_SITE_VERIFICATION="test-gsc-token-123"):
            home = self.client.get(reverse("home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'property="og:title"')
        self.assertContains(home, 'property="og:description"')
        self.assertContains(home, 'property="og:image"')
        self.assertContains(home, "og-preview.png")
        self.assertContains(home, 'name="twitter:card"')
        self.assertContains(home, 'rel="canonical"')
        self.assertContains(home, 'application/ld+json')
        self.assertContains(home, "Rishabh Sahil")
        self.assertContains(home, 'name="google-site-verification" content="test-gsc-token-123"')
        self.assertContains(home, 'content="index, follow"')

        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'content="noindex, nofollow"')

        robots = self.client.get(reverse("robots_txt"))
        self.assertEqual(robots.status_code, 200)
        self.assertContains(robots, "Sitemap:")
        self.assertContains(robots, "Disallow: /dashboard/")

        sitemap = self.client.get(reverse("sitemap_xml"))
        self.assertEqual(sitemap.status_code, 200)
        self.assertContains(sitemap, "<urlset")
        self.assertContains(sitemap, "/privacy/")
        self.assertContains(sitemap, "/terms/")

    def test_custom_http_error_pages_render_with_correct_status_and_attribution(self):
        factory = RequestFactory()
        req = factory.get("/missing-page/")

        resp_400 = bad_request_view(req)
        self.assertEqual(resp_400.status_code, 400)
        self.assertContains(resp_400, "HTTP 400", status_code=400)

        resp_403 = permission_denied_view(req)
        self.assertEqual(resp_403.status_code, 403)
        self.assertContains(resp_403, "HTTP 403", status_code=403)

        resp_csrf = csrf_failure_view(req, reason="CSRF cookie missing")
        self.assertEqual(resp_csrf.status_code, 403)
        self.assertContains(resp_csrf, "Security Token Expired", status_code=403)

        resp_404 = page_not_found_view(req)
        self.assertEqual(resp_404.status_code, 404)
        self.assertContains(resp_404, "HTTP 404", status_code=404)

        resp_500 = server_error_view(req)
        self.assertEqual(resp_500.status_code, 500)
        self.assertContains(resp_500, "HTTP 500", status_code=500)
        self.assertContains(resp_500, "Rishabh Kumar", status_code=500)
        self.assertContains(resp_500, "https://instagram.com/rishabhsahill", status_code=500)

    def test_emails_sent_on_signup_profile_create_and_password_reset_include_instagram_footer(self):
        mail.outbox.clear()

        # 1. Signup triggers welcome + profile created email
        resp = self.client.post(
            reverse("signup"),
            {
                "username": "emailuser",
                "first_name": "Vidya",
                "last_name": "Kumari",
                "email": "vidya.kumari@example.com",
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )
        self.assertRedirects(resp, reverse("onboarding"))
        self.assertEqual(len(mail.outbox), 1)
        signup_msg = mail.outbox[0]
        self.assertEqual(signup_msg.to, ["vidya.kumari@example.com"])
        self.assertIn("Rishabh Kumar", signup_msg.body)
        self.assertIn("https://instagram.com/rishabhsahill", signup_msg.body)
        html_alt = next(c for c, m in signup_msg.alternatives if m == "text/html")
        self.assertIn("https://instagram.com/rishabhsahill", html_alt)
        self.assertIn(">Rishabh Kumar</a>", html_alt)

        # 2. First profile completion also sends confirmation email
        mail.outbox.clear()
        self.client.post(
            reverse("profile_edit"),
            {
                "first_name": "vidya",
                "last_name": "kumari",
                "email": "vidya.kumari@example.com",
                "headline": "Python Developer",
                "location": "Durgapur",
                "summary": "Backend engineer.",
            },
        )
        self.assertEqual(len(mail.outbox), 1)
        prof_msg = mail.outbox[0]
        self.assertIn("Rishabh Kumar", prof_msg.body)
        self.assertIn("https://instagram.com/rishabhsahill", prof_msg.body)
        prof_html = next(c for c, m in prof_msg.alternatives if m == "text/html")
        self.assertIn(">Rishabh Kumar</a>", prof_html)

        # 3. Password reset email uses branded template with Rishabh Kumar Instagram link
        mail.outbox.clear()
        self.client.post(reverse("password_reset"), {"email": "vidya.kumari@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        reset_msg = mail.outbox[0]
        self.assertIn("Rishabh Kumar", reset_msg.body)
        self.assertIn("https://instagram.com/rishabhsahill", reset_msg.body)
        reset_html = next(c for c, m in reset_msg.alternatives if m == "text/html")
        self.assertIn("https://instagram.com/rishabhsahill", reset_html)
        self.assertIn(">Rishabh Kumar</a>", reset_html)
