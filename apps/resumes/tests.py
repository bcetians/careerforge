import io
import json
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.profiles.models import Education, Experience, Project, Skill, UserProfile
from apps.resumes.models import Resume, ResumeAnalysis, ResumeEnhancementSuggestion, ResumeVersion
from apps.resumes.services.analysis import compute_weighted_overall_score, run_resume_analysis
from apps.resumes.services.enhancement import (
    generate_enhancement_suggestions,
    generate_improved_resume_from_analysis,
)
from apps.resumes.services.parsing import ResumeParsingError, parse_uploaded_resume
from apps.resumes.services.schema import create_resume_version, normalize_resume_content

User = get_user_model()


class ResumeBuilderAndEditorTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="builder",
            first_name="Kaushki",
            last_name="Raj",
            email="kaushki@example.com",
            password="Password123!",
        )
        UserProfile.objects.create(
            user=self.user,
            headline="Junior Python Developer",
            location="Pune",
            summary="Built web apps with Django.",
            onboarding_status=UserProfile.ONBOARDING_SCRATCH,
        )
        Education.objects.create(user=self.user, institution="Tech Uni", degree="B.Sc", field_of_study="CS")
        Project.objects.create(user=self.user, title="TaskTracker", technologies="Python, SQLite", outcomes="Shipped v1")
        Skill.objects.create(user=self.user, name="Python")
        Experience.objects.create(user=self.user, company="StartUp", role="Intern", achievements="Wrote unit tests")

        self.other_user = User.objects.create_user(username="other", password="Password123!")

    def test_schema_normalizer_handles_malformed_shapes(self):
        normalized = normalize_resume_content({"basics": "bad", "skills": ["Django", {"name": "SQL"}], "education": [123]})
        self.assertIsInstance(normalized["basics"], dict)
        self.assertEqual(normalized["basics"]["full_name"], "")
        self.assertEqual(len(normalized["skills"]), 2)
        self.assertEqual(normalized["education"], [])

    def test_create_resume_from_profile_only_uses_saved_facts(self):
        self.client.force_login(self.user)
        resp = self.client.post(
            reverse("resume_create"),
            {
                "title": "Kaushki Software Resume",
                "source_mode": "from_profile",
                "selected_template": Resume.TEMPLATE_MODERN_MINIMAL,
            },
        )
        resume = Resume.objects.get(user=self.user)
        self.assertRedirects(resp, reverse("resume_detail", args=[resume.pk]))
        self.assertEqual(resume.structured_content["basics"]["full_name"], "Kaushki Raj")
        self.assertEqual(resume.structured_content["projects"][0]["title"], "TaskTracker")
        self.assertEqual(resume.versions.count(), 1)

    def test_edit_creates_version_and_restore_works(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("resume_create"),
            {
                "title": "Editable Resume",
                "source_mode": "from_profile",
                "selected_template": Resume.TEMPLATE_MODERN_MINIMAL,
            },
        )
        resume = Resume.objects.get(user=self.user)
        v1 = resume.versions.get(version_number=1)

        updated_payload = dict(resume.structured_content)
        updated_payload["skills"] = [{"name": "Django", "category": "Backend", "proficiency": ""}]
        self.client.post(
            reverse("resume_edit", args=[resume.pk]),
            {
                "title": "Editable Resume v2",
                "selected_template": Resume.TEMPLATE_MODERN_MINIMAL,
                "status": Resume.STATUS_ACTIVE,
                "full_name": "Kaushki Raj",
                "headline": "Backend Engineer",
                "email": "kaushki@example.com",
                "summary": "Updated summary",
                "structured_payload": json.dumps(updated_payload),
                "change_summary": "Focused on backend",
            },
        )
        resume.refresh_from_db()
        self.assertEqual(resume.title, "Editable Resume v2")
        self.assertEqual(resume.structured_content["basics"]["headline"], "Backend Engineer")
        self.assertEqual(resume.versions.count(), 2)

        # Restore v1
        self.client.post(reverse("resume_version_restore", args=[resume.pk, v1.pk]))
        resume.refresh_from_db()
        self.assertEqual(resume.structured_content["basics"]["headline"], "Junior Python Developer")
        self.assertEqual(resume.versions.count(), 3)

    def test_preview_and_ownership_protection(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("resume_create"),
            {
                "title": "Private Resume",
                "source_mode": "from_profile",
                "selected_template": Resume.TEMPLATE_MODERN_MINIMAL,
            },
        )
        resume = Resume.objects.get(user=self.user)
        preview = self.client.get(reverse("resume_preview", args=[resume.pk]))
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Kaushki Raj")

        # Other user gets 404 everywhere
        self.client.force_login(self.other_user)
        for url_name in ["resume_detail", "resume_edit", "resume_preview", "resume_delete"]:
            r = self.client.get(reverse(url_name, args=[resume.pk]))
            self.assertEqual(r.status_code, 404)


