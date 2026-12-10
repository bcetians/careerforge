"""
Resume content schema validation, normalization, and profile builder.
Implements Blueprint Section 5.2 and truth-first profile generation.
"""

from copy import deepcopy
from django.db import transaction
from apps.profiles.services import get_or_create_user_profile
from apps.resumes.models import Resume, ResumeVersion

BASICS_KEYS = (
    "full_name",
    "headline",
    "email",
    "phone",
    "location",
    "website",
    "github",
    "linkedin",
    "summary",
)

LIST_SECTION_KEYS = (
    "education",
    "experience",
    "projects",
    "skills",
    "certifications",
    "achievements",
    "volunteering",
    "publications",
    "languages",
)

DEFAULT_SECTION_ORDER = [
    "summary",
    "education",
    "experience",
    "projects",
    "skills",
    "certifications",
    "achievements",
    "volunteering",
    "publications",
    "languages",
]

TEMPLATE_DESCRIPTIONS = [
    {
        "id": Resume.TEMPLATE_MODERN_MINIMAL,
        "name": "Modern Minimal",
        "summary": "Single-column, typography-led, generous whitespace and clear section hierarchy.",
    },
    {
        "id": Resume.TEMPLATE_PROFESSIONAL,
        "name": "Professional",
        "summary": "Conservative, business-friendly layout designed for rapid recruiter scanning.",
    },
    {
        "id": Resume.TEMPLATE_DEVELOPER,
        "name": "Developer",
        "summary": "Highlights projects, technologies, repository links, and technical skills.",
    },
    {
        "id": Resume.TEMPLATE_ACADEMIC,
        "name": "Academic",
        "summary": "Prioritises education, research, publications, and academic achievements.",
    },
    {
        "id": Resume.TEMPLATE_CREATIVE,
        "name": "Creative",
        "summary": "Controlled accent bar and crisp visual hierarchy while remaining ATS-readable.",
    },
    {
        "id": Resume.TEMPLATE_CLASSIC,
        "name": "Classic",
        "summary": "Traditional, print-friendly centered header and ruled section dividers.",
    },
]


def empty_resume_content() -> dict:
    """Return an empty resume structure matching Blueprint Section 5.2."""
    return {
        "basics": {k: "" for k in BASICS_KEYS},
        **{k: [] for k in LIST_SECTION_KEYS},
    }


def _clean_str(val) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _clean_bullets(items) -> list[str]:
    if isinstance(items, str):
        return [line.strip("•- \t") for line in items.splitlines() if line.strip("•- \t")]
    if isinstance(items, list):
        return [_clean_str(x) for x in items if _clean_str(x)]
    return []


