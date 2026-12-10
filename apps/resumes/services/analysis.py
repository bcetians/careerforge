"""
Resume analysis prompt, schema validation, and server-side weighted scoring.
Blueprint Section 7.4 & 8.2.
"""

from decimal import Decimal, ROUND_HALF_UP
from apps.ai_engine.services.manager import generate_structured
from apps.resumes.models import Resume, ResumeAnalysis
from apps.resumes.services.schema import resume_to_plain_text

ANALYSIS_WEIGHTS = {
    "ats_readability": Decimal("0.20"),
    "summary": Decimal("0.10"),
    "skills": Decimal("0.15"),
    "experience": Decimal("0.20"),
    "projects": Decimal("0.15"),
    "education": Decimal("0.10"),
    "formatting": Decimal("0.10"),
}

CATEGORY_LABELS = {
    "ats_readability": ("ATS & Readability", "20%"),
    "summary": ("Summary", "10%"),
    "skills": ("Skills", "15%"),
    "experience": ("Experience", "20%"),
    "projects": ("Projects", "15%"),
    "education": ("Education", "10%"),
    "formatting": ("Formatting", "10%"),
}

VALID_SEVERITIES = {"low", "medium", "high"}


def _clamp_score(val, field_name: str) -> Decimal:
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
        raise ValueError(f"Category score '{field_name}' must be a number between 0 and 100.")
    num = Decimal(str(val))
    if num < 0:
        num = Decimal("0")
    elif num > 100:
        num = Decimal("100")
    return num.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_weighted_overall_score(category_scores: dict[str, float | Decimal]) -> Decimal:
    """Compute overall score strictly server-side from Blueprint Section 7.4 weights."""
    total = Decimal("0.00")
    for key, weight in ANALYSIS_WEIGHTS.items():
        score = _clamp_score(category_scores[key], key)
        total += score * weight
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def validate_analysis_payload(raw: dict) -> tuple[dict, list[str]]:
    """Validate and normalise AI resume analysis JSON output."""
    warnings: list[str] = []
    raw_cats = raw.get("category_scores")
    if not isinstance(raw_cats, dict):
        raise ValueError("Analysis response is missing 'category_scores'.")

    validated_cats: dict[str, float] = {}
    for key in ANALYSIS_WEIGHTS:
        if key not in raw_cats:
            raise ValueError(f"Analysis response is missing category score '{key}'.")
        validated_cats[key] = float(_clamp_score(raw_cats[key], key))

    server_overall = compute_weighted_overall_score(validated_cats)

    raw_issues = raw.get("issues") or []
    if not isinstance(raw_issues, list):
        raw_issues = []
        warnings.append("Issues list had an unexpected format and was cleared.")

    validated_issues = []
    for item in raw_issues:
        if not isinstance(item, dict):
            continue
        severity = str(item.get("severity", "medium")).strip().lower()
        if severity not in VALID_SEVERITIES:
            severity = "medium"
        problem = str(item.get("problem", "")).strip()
        recommendation = str(item.get("recommendation", "")).strip()
        if problem or recommendation:
            validated_issues.append(
                {
                    "section": str(item.get("section", "General")).strip() or "General",
                    "severity": severity,
                    "problem": problem,
                    "evidence": str(item.get("evidence", "")).strip(),
                    "recommendation": recommendation,
                }
            )

    def _str_list(key: str) -> list[str]:
        val = raw.get(key) or []
        if not isinstance(val, list):
            return []
        return [str(x).strip() for x in val if str(x).strip()]

    validated = {
        "overall_score": float(server_overall),
        "score_explanation": str(raw.get("score_explanation", "")).strip(),
        "category_scores": validated_cats,
        "strengths": _str_list("strengths"),
        "issues": validated_issues,
        "keyword_observations": _str_list("keyword_observations"),
        "missing_information_questions": _str_list("missing_information_questions"),
    }
    return validated, warnings