def _make_sample_pdf_bytes(text: str = "") -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def _make_sample_docx_bytes(text: str) -> bytes:
    import docx

    d = docx.Document()
    for line in text.splitlines():
        d.add_paragraph(line)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


class ResumeUploadParsingAndAnalysisTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="uploader", password="Password123!")
        self.other = User.objects.create_user(username="other2", password="Password123!")
        UserProfile.objects.create(user=self.user, onboarding_status=UserProfile.ONBOARDING_EXISTING)

    def test_valid_pdf_and_docx_parsing(self):
        pdf_bytes = _make_sample_pdf_bytes("Kaushki Raj\nkaushki@example.com\nPython Django Developer with real project experience.")
        pdf_file = SimpleUploadedFile("resume.pdf", pdf_bytes, content_type="application/pdf")
        parsed_pdf = parse_uploaded_resume(pdf_file)
        self.assertEqual(parsed_pdf["source_type"], "uploaded_pdf")
        self.assertFalse(parsed_pdf["is_scanned"])
        self.assertIn("Kaushki Raj", parsed_pdf["text"])

        # Verify pure-Python pypdf fallback when PyMuPDF is unavailable/broken (e.g., PaaS env)
        with patch("apps.resumes.services.parsing._import_pymupdf", side_effect=ImportError("no pymupdf")):
            pdf_file.seek(0)
            fallback_pdf = parse_uploaded_resume(pdf_file)
            self.assertEqual(fallback_pdf["extraction_method"], "pypdf")
            self.assertIn("Kaushki Raj", fallback_pdf["text"])

        docx_bytes = _make_sample_docx_bytes("Kaushki Raj\nkaushki@example.com\nBuilt Django web applications and SQL schemas.")
        docx_file = SimpleUploadedFile(
            "resume.docx",
            docx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        parsed_docx = parse_uploaded_resume(docx_file)
        self.assertEqual(parsed_docx["source_type"], "uploaded_docx")
        self.assertIn("Built Django web applications", parsed_docx["text"])

    def test_scanned_image_pdf_ocr_and_no_blocking_warning(self):
        from PIL import Image, ImageDraw
        import pymupdf

        # Build a purely image-based PDF (zero selectable text)
        img = Image.new("RGB", (900, 320), "white")
        draw = ImageDraw.Draw(img)
        draw.text((40, 40), "Aarav Sharma - Python Developer\nEmail: aarav@example.com", fill="black")
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")

        doc = pymupdf.open()
        page = doc.new_page(width=900, height=320)
        page.insert_image(page.rect, stream=img_buf.getvalue())
        scanned_bytes = doc.tobytes()
        doc.close()

        f = SimpleUploadedFile("scanned.pdf", scanned_bytes, content_type="application/pdf")
        parsed = parse_uploaded_resume(f)
        self.assertEqual(parsed["extraction_method"], "ocr")
        self.assertIn("Aarav", parsed["text"])

        # Upload via view succeeds cleanly without warning message
        self.client.force_login(self.user)
        f.seek(0)
        resp = self.client.post(reverse("resume_upload"), {"title": "Scanned Upload", "file": f}, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Almost no selectable text was extracted")

    def test_invalid_extension_oversized_and_malformed_rejected(self):
        bad_ext = SimpleUploadedFile("virus.exe", b"MZ123", content_type="application/octet-stream")
        with self.assertRaises(ResumeParsingError):
            parse_uploaded_resume(bad_ext)

        malformed_pdf = SimpleUploadedFile("broken.pdf", b"not a pdf", content_type="application/pdf")
        with self.assertRaises(ResumeParsingError):
            parse_uploaded_resume(malformed_pdf)

        with override_settings(MAX_RESUME_UPLOAD_BYTES=10, MAX_RESUME_UPLOAD_MB=1):
            big_pdf = SimpleUploadedFile("big.pdf", b"%PDF-1.4 some extra bytes", content_type="application/pdf")
            with self.assertRaises(ResumeParsingError):
                parse_uploaded_resume(big_pdf)

    def test_server_side_weighted_score_calculation_and_persistence(self):
        resume = Resume.objects.create(
            user=self.user,
            title="Test Resume",
            extracted_raw_text="Kaushki Raj\nPython Django SQL\nBuilt CareerForge workspace.",
        )

        class MockSuccessAdapter:
            def generate_json(self, prompt, model, timeout):
                return json.dumps(
                    {
                        "overall_score": 99,  # intentionally wrong; server must recompute
                        "score_explanation": "Solid baseline resume.",
                        "category_scores": {
                            "ats_readability": 80,  # 20% -> 16
                            "summary": 60,          # 10% -> 6
                            "skills": 80,           # 15% -> 12
                            "experience": 70,       # 20% -> 14
                            "projects": 80,         # 15% -> 12
                            "education": 90,        # 10% -> 9
                            "formatting": 80,       # 10% -> 8
                        },
                        "strengths": ["Clear project stack"],
                        "issues": [
                            {
                                "section": "Experience",
                                "severity": "medium",
                                "problem": "Limited scope context",
                                "evidence": "Built CareerForge workspace",
                                "recommendation": "Describe the modules you owned.",
                            }
                        ],
                        "keyword_observations": ["Python", "Django"],
                        "missing_information_questions": ["How many endpoints or tests did you implement?"],
                    }
                )

        with override_settings(GEMINI_API_KEY="test-key"):
            analysis = run_resume_analysis(
                user=self.user,
                resume=resume,
                provider="gemini",
                model="gemini-3.5-flash",
                adapter_override=MockSuccessAdapter(),
            )

        self.assertEqual(analysis.status, ResumeAnalysis.STATUS_COMPLETED)
        # 16 + 6 + 12 + 14 + 12 + 9 + 8 = 77.00
        self.assertEqual(analysis.overall_score, Decimal("77.00"))
        self.assertEqual(
            compute_weighted_overall_score(analysis.category_scores),
            Decimal("77.00"),
        )

        # Detail, HTMX & ownership checks
        self.client.force_login(self.user)
        detail = self.client.get(reverse("analysis_detail", args=[analysis.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "77.00/100")

        self.client.force_login(self.other)
        other_detail = self.client.get(reverse("analysis_detail", args=[analysis.pk]))
        self.assertEqual(other_detail.status_code, 404)
        other_retry = self.client.post(reverse("analysis_retry", args=[analysis.pk]))
        self.assertEqual(other_retry.status_code, 404)

    def test_upload_view_end_to_end(self):
        self.client.force_login(self.user)
        pdf_bytes = _make_sample_pdf_bytes("Kaushki Raj\nkaushki@example.com\nPython Developer with Django experience.")
        upload_file = SimpleUploadedFile("Kaushki_cv.pdf", pdf_bytes, content_type="application/pdf")
        resp = self.client.post(reverse("resume_upload"), {"title": "Kaushki Uploaded", "file": upload_file})
        resume = Resume.objects.get(user=self.user, title="Kaushki Uploaded")
        self.assertRedirects(resp, reverse("resume_analyze", args=[resume.pk]))
        self.assertTrue(bool(resume.source_file))
        self.assertNotIn("Kaushki_cv.pdf", resume.source_file.name)  # safe server-side filename


class ResumeEnhancementTemplatesAndExportsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="exporter", password="Password123!")
        self.other = User.objects.create_user(username="intruder", password="Password123!")
        UserProfile.objects.create(user=self.user, onboarding_status=UserProfile.ONBOARDING_SCRATCH)

        long_experiences = [
            {
                "company": f"Company {i}",
                "role": f"Software Engineer {i}",
                "employment_type": "Full-time",
                "location": "Remote",
                "start_date": "Jan 2022",
                "end_date": "Dec 2023",
                "description": "Built Django APIs and server-rendered templates for internal tools.",
                "bullets": [
                    f"Developed feature module {i} using Python, Django, and SQLite.",
                    f"Wrote automated tests covering ownership and data validation {i}.",
                ],
            }
            for i in range(1, 14)
        ]
        self.resume = Resume.objects.create(
            user=self.user,
            title="Long Multi-Page Resume",
            structured_content=normalize_resume_content(
                {
                    "basics": {
                        "full_name": "Rohan Verma",
                        "headline": "Backend Developer",
                        "email": "rohan@example.com",
                        "summary": "Worked on Python web backends.",
                    },
                    "experience": long_experiences,
                    "skills": ["Python", "Django", "SQLite"],
                }
            ),
        )
        create_resume_version(self.resume, "Initial v1")

    def test_enhancement_accept_edit_reject_and_version_history(self):
        class MockEnhanceAdapter:
            def generate_json(self, prompt, model, timeout):
                return json.dumps(
                    {
                        "suggestions": [
                            {
                                "source_section": "summary",
                                "original_text": "Worked on Python web backends.",
                                "suggested_text": "Developed and maintained Python web backends.",
                                "reason": "Uses a clearer active verb.",
                                "metric_question": "How many backend services or endpoints did you maintain?",
                            },
                            {
                                "source_section": "experience",
                                "original_text": "Built Django APIs and server-rendered templates for internal tools.",
                                "suggested_text": "Built Django views and templates supporting internal workflows.",
                                "reason": "More accurate wording.",
                                "metric_question": "",
                            },
                        ]
                    }
                )

        with override_settings(GEMINI_API_KEY="test-key"):
            created, envelope = generate_enhancement_suggestions(
                user=self.user,
                resume=self.resume,
                provider="gemini",
                model="gemini-3.5-flash",
                adapter_override=MockEnhanceAdapter(),
            )
        self.assertEqual(envelope["status"], "success")
        self.assertEqual(len(created), 2)
        s1, s2 = created[0], created[1]

        self.client.force_login(self.user)
        # Accept s1 with custom edited text
        self.client.post(
            reverse("suggestion_accept", args=[self.resume.pk, s1.pk]),
            {"edited_text": "Designed and maintained Python web backends."},
        )
        self.resume.refresh_from_db()
        s1.refresh_from_db()
        self.assertEqual(s1.status, ResumeEnhancementSuggestion.STATUS_ACCEPTED)
        self.assertEqual(self.resume.structured_content["basics"]["summary"], "Designed and maintained Python web backends.")
        self.assertEqual(self.resume.versions.count(), 2)
        # Original v1 remains intact
        v1 = self.resume.versions.get(version_number=1)
        self.assertEqual(v1.content_snapshot["basics"]["summary"], "Worked on Python web backends.")

        # Reject s2 -> content remains unchanged
        self.client.post(reverse("suggestion_reject", args=[self.resume.pk, s2.pk]))
        s2.refresh_from_db()
        self.assertEqual(s2.status, ResumeEnhancementSuggestion.STATUS_REJECTED)
        self.assertEqual(self.resume.versions.count(), 2)

    def test_all_six_templates_render_and_export_multipage_pdf_and_docx(self):
        import docx
        import pymupdf

        self.client.force_login(self.user)
        for tpl_id, _ in Resume.TEMPLATE_CHOICES:
            resp = self.client.get(reverse("resume_preview", args=[self.resume.pk]) + f"?template={tpl_id}")
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Rohan Verma")

        # PDF export multipage test
        pdf_resp = self.client.get(reverse("resume_download_pdf", args=[self.resume.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))
        with pymupdf.open(stream=pdf_resp.content, filetype="pdf") as pdf_doc:
            self.assertGreaterEqual(pdf_doc.page_count, 2)
            full_pdf_text = "\n".join(p.get_text("text") for p in pdf_doc)
            self.assertIn("Rohan Verma", full_pdf_text)

        # DOCX export test
        docx_resp = self.client.get(reverse("resume_download_docx", args=[self.resume.pk]))
        self.assertEqual(docx_resp.status_code, 200)
        doc = docx.Document(io.BytesIO(docx_resp.content))
        doc_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Rohan Verma", doc_text)
        self.assertIn("Company 1", doc_text)

    def test_exports_and_enhancement_ownership_protected(self):
        s = ResumeEnhancementSuggestion.objects.create(
            user=self.user,
            resume=self.resume,
            source_section="summary",
            original_text="old",
            suggested_text="new",
        )
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("resume_download_pdf", args=[self.resume.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("resume_download_docx", args=[self.resume.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("resume_templates", args=[self.resume.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("resume_enhance", args=[self.resume.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("suggestion_accept", args=[self.resume.pk, s.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("suggestion_reject", args=[self.resume.pk, s.pk])).status_code, 404)

    def test_htmx_and_full_page_fallback_on_resume_analyze(self):
        self.client.force_login(self.user)
        # Missing key returns failed analysis cleanly in both HTMX partial and full-page fallback
        with override_settings(GEMINI_API_KEY=""):
            htmx_resp = self.client.post(
                reverse("resume_analyze", args=[self.resume.pk]),
                {"provider": "gemini", "model": "gemini-3.5-flash", "target_job_description": ""},
                HTTP_HX_REQUEST="true",
            )
            self.assertEqual(htmx_resp.status_code, 200)
            self.assertContains(htmx_resp, "Failed")
            self.assertContains(htmx_resp, "missing_key")
            self.assertContains(htmx_resp, "Gemini API key is not configured on the server")

            full_resp = self.client.post(
                reverse("resume_analyze", args=[self.resume.pk]),
                {"provider": "gemini", "model": "gemini-3.5-flash", "target_job_description": ""},
            )
            latest = self.resume.analyses.order_by("-created_at").first()
            self.assertRedirects(full_resp, reverse("analysis_detail", args=[latest.pk]))

    def test_generate_improved_resume_and_pdf_from_analysis(self):
        analysis = ResumeAnalysis.objects.create(
            user=self.user,
            resume=self.resume,
            extracted_text="Rohan Verma\nBackend Developer\nBuilt Django internal tools.",
            overall_score=Decimal("70.00"),
            category_scores={
                "ats_readability": 70, "summary": 60, "skills": 75,
                "experience": 70, "projects": 70, "education": 75, "formatting": 70,
            },
            findings={
                "issues": [{"section": "Summary", "severity": "medium", "problem": "Brief summary", "recommendation": "Highlight Django backend work."}],
                "missing_information_questions": ["How many internal tools did you support?"],
            },
            provider="gemini",
            model="gemini-3.5-flash",
            status=ResumeAnalysis.STATUS_COMPLETED,
        )

        class MockImproveAdapter:
            def generate_json(self, prompt, model, timeout):
                return json.dumps(
                    {
                        "basics": {
                            "full_name": "Rohan Verma",
                            "headline": "Backend Developer",
                            "email": "rohan@example.com",
                            "summary": "Backend developer experienced in building Django internal tools supporting 3 teams.",
                        },
                        "experience": [
                            {
                                "company": "Acme",
                                "role": "Backend Developer",
                                "bullets": ["Built Django views and internal workflow tools supporting 3 teams."],
                            }
                        ],
                        "skills": [{"name": "Python"}, {"name": "Django"}],
                    }
                )

        with override_settings(GEMINI_API_KEY="test-key"):
            ok, env = generate_improved_resume_from_analysis(
                user=self.user,
                analysis=analysis,
                user_answers=[("How many internal tools did you support?", "Supported 3 internal teams.")],
                provider="gemini",
                model="gemini-3.5-flash",
                selected_template=Resume.TEMPLATE_PROFESSIONAL,
                adapter_override=MockImproveAdapter(),
            )
        self.assertTrue(ok)
        self.resume.refresh_from_db()
        self.assertEqual(self.resume.selected_template, Resume.TEMPLATE_PROFESSIONAL)
        self.assertIn("3 teams", self.resume.structured_content["basics"]["summary"])
        self.assertEqual(self.resume.versions.count(), 2)

        # Verify PDF export of improved resume works cleanly
        self.client.force_login(self.user)
        pdf_resp = self.client.get(reverse("resume_download_pdf", args=[self.resume.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))

    def test_uploaded_pdf_analysis_uses_full_extracted_text_not_only_basics(self):
        from apps.resumes.services.schema import resume_to_plain_text

        full_resume_text = (
            "Rishabh Kumar\n"
            "rishabhsahil2006@gmail.com | +91 9876543210\n"
            "SKILLS\n"
            "Python, Django, Flask, PostgreSQL, Redis, Docker\n"
            "PROJECTS\n"
            "CareerForge AI - Built resume analyzer, ATS scoring, and PDF generator in Django.\n"
            "EDUCATION\n"
            "B.Tech Computer Science Engineering (2026-2030)"
        )
        pdf_bytes = _make_sample_pdf_bytes(full_resume_text)
        pdf_file = SimpleUploadedFile("rishabh.pdf", pdf_bytes, content_type="application/pdf")
        parsed = parse_uploaded_resume(pdf_file)

        resume = Resume.objects.create(
            user=self.user,
            title="Uploaded PDF Full Text",
            source_type=Resume.SOURCE_PDF,
            extracted_raw_text=parsed["text"],
            structured_content=parsed["structured_content"],
        )
        # Basics alone exceed 30 chars, yet resume_to_plain_text MUST still preserve the full body
        plain = resume_to_plain_text(resume)
        self.assertIn("CareerForge AI", plain)
        self.assertIn("PostgreSQL", plain)

        captured_prompts = []

        class CapturingAdapter:
            def generate_json(self, prompt, model, timeout):
                captured_prompts.append(prompt)
                return json.dumps(
                    {
                        "overall_score": 82,
                        "score_explanation": "Strong technical background.",
                        "category_scores": {
                            "ats_readability": 85,
                            "summary": 75,
                            "skills": 90,
                            "experience": 75,
                            "projects": 88,
                            "education": 85,
                            "formatting": 80,
                        },
                        "strengths": ["Strong Django & backend projects"],
                        "issues": [],
                        "keyword_observations": ["Python", "Django"],
                        "missing_information_questions": [],
                    }
                )

        with override_settings(GROQ_API_KEY="test-key"):
            analysis = run_resume_analysis(
                user=self.user,
                resume=resume,
                provider="groq",
                model="openai/gpt-oss-120b",
                adapter_override=CapturingAdapter(),
            )
        self.assertEqual(analysis.status, ResumeAnalysis.STATUS_COMPLETED)
        self.assertIn("CareerForge AI", captured_prompts[0])
        self.assertIn("PostgreSQL", captured_prompts[0])

    def test_image_pdf_with_watermark_still_runs_ocr_and_vision_fallback_when_ocr_missing(self):
        from PIL import Image, ImageDraw
        import pymupdf

        img = Image.new("RGB", (1100, 420), "white")
        draw = ImageDraw.Draw(img)
        draw.text(
            (40, 40),
            "Ananya Verma - Django Engineer\nSkills: Python, Django, REST API, SQL\nBuilt Resume Screener app.",
            fill="black",
        )
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")

        doc = pymupdf.open()
        page = doc.new_page(width=1100, height=420)
        page.insert_image(page.rect, stream=img_buf.getvalue())
        # Simulate a 50+ char scanner watermark/footer inside an image-wrapped PDF
        page.insert_text((40, 400), "Scanned with MobilePDF Converter Pro • Page 1 of 1")
        watermarked_bytes = doc.tobytes()
        doc.close()

        f = SimpleUploadedFile("photo_resume.pdf", watermarked_bytes, content_type="application/pdf")
        parsed = parse_uploaded_resume(f)
        self.assertIn(parsed["extraction_method"], ("ocr", "hybrid_ocr", "gemini_vision", "hybrid_vision"))
        self.assertIn("Ananya", parsed["text"])

        # Simulate PaaS host without rapidocr_onnxruntime: must escalate to Gemini Vision cleanly
        with patch("apps.resumes.services.parsing._get_ocr_engine", side_effect=ImportError("no rapidocr")), patch(
            "apps.resumes.services.parsing._gemini_vision_pdf_extract",
            return_value="Ananya Verma\nSkills: Python, Django, SQL\nExperience: Backend Intern at Acme Labs.",
        ):
            f.seek(0)
            vision_parsed = parse_uploaded_resume(f)
            self.assertIn(vision_parsed["extraction_method"], ("gemini_vision", "hybrid_vision"))
            self.assertIn("Backend Intern", vision_parsed["text"])



