import json
from pathlib import Path
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.guest import workspace_access_required

from apps.ai_engine.catalog import get_provider_status_summary
from apps.ai_engine.services.manager import get_or_create_ai_settings
from apps.profiles.models import UserProfile
from apps.profiles.services import get_or_create_user_profile
from apps.resumes.forms import (
    ResumeAnalyzeForm,
    ResumeCreateForm,
    ResumeEditForm,
    ResumeUploadForm,
)
from apps.resumes.models import (
    Resume,
    ResumeAnalysis,
    ResumeEnhancementSuggestion,
    ResumeVersion,
)
from apps.resumes.services.analysis import CATEGORY_LABELS, run_resume_analysis
from apps.resumes.services.enhancement import (
    accept_suggestion,
    generate_enhancement_suggestions,
    generate_improved_resume_from_analysis,
    reject_suggestion,
)
from apps.resumes.services.export import (
    build_render_context,
    get_template_path,
    render_resume_docx_bytes,
    render_resume_pdf_bytes,
    safe_download_filename,
)
from apps.resumes.services.parsing import ResumeParsingError, parse_uploaded_resume
from apps.resumes.services.schema import (
    DEFAULT_SECTION_ORDER,
    TEMPLATE_DESCRIPTIONS,
    build_resume_content_from_profile,
    create_resume_version,
    empty_resume_content,
    normalize_resume_content,
)


@workspace_access_required
def resume_list_view(request):
    """Paginated list of resumes owned by the authenticated user."""
    queryset = Resume.objects.filter(user=request.user).order_by("-updated_at", "-id")
    paginator = Paginator(queryset, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "resumes/resume_list.html",
        {
            "page_obj": page_obj,
            "resumes": page_obj.object_list,
        },
    )


@workspace_access_required
def resume_create_view(request):
    """Create a structured resume from the user's saved profile or blank."""
    if request.method == "POST":
        form = ResumeCreateForm(request.POST)
        if form.is_valid():
            mode = form.cleaned_data["source_mode"]
            if mode == "from_profile":
                content = build_resume_content_from_profile(request.user)
                source_type = Resume.SOURCE_PROFILE
                summary = "Initial draft generated from saved Career Profile"
            else:
                content = empty_resume_content()
                source_type = Resume.SOURCE_MANUAL
                summary = "Initial blank resume draft"

            resume = Resume.objects.create(
                user=request.user,
                title=form.cleaned_data["title"].strip(),
                source_type=source_type,
                structured_content=content,
                selected_template=form.cleaned_data["selected_template"],
            )
            create_resume_version(resume, change_summary=summary)
            messages.success(request, f'Resume "{resume.title}" created.')
            return redirect("resume_detail", pk=resume.pk)
    else:
        form = ResumeCreateForm()

    return render(request, "resumes/resume_create.html", {"form": form})


@workspace_access_required
def resume_detail_view(request, pk: int):
    """View resume overview, version history, and actions."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    content = normalize_resume_content(resume.structured_content)
    versions = resume.versions.all()[:20]
    analyses = (
        resume.analyses.order_by("-created_at")[:10]
        if hasattr(resume, "analyses")
        else []
    )
    return render(
        request,
        "resumes/resume_detail.html",
        {
            "resume": resume,
            "content": content,
            "versions": versions,
            "analyses": analyses,
            "templates": TEMPLATE_DESCRIPTIONS,
        },
    )


@workspace_access_required
def resume_edit_view(request, pk: int):
    """Structured editor for resume basics, sections, template, and saving versions."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    if request.method == "POST":
        form = ResumeEditForm(request.POST, resume=resume)
        if form.is_valid():
            resume.title = form.cleaned_data["title"].strip()
            resume.selected_template = form.cleaned_data["selected_template"]
            resume.status = form.cleaned_data["status"]
            resume.structured_content = form.build_normalized_content(resume.structured_content)
            resume.save()
            note = form.cleaned_data.get("change_summary", "").strip() or "Saved structured edits"
            create_resume_version(resume, change_summary=note)
            messages.success(request, "Resume saved and a new version snapshot was recorded.")
            return redirect("resume_detail", pk=resume.pk)
    else:
        form = ResumeEditForm(resume=resume)

    normalized = normalize_resume_content(resume.structured_content)
    return render(
        request,
        "resumes/resume_edit.html",
        {
            "resume": resume,
            "form": form,
            "structured_json": json.dumps(normalized),
        },
    )


