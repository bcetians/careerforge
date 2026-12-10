"""
Server-side PDF and DOCX export for CareerForge AI resumes.
Uses WeasyPrint when OS dependencies are available, with xhtml2pdf + ReportLab
fallback for Windows/environments without GTK3/Pango.
"""

import base64
import io
import re
from pathlib import Path
from django.template.loader import render_to_string

from apps.resumes.models import Resume
from apps.resumes.services.schema import DEFAULT_SECTION_ORDER, normalize_resume_content

TEMPLATE_FILE_MAP = {
    Resume.TEMPLATE_MODERN_MINIMAL: "resumes/pdf_templates/modern_minimal.html",
    Resume.TEMPLATE_PROFESSIONAL: "resumes/pdf_templates/professional.html",
    Resume.TEMPLATE_DEVELOPER: "resumes/pdf_templates/developer.html",
    Resume.TEMPLATE_ACADEMIC: "resumes/pdf_templates/academic.html",
    Resume.TEMPLATE_CREATIVE: "resumes/pdf_templates/creative.html",
    Resume.TEMPLATE_CLASSIC: "resumes/pdf_templates/classic.html",
}

FONT_CSS_MAP = {
    "sans": "Helvetica, Arial, sans-serif",
    "serif": "Georgia, 'Times New Roman', serif",
    "mono": "Consolas, 'Courier New', monospace",
}


def safe_download_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", (title or "resume").strip()).strip("_.")
    if not slug:
        slug = "resume"
    return f"{slug[:80]}.{ext.lstrip('.')}"


def get_template_path(template_id: str) -> str:
    return TEMPLATE_FILE_MAP.get(template_id, TEMPLATE_FILE_MAP[Resume.TEMPLATE_MODERN_MINIMAL])


def get_ordered_sections(resume: Resume, template_id: str) -> list[str]:
    """Return section keys in user-customized or template-default order."""
    custom = resume.section_order if isinstance(resume.section_order, list) else []
    valid = [s for s in custom if s in DEFAULT_SECTION_ORDER]
    if valid:
        # Append any remaining sections not explicitly listed
        return valid + [s for s in DEFAULT_SECTION_ORDER if s not in valid]

    if template_id == Resume.TEMPLATE_DEVELOPER:
        return ["summary", "skills", "projects", "experience", "education", "certifications", "achievements", "volunteering", "publications", "languages"]
    if template_id == Resume.TEMPLATE_ACADEMIC:
        return ["summary", "education", "publications", "projects", "experience", "achievements", "skills", "certifications", "volunteering", "languages"]
    return list(DEFAULT_SECTION_ORDER)


def _get_photo_data_uri(resume: Resume) -> str:
    if not resume.include_photo:
        return ""
    profile = getattr(resume.user, "profile", None)
    if not profile or not profile.photo:
        return ""
    try:
        with profile.photo.open("rb") as f:
            raw = f.read()
        ext = Path(profile.photo.name).suffix.lower().lstrip(".")
        mime = "jpeg" if ext in ("jpg", "jpeg") else ("webp" if ext == "webp" else "png")
        encoded = base64.b64encode(raw).decode("ascii")
        return f"data:image/{mime};base64,{encoded}"
    except OSError:
        return ""


def build_render_context(resume: Resume, template_id: str | None = None, for_pdf: bool = False) -> dict:
    active_template = template_id if template_id in TEMPLATE_FILE_MAP else resume.selected_template
    if active_template not in TEMPLATE_FILE_MAP:
        active_template = Resume.TEMPLATE_MODERN_MINIMAL
    content = normalize_resume_content(resume.structured_content)
    accent = resume.accent_color if re.match(r"^#[0-9a-fA-F]{6}$", resume.accent_color or "") else "#356b8c"
    font_css = FONT_CSS_MAP.get(resume.font_choice, FONT_CSS_MAP["sans"])
    return {
        "resume": resume,
        "content": content,
        "active_template": active_template,
        "section_order": get_ordered_sections(resume, active_template),
        "accent_color": accent,
        "font_css": font_css,
        "for_pdf": for_pdf,
        "photo_data_uri": _get_photo_data_uri(resume) if for_pdf else "",
    }