def build_resume_analysis_prompt(resume_text: str, target_jd: str = "") -> str:
    jd_block = (
        f"\nOPTIONAL TARGET JOB DESCRIPTION:\n{target_jd.strip()[:4000]}\n"
        if target_jd.strip()
        else "\nNo specific target job description was provided; evaluate general clarity and role readiness.\n"
    )
    return f"""Analyze the following resume truthfully and return ONLY a JSON object matching this exact schema:
{{
  "overall_score": 0,
  "score_explanation": "Clear, constructive explanation noting this is an estimate.",
  "category_scores": {{
    "ats_readability": 0,
    "summary": 0,
    "skills": 0,
    "experience": 0,
    "projects": 0,
    "education": 0,
    "formatting": 0
  }},
  "strengths": ["..."],
  "issues": [
    {{
      "section": "Experience|Projects|Skills|Summary|Education|Formatting",
      "severity": "low|medium|high",
      "problem": "...",
      "evidence": "Direct quote or observation from the resume text",
      "recommendation": "Actionable improvement without inventing facts"
    }}
  ],
  "keyword_observations": ["..."],
  "missing_information_questions": ["Questions asking the user for real missing metrics or details"]
}}

STRICT RULES:
- Base every strength, issue, and evidence strictly on the resume text below.
- NEVER invent qualifications, employers, skills, awards, or numbers.
- If a bullet lacks measurable metrics, ask the user for the real metric in missing_information_questions instead of making one up.
- Each category score must be an integer or float from 0 to 100.
{jd_block}
RESUME TEXT:
{resume_text[:14000]}
"""


def run_resume_analysis(
    user,
    resume: Resume,
    provider: str | None = None,
    model: str | None = None,
    target_jd: str = "",
    adapter_override=None,
) -> ResumeAnalysis:
    """Execute resume analysis through the shared AI engine and persist the record."""
    text = resume_to_plain_text(resume)

    # Re-extract uploaded PDFs if stored extracted text was empty or incomplete (e.g., image PDF)
    if len(text.strip()) < 150 and resume.source_file:
        try:
            name_lower = (resume.source_file.name or "").lower()
            if name_lower.endswith(".pdf"):
                from apps.resumes.services.parsing import extract_basic_structure, extract_pdf_text_universal

                with resume.source_file.open("rb") as fh:
                    raw_pdf = fh.read()
                re_text, _ = extract_pdf_text_universal(raw_pdf)
                if len(re_text.strip()) > len(text.strip()):
                    resume.extracted_raw_text = re_text
                    if not (resume.structured_content or {}).get("experience") and not (
                        resume.structured_content or {}
                    ).get("skills"):
                        resume.structured_content = extract_basic_structure(re_text)
                    resume.save(update_fields=["extracted_raw_text", "structured_content", "updated_at"])
                    text = resume_to_plain_text(resume)
        except Exception:
            pass

    analysis = ResumeAnalysis.objects.create(
        user=user,
        resume=resume,
        target_job_description=target_jd.strip(),
        extracted_text=text,
        provider=(provider or ""),
        model=(model or ""),
        status=ResumeAnalysis.STATUS_PENDING,
    )

    if len(text.strip()) < 20:
        analysis.status = ResumeAnalysis.STATUS_FAILED
        analysis.error_category = "empty_content"
        analysis.error_message = (
            "There is not enough readable text in this resume to analyse. "
            "Edit your resume content or upload a text-based PDF/DOCX first."
        )
        analysis.save()
        return analysis

    prompt = build_resume_analysis_prompt(text, target_jd)
    envelope = generate_structured(
        prompt=prompt,
        schema=validate_analysis_payload,
        provider=provider,
        model=model,
        user=user,
        feature_key="resume_analysis",
        adapter_override=adapter_override,
    )

    analysis.provider = envelope["provider"]
    analysis.model = envelope["model"]

    if envelope["status"] == "success":
        result = envelope["result"]
        analysis.overall_score = Decimal(str(result["overall_score"]))
        analysis.category_scores = result["category_scores"]
        analysis.findings = {
            "score_explanation": result["score_explanation"],
            "strengths": result["strengths"],
            "issues": result["issues"],
            "keyword_observations": result["keyword_observations"],
            "missing_information_questions": result["missing_information_questions"],
            "warnings": envelope.get("warnings", []),
        }
        analysis.status = ResumeAnalysis.STATUS_COMPLETED
    else:
        analysis.status = ResumeAnalysis.STATUS_FAILED
        analysis.error_category = envelope["error_category"]
        analysis.error_message = envelope["error_message"]

    analysis.save()
    return analysis