def normalize_resume_content(raw) -> dict:
    """
    Validate and normalise arbitrary JSON/dict into the canonical Section 5.2 schema.
    Never trusts AI or user-submitted shapes blindly.
    """
    result = empty_resume_content()
    if not isinstance(raw, dict):
        return result

    raw_basics = raw.get("basics")
    if isinstance(raw_basics, dict):
        for k in BASICS_KEYS:
            result["basics"][k] = _clean_str(raw_basics.get(k, ""))

    # Normalize structured list sections
    for edu in raw.get("education") or []:
        if isinstance(edu, dict):
            item = {
                "institution": _clean_str(edu.get("institution")),
                "degree": _clean_str(edu.get("degree")),
                "field_of_study": _clean_str(edu.get("field_of_study")),
                "location": _clean_str(edu.get("location")),
                "start_date": _clean_str(edu.get("start_date")),
                "end_date": _clean_str(edu.get("end_date")),
                "grade": _clean_str(edu.get("grade")),
                "description": _clean_str(edu.get("description")),
            }
            if any(item.values()):
                result["education"].append(item)

    for exp in raw.get("experience") or []:
        if isinstance(exp, dict):
            item = {
                "company": _clean_str(exp.get("company")),
                "role": _clean_str(exp.get("role")),
                "employment_type": _clean_str(exp.get("employment_type")),
                "location": _clean_str(exp.get("location")),
                "start_date": _clean_str(exp.get("start_date")),
                "end_date": _clean_str(exp.get("end_date")),
                "description": _clean_str(exp.get("description")),
                "bullets": _clean_bullets(exp.get("bullets") or exp.get("achievements") or []),
            }
            if item["company"] or item["role"] or item["description"] or item["bullets"]:
                result["experience"].append(item)

    for proj in raw.get("projects") or []:
        if isinstance(proj, dict):
            item = {
                "title": _clean_str(proj.get("title")),
                "role": _clean_str(proj.get("role")),
                "technologies": _clean_str(proj.get("technologies")),
                "project_url": _clean_str(proj.get("project_url")),
                "start_date": _clean_str(proj.get("start_date")),
                "end_date": _clean_str(proj.get("end_date")),
                "description": _clean_str(proj.get("description")),
                "bullets": _clean_bullets(proj.get("bullets") or proj.get("outcomes") or []),
            }
            if item["title"] or item["description"] or item["bullets"]:
                result["projects"].append(item)

    for sk in raw.get("skills") or []:
        if isinstance(sk, dict):
            name = _clean_str(sk.get("name"))
            if name:
                result["skills"].append(
                    {
                        "name": name,
                        "category": _clean_str(sk.get("category")) or "Technical",
                        "proficiency": _clean_str(sk.get("proficiency")),
                    }
                )
        elif isinstance(sk, str) and sk.strip():
            result["skills"].append({"name": sk.strip(), "category": "Technical", "proficiency": ""})

    for cert in raw.get("certifications") or []:
        if isinstance(cert, dict):
            item = {
                "name": _clean_str(cert.get("name")),
                "issuer": _clean_str(cert.get("issuer")),
                "issue_date": _clean_str(cert.get("issue_date")),
                "credential_url": _clean_str(cert.get("credential_url")),
            }
            if item["name"]:
                result["certifications"].append(item)

    for simple_list_key in ("achievements", "volunteering", "publications", "languages"):
        raw_items = raw.get(simple_list_key) or []
        if isinstance(raw_items, str):
            raw_items = [line for line in raw_items.splitlines() if line.strip()]
        if isinstance(raw_items, list):
            for entry in raw_items:
                if isinstance(entry, dict):
                    text = _clean_str(entry.get("title") or entry.get("name") or entry.get("text"))
                else:
                    text = _clean_str(entry)
                if text:
                    result[simple_list_key].append(text)

    return result


def _fmt_date(d) -> str:
    return d.strftime("%b %Y") if d else ""


def build_resume_content_from_profile(user) -> dict:
    """
    Generate structured resume content strictly from saved user profile records.
    Never fabricates qualifications, skills, or numbers.
    """
    profile = get_or_create_user_profile(user)
    full_name = user.get_full_name().strip() or user.username

    data = empty_resume_content()
    data["basics"] = {
        "full_name": full_name,
        "headline": profile.headline.strip(),
        "email": (user.email or "").strip(),
        "phone": profile.phone.strip(),
        "location": profile.location.strip(),
        "website": profile.website.strip() or profile.portfolio_url.strip(),
        "github": profile.github_url.strip(),
        "linkedin": profile.linkedin_url.strip(),
        "summary": profile.summary.strip(),
    }

    for edu in user.educations.all():
        data["education"].append(
            {
                "institution": edu.institution,
                "degree": edu.degree,
                "field_of_study": edu.field_of_study,
                "location": edu.location,
                "start_date": _fmt_date(edu.start_date),
                "end_date": "Present" if edu.is_current else _fmt_date(edu.end_date),
                "grade": edu.grade,
                "description": edu.description,
            }
        )

    for exp in user.experiences.all():
        bullets = _clean_bullets(exp.achievements)
        data["experience"].append(
            {
                "company": exp.company,
                "role": exp.role,
                "employment_type": exp.get_employment_type_display() if exp.employment_type else "",
                "location": exp.location,
                "start_date": _fmt_date(exp.start_date),
                "end_date": "Present" if exp.is_current else _fmt_date(exp.end_date),
                "description": exp.description,
                "bullets": bullets,
            }
        )

    for proj in user.projects.all():
        bullets = _clean_bullets(proj.outcomes)
        data["projects"].append(
            {
                "title": proj.title,
                "role": proj.role,
                "technologies": proj.technologies,
                "project_url": proj.project_url,
                "start_date": _fmt_date(proj.start_date),
                "end_date": _fmt_date(proj.end_date),
                "description": proj.description,
                "bullets": bullets,
            }
        )

    for sk in user.skills.all():
        data["skills"].append(
            {
                "name": sk.name,
                "category": sk.category or "Technical",
                "proficiency": sk.proficiency,
            }
        )

    for cert in user.certifications.all():
        data["certifications"].append(
            {
                "name": cert.name,
                "issuer": cert.issuer,
                "issue_date": _fmt_date(cert.issue_date),
                "credential_url": cert.credential_url,
            }
        )

    return normalize_resume_content(data)