@workspace_access_required
def resume_delete_view(request, pk: int):
    """Confirm and delete an owned resume (without touching user's profile)."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    if request.method == "POST":
        title = resume.title
        if resume.source_file:
            resume.source_file.delete(save=False)
        resume.delete()
        messages.success(request, f'Resume "{title}" deleted.')
        return redirect("resume_list")
    return render(request, "resumes/resume_confirm_delete.html", {"resume": resume})


@workspace_access_required
@require_POST
def resume_version_restore_view(request, pk: int, version_pk: int):
    """Restore an older version snapshot into the resume as a new version."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    version = get_object_or_404(ResumeVersion, pk=version_pk, resume=resume)
    resume.structured_content = normalize_resume_content(version.content_snapshot)
    resume.save(update_fields=["structured_content", "updated_at"])
    create_resume_version(resume, change_summary=f"Restored from v{version.version_number}")
    messages.success(request, f"Restored content from version v{version.version_number}.")
    return redirect("resume_detail", pk=resume.pk)


@workspace_access_required
def resume_preview_view(request, pk: int):
    """Render the resume using the selected (or query-overridden) template."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    requested_tpl = request.GET.get("template", "").strip()
    valid_templates = {choice[0] for choice in Resume.TEMPLATE_CHOICES}
    active_template = requested_tpl if requested_tpl in valid_templates else resume.selected_template

    sheet_template = get_template_path(active_template)
    render_ctx = build_render_context(resume, template_id=active_template, for_pdf=False)
    render_ctx["sheet_template"] = sheet_template
    render_ctx["templates"] = TEMPLATE_DESCRIPTIONS

    if getattr(request, "htmx", False):
        return render(request, sheet_template, render_ctx)
    return render(request, "resumes/resume_preview.html", render_ctx)


@workspace_access_required
def resume_templates_view(request, pk: int):
    """Template gallery and styling/section-order customization."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    valid_templates = {choice[0] for choice in Resume.TEMPLATE_CHOICES}

    if request.method == "POST":
        tpl = request.POST.get("selected_template", "").strip()
        if tpl in valid_templates:
            resume.selected_template = tpl
        font = request.POST.get("font_choice", "sans").strip()
        if font in {"sans", "serif", "mono"}:
            resume.font_choice = font
        accent = request.POST.get("accent_color", "").strip()
        if accent.startswith("#") and len(accent) == 7:
            resume.accent_color = accent
        resume.include_photo = request.POST.get("include_photo") == "on"

        raw_order = request.POST.get("section_order", "").strip()
        if raw_order:
            ordered = [s.strip() for s in raw_order.split(",") if s.strip() in DEFAULT_SECTION_ORDER]
            if ordered:
                resume.section_order = ordered + [s for s in DEFAULT_SECTION_ORDER if s not in ordered]

        resume.save()
        messages.success(request, f'Applied "{resume.get_selected_template_display()}" template settings.')
        return redirect("resume_preview", pk=resume.pk)

    current_order = resume.section_order if resume.section_order else DEFAULT_SECTION_ORDER
    return render(
        request,
        "resumes/resume_templates.html",
        {
            "resume": resume,
            "templates": TEMPLATE_DESCRIPTIONS,
            "section_order_csv": ",".join(current_order),
        },
    )


@workspace_access_required
def resume_enhance_view(request, pk: int):
    """Generate and review before/after AI rewrite suggestions without overwriting source."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    ai_prefs = get_or_create_ai_settings(request.user)

    if request.method == "POST":
        provider = request.POST.get("provider", "").strip() or ai_prefs.default_provider
        model = request.POST.get("model", "").strip() or None
        created, envelope = generate_enhancement_suggestions(
            user=request.user,
            resume=resume,
            provider=provider,
            model=model,
        )
        if envelope["status"] == "success":
            messages.success(request, f"Generated {len(created)} reviewable suggestions.")
        else:
            messages.error(request, envelope["error_message"])
        return redirect("resume_enhance", pk=resume.pk)

    suggestions = resume.suggestions.all()
    from apps.ai_engine.forms import all_model_choices, provider_models_json

    return render(
        request,
        "resumes/resume_enhance.html",
        {
            "resume": resume,
            "suggestions": suggestions,
            "provider_status": get_provider_status_summary(),
            "default_provider": ai_prefs.default_provider,
            "model_choices": all_model_choices(),
            "provider_models_json": provider_models_json(),
        },
    )


@workspace_access_required
@require_POST
def suggestion_accept_view(request, pk: int, suggestion_pk: int):
    """Explicitly accept (and optionally edit) a suggestion, creating a new resume version."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    suggestion = get_object_or_404(
        ResumeEnhancementSuggestion,
        pk=suggestion_pk,
        resume=resume,
        user=request.user,
    )
    edited = request.POST.get("edited_text")
    matched = accept_suggestion(suggestion, edited_text=edited)
    if getattr(request, "htmx", False):
        return render(request, "resumes/partials/suggestion_card.html", {"resume": resume, "s": suggestion})
    if matched:
        messages.success(request, "Suggestion applied and a new resume version was saved.")
    else:
        messages.info(request, "Suggestion marked accepted and a version snapshot was saved. Check the editor if further formatting is needed.")
    return redirect("resume_enhance", pk=resume.pk)