def render_resume_pdf_bytes(resume: Resume, template_id: str | None = None) -> tuple[bytes, str]:
    """
    Generate multipage PDF bytes server-side.
    Returns (pdf_bytes, engine_used).
    """
    ctx = build_render_context(resume, template_id=template_id, for_pdf=True)
    sheet_html = render_to_string(get_template_path(ctx["active_template"]), ctx)
    full_html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    @page {{
      size: A4;
      margin: 13mm 15mm;
    }}
    body {{
      margin: 0;
      padding: 0;
      font-family: {ctx['font_css']};
      color: #1d2939;
      font-size: 9.8pt;
      line-height: 1.45;
    }}
    a {{
      color: {ctx['accent_color']};
      text-decoration: none;
    }}
    ul {{
      margin-top: 3px;
      margin-bottom: 0;
    }}
    .resume-entry {{
      page-break-inside: avoid;
      break-inside: avoid;
    }}
  </style>
</head>
<body>
{sheet_html}
</body>
</html>"""

    # 1. Try WeasyPrint if host OS libraries (GTK/Pango) are installed
    try:
        import weasyprint  # type: ignore

        pdf_bytes = weasyprint.HTML(string=full_html).write_pdf()
        if pdf_bytes:
            return pdf_bytes, "weasyprint"
    except Exception:
        pass

    # 2. Pure-Python fallback via xhtml2pdf
    try:
        from xhtml2pdf import pisa

        buf = io.BytesIO()
        pisa_status = pisa.CreatePDF(io.StringIO(full_html), dest=buf, encoding="utf-8")
        if not pisa_status.err and buf.getvalue():
            return buf.getvalue(), "xhtml2pdf"
    except Exception:
        pass

    # 3. Guaranteed ReportLab fallback
    return _render_reportlab_fallback(ctx["content"], resume.title), "reportlab"


def _render_reportlab_fallback(content: dict, title: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=44, rightMargin=44, topMargin=44, bottomMargin=44)
    styles = getSampleStyleSheet()
    story = []

    basics = content["basics"]
    story.append(Paragraph(basics.get("full_name") or title, styles["Title"]))
    if basics.get("headline"):
        story.append(Paragraph(basics["headline"], styles["Heading3"]))
    contact = " | ".join(basics.get(k) for k in ("email", "phone", "location", "linkedin", "github") if basics.get(k))
    if contact:
        story.append(Paragraph(contact, styles["Normal"]))
    story.append(Spacer(1, 10))

    if basics.get("summary"):
        story.append(Paragraph("Summary", styles["Heading2"]))
        story.append(Paragraph(basics["summary"], styles["Normal"]))

    for exp in content["experience"]:
        story.append(Paragraph(f"{exp.get('role', '')} - {exp.get('company', '')}", styles["Heading3"]))
        if exp.get("description"):
            story.append(Paragraph(exp["description"], styles["Normal"]))
        for b in exp.get("bullets", []):
            story.append(Paragraph(f"• {b}", styles["Normal"]))

    for proj in content["projects"]:
        story.append(Paragraph(proj.get("title", ""), styles["Heading3"]))
        if proj.get("description"):
            story.append(Paragraph(proj["description"], styles["Normal"]))

    for edu in content["education"]:
        story.append(Paragraph(f"{edu.get('degree', '')} - {edu.get('institution', '')}", styles["Normal"]))

    if content["skills"]:
        story.append(Paragraph("Skills", styles["Heading2"]))
        story.append(Paragraph(", ".join(s["name"] for s in content["skills"] if s.get("name")), styles["Normal"]))

    doc.build(story)
    return buf.getvalue()


def render_resume_docx_bytes(resume: Resume, template_id: str | None = None) -> bytes:
    """Generate an editable Word (.docx) document from validated structured content."""
    import docx
    from docx.shared import Inches, Pt, RGBColor

    ctx = build_render_context(resume, template_id=template_id, for_pdf=False)
    content = ctx["content"]
    order = ctx["section_order"]

    hex_str = ctx["accent_color"].lstrip("#")
    r, g, b = int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16)
    accent_rgb = RGBColor(r, g, b)

    document = docx.Document()
    for section in document.sections:
        section.top_margin = Inches(0.65)
        section.bottom_margin = Inches(0.65)
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)

    basics = content["basics"]
    name_p = document.add_paragraph()
    name_run = name_p.add_run(basics.get("full_name") or resume.title)
    name_run.bold = True
    name_run.font.size = Pt(18)
    name_run.font.color.rgb = RGBColor(29, 41, 57)

    if basics.get("headline"):
        hl_p = document.add_paragraph()
        hl_run = hl_p.add_run(basics["headline"])
        hl_run.font.size = Pt(11)
        hl_run.font.color.rgb = accent_rgb

    contact_parts = [
        basics.get(k)
        for k in ("email", "phone", "location", "linkedin", "github", "website")
        if basics.get(k)
    ]
    if contact_parts:
        cp = document.add_paragraph(" | ".join(contact_parts))
        cp.runs[0].font.size = Pt(9.5)

    def add_heading(text: str):
        p = document.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.space_after = Pt(3)
        run = p.add_run(text.upper())
        run.bold = True
        run.font.size = Pt(10.5)
        run.font.color.rgb = accent_rgb

    for sec in order:
        if sec == "summary" and basics.get("summary"):
            add_heading("Summary")
            document.add_paragraph(basics["summary"])
        elif sec == "experience" and content["experience"]:
            add_heading("Experience")
            for exp in content["experience"]:
                title_line = f"{exp.get('role', '')} — {exp.get('company', '')}".strip(" —")
                dates = f"{exp.get('start_date', '')} - {exp.get('end_date', '')}".strip(" -")
                p = document.add_paragraph()
                r1 = p.add_run(title_line)
                r1.bold = True
                if dates:
                    p.add_run(f"  ({dates})")
                if exp.get("description"):
                    document.add_paragraph(exp["description"])
                for bullet in exp.get("bullets", []):
                    document.add_paragraph(bullet, style="List Bullet")
        elif sec == "projects" and content["projects"]:
            add_heading("Projects")
            for proj in content["projects"]:
                p = document.add_paragraph()
                r1 = p.add_run(proj.get("title", ""))
                r1.bold = True
                if proj.get("technologies"):
                    p.add_run(f" ({proj['technologies']})")
                if proj.get("description"):
                    document.add_paragraph(proj["description"])
                for bullet in proj.get("bullets", []):
                    document.add_paragraph(bullet, style="List Bullet")
        elif sec == "education" and content["education"]:
            add_heading("Education")
            for edu in content["education"]:
                deg = f"{edu.get('degree', '')} {edu.get('field_of_study', '')}".strip()
                dates = f"{edu.get('start_date', '')} - {edu.get('end_date', '')}".strip(" -")
                p = document.add_paragraph()
                r1 = p.add_run(deg or edu.get("institution", ""))
                r1.bold = True
                if edu.get("institution"):
                    p.add_run(f" — {edu['institution']}")
                if dates:
                    p.add_run(f" ({dates})")
                if edu.get("grade"):
                    document.add_paragraph(f"Grade: {edu['grade']}")
        elif sec == "skills" and content["skills"]:
            add_heading("Skills")
            document.add_paragraph(", ".join(s["name"] for s in content["skills"] if s.get("name")))
        elif sec == "certifications" and content["certifications"]:
            add_heading("Certifications")
            for c in content["certifications"]:
                line = c.get("name", "")
                if c.get("issuer"):
                    line += f" — {c['issuer']}"
                if c.get("issue_date"):
                    line += f" ({c['issue_date']})"
                document.add_paragraph(line, style="List Bullet")
        elif sec in ("achievements", "volunteering", "publications", "languages") and content.get(sec):
            add_heading(sec.capitalize())
            for entry in content[sec]:
                document.add_paragraph(entry, style="List Bullet")

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()