@transaction.atomic
def create_resume_version(resume: Resume, change_summary: str = "Saved edits") -> ResumeVersion:
    """Create a numbered immutable snapshot of the resume's structured_content."""
    latest = resume.versions.order_by("-version_number").first()
    next_number = (latest.version_number + 1) if latest else 1
    normalized = normalize_resume_content(resume.structured_content)
    return ResumeVersion.objects.create(
        resume=resume,
        version_number=next_number,
        content_snapshot=deepcopy(normalized),
        change_summary=change_summary[:255],
    )


def resume_to_plain_text(resume: Resume) -> str:
    """Convert structured_content (or extracted_raw_text) into readable plain text for AI/matching."""
    content = normalize_resume_content(resume.structured_content)
    lines = []
    basics = content["basics"]
    if basics.get("full_name"):
        lines.append(basics["full_name"])
    if basics.get("headline"):
        lines.append(basics["headline"])
    contact_parts = [basics.get(k) for k in ("email", "phone", "location", "github", "linkedin", "website") if basics.get(k)]
    if contact_parts:
        lines.append(" | ".join(contact_parts))
    if basics.get("summary"):
        lines.append(f"\nSUMMARY\n{basics['summary']}")

    if content["experience"]:
        lines.append("\nEXPERIENCE")
        for exp in content["experience"]:
            header = f"{exp.get('role', '')} - {exp.get('company', '')}".strip(" -")
            dates = f"{exp.get('start_date', '')} - {exp.get('end_date', '')}".strip(" -")
            lines.append(f"{header} ({dates})" if dates else header)
            if exp.get("description"):
                lines.append(exp["description"])
            for b in exp.get("bullets", []):
                lines.append(f"- {b}")

    if content["projects"]:
        lines.append("\nPROJECTS")
        for proj in content["projects"]:
            lines.append(f"{proj.get('title', '')} [{proj.get('technologies', '')}]".strip())
            if proj.get("description"):
                lines.append(proj["description"])
            for b in proj.get("bullets", []):
                lines.append(f"- {b}")

    if content["education"]:
        lines.append("\nEDUCATION")
        for edu in content["education"]:
            lines.append(f"{edu.get('degree', '')} {edu.get('field_of_study', '')} - {edu.get('institution', '')}".strip())

    if content["skills"]:
        lines.append("\nSKILLS")
        lines.append(", ".join(s["name"] for s in content["skills"] if s.get("name")))

    if content["certifications"]:
        lines.append("\nCERTIFICATIONS")
        for c in content["certifications"]:
            lines.append(f"{c.get('name', '')} ({c.get('issuer', '')})".strip())

    for key in ("achievements", "volunteering", "publications", "languages"):
        if content[key]:
            lines.append(f"\n{key.upper()}")
            for entry in content[key]:
                lines.append(f"- {entry}")

    combined = "\n".join(lines).strip()
    raw_text = (resume.extracted_raw_text or "").strip()
    has_structured_body = bool(
        basics.get("summary")
        or content["experience"]
        or content["projects"]
        or content["education"]
        or content["skills"]
        or content["certifications"]
        or content["achievements"]
    )
    if raw_text and (not has_structured_body or len(combined) < 30):
        return raw_text
    return combined