@workspace_access_required
@require_POST
def suggestion_reject_view(request, pk: int, suggestion_pk: int):
    """Explicitly reject a rewrite suggestion without altering the resume."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    suggestion = get_object_or_404(
        ResumeEnhancementSuggestion,
        pk=suggestion_pk,
        resume=resume,
        user=request.user,
    )
    reject_suggestion(suggestion)
    if getattr(request, "htmx", False):
        return render(request, "resumes/partials/suggestion_card.html", {"resume": resume, "s": suggestion})
    messages.info(request, "Suggestion rejected.")
    return redirect("resume_enhance", pk=resume.pk)


@workspace_access_required
def resume_download_pdf_view(request, pk: int):
    """Generate and serve an ownership-protected multipage PDF export."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    requested_tpl = request.GET.get("template", "").strip() or None
    pdf_bytes, _ = render_resume_pdf_bytes(resume, template_id=requested_tpl)
    filename = safe_download_filename(resume.title, "pdf")
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@workspace_access_required
def resume_download_docx_view(request, pk: int):
    """Generate and serve an ownership-protected editable DOCX export."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    requested_tpl = request.GET.get("template", "").strip() or None
    docx_bytes = render_resume_docx_bytes(resume, template_id=requested_tpl)
    filename = safe_download_filename(resume.title, "docx")
    response = HttpResponse(
        docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _analysis_context(analysis: ResumeAnalysis) -> dict:
    """Build display-ready category score breakdown for an analysis record."""
    from apps.ai_engine.forms import all_model_choices, provider_models_json

    breakdown = []
    raw_scores = analysis.category_scores or {}
    for key, (label, weight_label) in CATEGORY_LABELS.items():
        if key in raw_scores:
            breakdown.append(
                {
                    "key": key,
                    "label": label,
                    "weight": weight_label,
                    "score": raw_scores[key],
                }
            )
    return {
        "analysis": analysis,
        "resume": analysis.resume,
        "breakdown": breakdown,
        "findings": analysis.findings or {},
        "template_choices": Resume.TEMPLATE_CHOICES,
        "model_choices": all_model_choices(),
        "provider_models_json": provider_models_json(),
    }


@workspace_access_required
def resume_upload_view(request):
    """Upload a PDF or DOCX resume, validate it securely, and extract text."""
    if request.method == "POST":
        form = ResumeUploadForm(request.POST, request.FILES)
        if form.is_valid():
            uploaded = form.cleaned_data["file"]
            try:
                parsed = parse_uploaded_resume(uploaded)
            except ResumeParsingError as exc:
                form.add_error("file", str(exc))
            else:
                raw_title = (form.cleaned_data.get("title") or "").strip()
                if not raw_title:
                    raw_title = Path(getattr(uploaded, "name", "Uploaded Resume")).stem[:160] or "Uploaded Resume"

                resume = Resume.objects.create(
                    user=request.user,
                    title=raw_title,
                    source_type=parsed["source_type"],
                    source_file=uploaded,
                    extracted_raw_text=parsed["text"],
                    structured_content=parsed["structured_content"],
                )
                create_resume_version(resume, change_summary="Uploaded source document")

                profile = get_or_create_user_profile(request.user)
                if profile.onboarding_status == UserProfile.ONBOARDING_PENDING:
                    profile.onboarding_status = UserProfile.ONBOARDING_EXISTING
                    profile.save(update_fields=["onboarding_status", "updated_at"])

                if parsed.get("extraction_method") in ("ocr", "hybrid_ocr"):
                    messages.success(
                        request,
                        f'Uploaded "{resume.title}" and extracted text automatically using OCR.',
                    )
                elif parsed.get("extraction_method") in ("gemini_vision", "hybrid_vision"):
                    messages.success(
                        request,
                        f'Uploaded "{resume.title}" and extracted text using AI Vision.',
                    )
                else:
                    messages.success(request, f'Uploaded "{resume.title}" and extracted text successfully.')
                return redirect("resume_analyze", pk=resume.pk)
    else:
        form = ResumeUploadForm()

    return render(
        request,
        "resumes/resume_upload.html",
        {
            "form": form,
            "provider_status": get_provider_status_summary(),
        },
    )


@workspace_access_required
def resume_analyze_view(request, pk: int):
    """Run AI analysis on a resume (supports HTMX partial and full-page fallback)."""
    resume = get_object_or_404(Resume, pk=pk, user=request.user)
    ai_prefs = get_or_create_ai_settings(request.user)

    if request.method == "POST":
        form = ResumeAnalyzeForm(request.POST)
        if form.is_valid():
            analysis = run_resume_analysis(
                user=request.user,
                resume=resume,
                provider=form.cleaned_data["provider"],
                model=(form.cleaned_data.get("model") or "").strip() or None,
                target_jd=form.cleaned_data.get("target_job_description") or "",
            )
            if getattr(request, "htmx", False):
                return render(request, "resumes/partials/analysis_result.html", _analysis_context(analysis))
            if analysis.status == ResumeAnalysis.STATUS_COMPLETED:
                messages.success(request, "Resume analysis completed.")
            else:
                messages.error(request, analysis.error_message or "Analysis failed.")
            return redirect("analysis_detail", pk=analysis.pk)
        if getattr(request, "htmx", False):
            return render(
                request,
                "resumes/partials/analysis_form.html",
                {
                    "resume": resume,
                    "form": form,
                    "provider_status": get_provider_status_summary(),
                },
            )
    else:
        form = ResumeAnalyzeForm(
            initial={
                "provider": ai_prefs.default_provider,
                "model": ai_prefs.default_model,
            }
        )

    latest_analysis = resume.analyses.order_by("-created_at").first()
    return render(
        request,
        "resumes/resume_analyze.html",
        {
            "resume": resume,
            "form": form,
            "provider_status": get_provider_status_summary(),
            "latest_analysis": latest_analysis,
        },
    )


@workspace_access_required
def analysis_detail_view(request, pk: int):
    """View a persisted resume analysis with category breakdown and findings."""
    analysis = get_object_or_404(
        ResumeAnalysis.objects.select_related("resume"),
        pk=pk,
        user=request.user,
    )
    return render(request, "resumes/analysis_detail.html", _analysis_context(analysis))


@workspace_access_required
def analysis_history_view(request):
    """Paginated list of all resume analyses owned by the authenticated user."""
    qs = ResumeAnalysis.objects.filter(user=request.user).select_related("resume").order_by("-created_at", "-id")
    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "resumes/analysis_history.html",
        {
            "page_obj": page_obj,
            "analyses": page_obj.object_list,
        },
    )


@workspace_access_required
@require_POST
def analysis_retry_view(request, pk: int):
    """Re-run a resume analysis with the same resume, provider, model, and target JD."""
    previous = get_object_or_404(
        ResumeAnalysis.objects.select_related("resume"),
        pk=pk,
        user=request.user,
    )
    new_analysis = run_resume_analysis(
        user=request.user,
        resume=previous.resume,
        provider=previous.provider or None,
        model=previous.model or None,
        target_jd=previous.target_job_description,
    )
    if new_analysis.status == ResumeAnalysis.STATUS_COMPLETED:
        messages.success(request, "Retry completed successfully.")
    else:
        messages.error(request, new_analysis.error_message or "Retry failed.")
    return redirect("analysis_detail", pk=new_analysis.pk)


@workspace_access_required
@require_POST
def analysis_improve_resume_view(request, pk: int):
    """
    Generate an improved structured resume from an analysis review + optional user answers,
    save a new version snapshot, and optionally stream the improved PDF immediately.
    """
    analysis = get_object_or_404(
        ResumeAnalysis.objects.select_related("resume"),
        pk=pk,
        user=request.user,
    )
    findings = analysis.findings or {}
    questions = findings.get("missing_information_questions") or []
    user_answers = []
    for idx, q in enumerate(questions, start=1):
        ans = (request.POST.get(f"question_answer_{idx}") or "").strip()
        if ans:
            user_answers.append((str(q), ans))

    additional_notes = (request.POST.get("additional_notes") or "").strip()
    provider = (request.POST.get("provider") or analysis.provider or "").strip() or None
    model = (request.POST.get("model") or "").strip() or None
    selected_template = (request.POST.get("selected_template") or "").strip() or None
    action_mode = (request.POST.get("action_mode") or "preview").strip()

    ok, envelope = generate_improved_resume_from_analysis(
        user=request.user,
        analysis=analysis,
        user_answers=user_answers,
        additional_notes=additional_notes,
        provider=provider,
        model=model,
        selected_template=selected_template,
    )
    if not ok:
        messages.error(request, envelope.get("error_message") or "Could not generate improved resume.")
        return redirect("analysis_detail", pk=analysis.pk)

    resume = analysis.resume
    if action_mode == "download_pdf":
        pdf_bytes, _ = render_resume_pdf_bytes(resume, template_id=resume.selected_template)
        filename = safe_download_filename(f"{resume.title}_improved", "pdf")
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    messages.success(request, "Improved resume generated and saved as a new version! You can preview or download PDF/DOCX below.")
    return redirect("resume_preview", pk=resume.pk)
