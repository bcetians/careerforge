import json
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.profiles.models import Certification, Education, Experience, Project, Skill, UserProfile
from apps.profiles.services_bcethub import BCETHubInputError, extract_bcethub_username

User = get_user_model()


class ProfileCrudAndOwnershipTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="user_a", password="Password123!")
        self.user_b = User.objects.create_user(username="user_b", password="Password123!")
        UserProfile.objects.create(user=self.user_a, onboarding_status=UserProfile.ONBOARDING_SCRATCH)
        UserProfile.objects.create(user=self.user_b, onboarding_status=UserProfile.ONBOARDING_SCRATCH)

    def test_guest_isolation_and_account_delete_requires_registered_login(self):
        # Unauthenticated visit to account_delete still redirects to login
        resp = self.client.get(reverse("account_delete"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp.url)

        # Guest A accesses workspace without login and creates an education item
        guest_a_client = self.client
        dash_resp = guest_a_client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        guest_a_client.post(
            reverse("education_add"),
            {"institution": "Guest A University", "degree": "B.Tech"},
        )
        guest_edu = Education.objects.get(institution="Guest A University")

        # Separate Guest B client cannot access Guest A's record
        guest_b_client = self.client_class()
        guest_b_client.get(reverse("dashboard"))
        self.assertEqual(guest_b_client.get(reverse("education_edit", args=[guest_edu.pk])).status_code, 404)

    def test_profile_crud_lifecycle(self):
        self.client.force_login(self.user_a)

        # Edit profile
        resp = self.client.post(
            reverse("profile_edit"),
            {
                "first_name": "Rishabh",
                "last_name": "Kumar",
                "email": "rishabhsahil@example.com",
                "headline": "Backend Developer",
                "phone": "555-0100",
                "location": "Bengaluru",
                "summary": "Python and Django builder.",
            },
        )
        self.assertRedirects(resp, reverse("profile_detail"))
        self.user_a.refresh_from_db()
        self.assertEqual(self.user_a.first_name, "Rishabh")

        # Education add/edit/delete
        self.client.post(
            reverse("education_add"),
            {"institution": "State University", "degree": "B.Tech", "field_of_study": "CS"},
        )
        edu = Education.objects.get(user=self.user_a)
        self.client.post(
            reverse("education_edit", args=[edu.pk]),
            {"institution": "State University", "degree": "B.Tech Honors", "field_of_study": "CS"},
        )
        edu.refresh_from_db()
        self.assertEqual(edu.degree, "B.Tech Honors")

        # Experience add/edit/delete
        self.client.post(
            reverse("experience_add"),
            {"company": "Acme Labs", "role": "Software Intern", "employment_type": "internship"},
        )
        exp = Experience.objects.get(user=self.user_a)

        # Project add
        self.client.post(
            reverse("project_add"),
            {"title": "CareerForge Demo", "technologies": "Django, HTMX"},
        )
        proj = Project.objects.get(user=self.user_a)

        # Skill add via HTMX WITHOUT passing sort_order (matches browser form) and full-page fallback
        htmx_resp = self.client.post(
            reverse("skill_add"),
            {"name": "Python", "category": "Languages"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(htmx_resp.status_code, 200)
        self.assertContains(htmx_resp, "Python")
        self.assertTrue(Skill.objects.filter(user=self.user_a, name="Python").exists())

        # Certification add
        self.client.post(
            reverse("certification_add"),
            {"name": "AWS Cloud Practitioner", "issuer": "AWS"},
        )
        cert = Certification.objects.get(user=self.user_a)

        # Delete items
        self.client.post(reverse("education_delete", args=[edu.pk]))
        self.client.post(reverse("experience_delete", args=[exp.pk]))
        self.client.post(reverse("project_delete", args=[proj.pk]))
        self.client.post(reverse("certification_delete", args=[cert.pk]))
        self.assertEqual(Education.objects.filter(user=self.user_a).count(), 0)
        self.assertEqual(Experience.objects.filter(user=self.user_a).count(), 0)
        self.assertEqual(Project.objects.filter(user=self.user_a).count(), 0)
        self.assertEqual(Certification.objects.filter(user=self.user_a).count(), 0)

    def test_skills_are_not_globally_unique(self):
        Skill.objects.create(user=self.user_a, name="Python")
        Skill.objects.create(user=self.user_b, name="Python")
        self.assertEqual(Skill.objects.filter(name="Python").count(), 2)

    def test_ownership_enforcement_prevents_cross_user_access(self):
        edu_b = Education.objects.create(user=self.user_b, institution="Secret Uni", degree="MSc")
        exp_b = Experience.objects.create(user=self.user_b, company="Secret Co", role="Engineer")
        proj_b = Project.objects.create(user=self.user_b, title="Secret Project")
        skill_b = Skill.objects.create(user=self.user_b, name="Rust")
        cert_b = Certification.objects.create(user=self.user_b, name="Secret Cert")

        self.client.force_login(self.user_a)

        for url in [
            reverse("education_edit", args=[edu_b.pk]),
            reverse("education_delete", args=[edu_b.pk]),
            reverse("experience_edit", args=[exp_b.pk]),
            reverse("experience_delete", args=[exp_b.pk]),
            reverse("project_edit", args=[proj_b.pk]),
            reverse("project_delete", args=[proj_b.pk]),
            reverse("skill_delete", args=[skill_b.pk]),
            reverse("certification_edit", args=[cert_b.pk]),
            reverse("certification_delete", args=[cert_b.pk]),
        ]:
            get_resp = self.client.get(url)
            self.assertEqual(get_resp.status_code, 404, f"Expected 404 for GET {url}")
            post_resp = self.client.post(url, {})
            self.assertEqual(post_resp.status_code, 404, f"Expected 404 for POST {url}")

        self.assertTrue(Education.objects.filter(pk=edu_b.pk).exists())
        self.assertTrue(Skill.objects.filter(pk=skill_b.pk).exists())


class BCETHubImportAndAdminTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="import_tester", password="Password123!")
        UserProfile.objects.create(user=self.user, onboarding_status=UserProfile.ONBOARDING_PENDING)

    @override_settings(BCETHUB_BASE_URL="https://bcet.pythonanywhere.com")
    def test_extract_bcethub_username_accepts_handle_and_url_and_blocks_bad_domains(self):
        self.assertEqual(extract_bcethub_username("rishabhsahill"), "rishabhsahill")
        self.assertEqual(extract_bcethub_username("@rishabhsahill"), "rishabhsahill")
        self.assertEqual(
            extract_bcethub_username("https://bcet.pythonanywhere.com/profile/rishabhsahill/"),
            "rishabhsahill",
        )
        self.assertEqual(
            extract_bcethub_username("http://bcet.pythonanywhere.com/profile/rishabhsahill"),
            "rishabhsahill",
        )
        with self.assertRaises(BCETHubInputError):
            extract_bcethub_username("https://evil.example.com/profile/someone/")
        with self.assertRaises(BCETHubInputError):
            extract_bcethub_username("../etc/passwd")

    @override_settings(BCETHUB_BASE_URL="https://bcet.pythonanywhere.com", BCETHUB_API_KEY="test-key-secret")
    @patch("apps.profiles.services_bcethub.urlopen")
    def test_bcethub_import_view_imports_and_avoids_duplicates(self, mock_urlopen):
        sample_payload = {
            "username": "rishabhsahill",
            "full_name": "Rishabh Kumar",
            "headline": "Technology is my life",
            "bio": "Passionate **Full-Stack Python Developer** building Django apps.\n\n### Tech Stack\n- Python, Django",
            "skills": "Django, Flask, Python, React",
            "website": "https://rishabhsahil.in",
            "github": "https://github.com/axinyyyx",
            "linkedin": "https://www.linkedin.com/in/rishabhsahilll",
            "educations": [
                {
                    "institution": "Bengal College of Engineering and Technology (BCET)",
                    "degree": "B.Tech",
                    "field_of_study": "Computer Science & Engineering",
                    "start_year": 2026,
                    "end_year": 2030,
                    "grade_or_cgpa": "",
                    "description": "",
                }
            ],
            "projects": [
                {
                    "title": "Acharya Classes Management System",
                    "description": "Coaching institute platform built with Django.",
                    "skills_used": "python, django, htmx",
                    "project_url": "https://acharyaclasses.org",
                    "github_url": "",
                    "start_date": "2026-03-26",
                    "end_date": None,
                    "is_current": True,
                }
            ],
            "certifications": [
                {
                    "name": "Python Backend Developer",
                    "issuing_organization": "HackerRank",
                    "issue_date": "2025-05-10",
                    "credential_url": "https://example.com/cert",
                }
            ],
        }

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(sample_payload).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        self.client.force_login(self.user)
        resp = self.client.post(
            reverse("bcethub_import"),
            {"identifier": "https://bcet.pythonanywhere.com/profile/rishabhsahill/"},
        )
        self.assertRedirects(resp, reverse("profile_detail"))

        called_req = mock_urlopen.call_args.args[0]
        self.assertEqual(
            called_req.full_url,
            "https://bcet.pythonanywhere.com/api/p/test-key-secret/rishabhsahill/",
        )

        self.user.refresh_from_db()
        profile = self.user.profile
        self.assertEqual(self.user.first_name, "Rishabh")
        self.assertEqual(self.user.last_name, "Kumar")
        self.assertEqual(profile.headline, "Technology is my life")
        self.assertEqual(profile.github_url, "https://github.com/axinyyyx")
        self.assertEqual(self.user.skills.count(), 4)
        self.assertEqual(self.user.educations.count(), 1)
        self.assertEqual(self.user.projects.count(), 1)
        self.assertEqual(self.user.certifications.count(), 1)

        # Re-importing the same profile does not duplicate existing items
        resp2 = self.client.post(
            reverse("bcethub_import"),
            {"identifier": "rishabhsahill"},
        )
        self.assertRedirects(resp2, reverse("profile_detail"))
        self.assertEqual(self.user.skills.count(), 4)
        self.assertEqual(self.user.educations.count(), 1)
        self.assertEqual(self.user.projects.count(), 1)
        self.assertEqual(self.user.certifications.count(), 1)

    @override_settings(BCETHUB_BASE_URL="", BCETHUB_API_KEY="")
    def test_bcethub_import_handles_missing_server_config_gracefully(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("bcethub_import"), {"identifier": "rishabhsahill"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "not configured yet")

    def test_jazzmin_admin_login_renders(self):
        resp = self.client.get("/admin/login/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "CareerForge AI")
