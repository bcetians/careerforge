"""
Universal PDF and DOCX upload validation and text extraction.
Resilient multi-engine pipeline for both local and PaaS hosts (e.g., PythonAnywhere):
1) PyMuPDF (pymupdf / legacy fitz) native text & blocks
2) Pure-Python pypdf fallback (zero C++/libGL dependencies)
3) Enhanced RapidOCR on rendered pages + embedded raw PDF images + contrast-boosted grayscale
4) Resilient Gemini Vision fallback (PDF + rendered/extracted page images) when text is sparse
"""

import io
import logging
import re
from pathlib import Path
from django.conf import settings

from apps.ai_engine.catalog import get_default_model
from apps.resumes.services.schema import empty_resume_content, normalize_resume_content

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".pdf", ".docx"}
DISALLOWED_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "text/html",
    "application/x-msdownload",
    "application/x-executable",
}

_OCR_ENGINE = None


def _get_ocr_engine():
    """Lazy-load RapidOCR singleton so ONNX models initialize once."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _compact_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


class ResumeParsingError(Exception):
    """Safe user-facing upload/parsing validation error."""


def extract_basic_structure(text: str) -> dict:
    """
    Build an initial normalized resume dict solely from extracted text.
    Only extracts obvious contact tokens and preserves full text for review.
    """
    content = empty_resume_content()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines:
        first_line = lines[0]
        if len(first_line) <= 70 and "@" not in first_line:
            content["basics"]["full_name"] = first_line

    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    if email_match:
        content["basics"]["email"] = email_match.group(0)

    phone_match = re.search(r"(\+?\d[\d\s\-()]{7,18}\d)", text)
    if phone_match:
        content["basics"]["phone"] = phone_match.group(1).strip()

    github_match = re.search(r"https?://(?:www\.)?github\.com/[^\s,)>]+", text, re.IGNORECASE)
    if github_match:
        content["basics"]["github"] = github_match.group(0)

    linkedin_match = re.search(r"https?://(?:[\w]+\.)?linkedin\.com/in/[^\s,)>]+", text, re.IGNORECASE)
    if linkedin_match:
        content["basics"]["linkedin"] = linkedin_match.group(0)

    return normalize_resume_content(content)


def parse_uploaded_resume(uploaded_file) -> dict:
    """
    Validate extension, content type, size, and extract text (with OCR/Vision fallback for image PDFs).
    Returns {"ext", "source_type", "text", "extraction_method", "is_scanned", "structured_content"}.
    """
    if uploaded_file is None:
        raise ResumeParsingError("Please choose a PDF or DOCX file to upload.")

    original_name = getattr(uploaded_file, "name", "") or ""
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ResumeParsingError("Unsupported file type. Please upload a .pdf or .docx resume.")

    max_bytes = getattr(settings, "MAX_RESUME_UPLOAD_BYTES", 10 * 1024 * 1024)
    size = getattr(uploaded_file, "size", 0) or 0
    if size <= 0:
        raise ResumeParsingError("The uploaded file appears to be empty.")
    if size > max_bytes:
        max_mb = getattr(settings, "MAX_RESUME_UPLOAD_MB", 10)
        raise ResumeParsingError(f"File exceeds the maximum upload limit of {max_mb} MB.")

    content_type = (getattr(uploaded_file, "content_type", "") or "").lower().split(";")[0].strip()
    if content_type in DISALLOWED_CONTENT_TYPES:
        raise ResumeParsingError(
            f"Unexpected file content type '{content_type}' for a {ext.upper()} upload."
        )

    uploaded_file.seek(0)
    raw_bytes = uploaded_file.read()
    uploaded_file.seek(0)

    if len(raw_bytes) > max_bytes:
        max_mb = getattr(settings, "MAX_RESUME_UPLOAD_MB", 10)
        raise ResumeParsingError(f"File exceeds the maximum upload limit of {max_mb} MB.")

    if ext == ".pdf":
        text, method = extract_pdf_text_universal(raw_bytes)
        source_type = "uploaded_pdf"
        is_scanned = method in ("ocr", "gemini_vision", "hybrid_ocr", "hybrid_vision")
    else:
        text = _extract_docx_text(raw_bytes)
        method = "docx"
        source_type = "uploaded_docx"
        is_scanned = False

    return {
        "ext": ext,
        "source_type": source_type,
        "text": text,
        "extraction_method": method,
        "is_scanned": is_scanned,
        "structured_content": extract_basic_structure(text) if text else empty_resume_content(),
    }


def _import_pymupdf():
    try:
        import pymupdf

        return pymupdf
    except ImportError:
        import fitz

        return fitz


def _parse_rapidocr_result(raw_result) -> str:
    """Normalize RapidOCR v1 (list of tuples) or v2 (RapidOCROutput) results into lines."""
    if not raw_result:
        return ""
    # RapidOCR v2 may return an object with .txts
    txts = getattr(raw_result, "txts", None)
    if txts is not None:
        return "\n".join(str(t).strip() for t in txts if str(t).strip()).strip()
    lines: list[str] = []
    if isinstance(raw_result, (list, tuple)):
        for item in raw_result:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]).strip():
                lines.append(str(item[1]).strip())
            elif isinstance(item, str) and item.strip():
                lines.append(item.strip())
    return "\n".join(lines).strip()


def _run_rapidocr_on_image_bytes(engine, img_bytes: bytes) -> str:
    """Run RapidOCR on raw image bytes, with Pillow contrast/upscale fallback if initial pass is sparse."""
    try:
        res = engine(img_bytes)
        raw_result = res[0] if isinstance(res, tuple) else res
        text = _parse_rapidocr_result(raw_result)
    except Exception:
        text = ""

    if _compact_len(text) >= 80:
        return text

    # Contrast-boosted grayscale + upscale fallback for low-contrast / stylized resume images
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(img_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            gray = ImageOps.autocontrast(im.convert("L"))
            w, h = gray.size
            if w < 1200 and w > 0:
                scale = min(3.0, 1400.0 / float(w))
                gray = gray.resize((int(w * scale), int(h * scale)))
            buf = io.BytesIO()
            gray.save(buf, format="PNG")
            res2 = engine(buf.getvalue())
            raw_result2 = res2[0] if isinstance(res2, tuple) else res2
            text2 = _parse_rapidocr_result(raw_result2)
            if _compact_len(text2) > _compact_len(text):
                return text2
    except Exception:
        pass

    return text


def _collect_pdf_images_for_vision(raw_bytes: bytes, pymupdf_doc=None, max_pages: int = 6) -> list[tuple[bytes, str]]:
    """Collect PNG/JPEG page images from PyMuPDF render or pure-Python pypdf embedded images."""
    collected: list[tuple[bytes, str]] = []
    if pymupdf_doc is not None:
        try:
            for idx in range(min(pymupdf_doc.page_count, max_pages)):
                pix = pymupdf_doc[idx].get_pixmap(dpi=200, alpha=False)
                collected.append((pix.tobytes("png"), "image/png"))
        except Exception as exc:
            logger.warning("PyMuPDF page image render failed (%s).", type(exc).__name__)
    if collected:
        return collected

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
        for page in reader.pages[:max_pages]:
            for img in getattr(page, "images", []) or []:
                data = getattr(img, "data", None)
                if not data:
                    continue
                name = (getattr(img, "name", "") or "").lower()
                mime = "image/jpeg" if name.endswith((".jpg", ".jpeg")) else "image/png"
                collected.append((data, mime))
                if len(collected) >= max_pages * 2:
                    return collected
    except Exception as exc:
        logger.warning("pypdf embedded image extraction skipped (%s).", type(exc).__name__)
    return collected


def _ocr_pdf_pages(doc, raw_bytes: bytes = b"", max_pages: int = 8) -> str:
    """
    Extract text from image-heavy PDF pages using RapidOCR on rendered pages
    and embedded raw images (works even if text is inside wrapped PNG/JPG images).
    """
    try:
        engine = _get_ocr_engine()
    except Exception:
        return ""

    extracted_pages: list[str] = []
    if doc is not None:
        for idx in range(min(doc.page_count, max_pages)):
            page_best = ""
            try:
                page = doc[idx]
                pix = page.get_pixmap(dpi=240, alpha=False)
                rendered_text = _run_rapidocr_on_image_bytes(engine, pix.tobytes("png"))
                page_best = rendered_text

                # Also inspect embedded images directly if rendered text looks incomplete
                if _compact_len(page_best) < 200:
                    img_texts: list[str] = []
                    for img_info in page.get_images(full=True)[:6]:
                        xref = img_info[0]
                        try:
                            extracted = doc.extract_image(xref)
                            img_bytes = extracted.get("image") if isinstance(extracted, dict) else None
                            if img_bytes:
                                txt = _run_rapidocr_on_image_bytes(engine, img_bytes)
                                if txt:
                                    img_texts.append(txt)
                        except Exception:
                            continue
                    joined_img_text = "\n".join(img_texts).strip()
                    if _compact_len(joined_img_text) > _compact_len(page_best):
                        page_best = joined_img_text
            except Exception as exc:
                logger.warning("OCR page %s failed (%s).", idx + 1, type(exc).__name__)
            if page_best:
                extracted_pages.append(page_best)
    elif raw_bytes:
        # Pure-Python pypdf embedded image fallback when PyMuPDF is unavailable
        for img_bytes, _mime in _collect_pdf_images_for_vision(raw_bytes, pymupdf_doc=None, max_pages=max_pages):
            txt = _run_rapidocr_on_image_bytes(engine, img_bytes)
            if txt:
                extracted_pages.append(txt)

    return "\n".join(extracted_pages).strip()


def _extract_with_pypdf(raw_bytes: bytes) -> tuple[str, int, bool]:
    """Pure-Python PDF extraction fallback using pypdf (works everywhere without C++ libs)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
    if reader.is_encrypted:
        res = reader.decrypt("")
        if not res:
            raise ResumeParsingError(
                "This PDF requires a user password to open. Please unlock it before uploading."
            )
    page_count = len(reader.pages)
    if page_count == 0:
        raise ResumeParsingError("This PDF has no pages.")

    chunks: list[str] = []
    has_images = False
    for page in reader.pages:
        try:
            if getattr(page, "images", None):
                has_images = True
        except Exception:
            pass
        try:
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(txt)
        except Exception:
            continue
    return "\n".join(chunks).strip(), page_count, has_images


def _gemini_vision_pdf_extract(raw_bytes: bytes, pymupdf_doc=None) -> str:
    """
    Resilient multimodal OCR/extraction using Gemini Vision when GEMINI_API_KEY is configured.
    Tries native PDF payload across verified Flash models, then falls back to page PNG/JPEG images.
    """
    api_key = getattr(settings, "GEMINI_API_KEY", "").strip()
    if not api_key:
        return ""
    try:
        from google import genai
        from google.genai import types
    except Exception:
        return ""

    prompt = (
        "Transcribe ALL readable text from this resume document verbatim in logical reading order "
        "(name, contact links, summary, skills, experience, projects, education, certifications). "
        "Return plain text only without inventing or omitting any section."
    )
    candidate_models = []
    for m in (
        get_default_model("gemini"),
        "gemini-3.5-flash",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
    ):
        if m and m not in candidate_models:
            candidate_models.append(m)

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=35000))
    best_text = ""

    # 1) Try sending PDF directly first
    for model_id in candidate_models:
        try:
            response = client.models.generate_content(
                model=model_id,
                contents=[
                    types.Part.from_bytes(data=raw_bytes, mime_type="application/pdf"),
                    prompt,
                ],
            )
            txt = (getattr(response, "text", "") or "").strip()
            if _compact_len(txt) > _compact_len(best_text):
                best_text = txt
            if _compact_len(best_text) >= 120:
                return best_text
        except Exception as exc:
            logger.warning("Gemini Vision PDF attempt failed on %s (%s).", model_id, type(exc).__name__)
            continue

    # 2) Fallback: send rendered/extracted page images explicitly (handles image-wrapped PDFs)
    page_images = _collect_pdf_images_for_vision(raw_bytes, pymupdf_doc=pymupdf_doc)
    if page_images:
        parts = [types.Part.from_bytes(data=img_b, mime_type=mime) for img_b, mime in page_images]
        parts.append(prompt)
        for model_id in candidate_models:
            try:
                response = client.models.generate_content(model=model_id, contents=parts)
                txt = (getattr(response, "text", "") or "").strip()
                if _compact_len(txt) > _compact_len(best_text):
                    best_text = txt
                if _compact_len(best_text) >= 80:
                    return best_text
            except Exception as exc:
                logger.warning("Gemini Vision image fallback failed on %s (%s).", model_id, type(exc).__name__)
                continue

    return best_text


def extract_pdf_text_universal(raw_bytes: bytes) -> tuple[str, str]:
    """
    Extract text from any valid PDF using multiple resilient engines:
    1) PyMuPDF native text/blocks (including empty-password unlock)
    2) Pure-Python pypdf fallback (if PyMuPDF is unavailable or fails)
    3) Local RapidOCR on rendered pages & embedded images for scanned/image PDFs
    4) Optional Gemini Vision fallback (PDF + page images) if configured
    Returns (extracted_text, method_used).
    """
    if b"%PDF" not in raw_bytes[:1024]:
        raise ResumeParsingError("The uploaded file is not a valid PDF document.")

    native_text = ""
    opened_by_any_reader = False
    has_embedded_images = False
    has_image_only_page = False
    pymupdf_doc = None

    # 1. Try PyMuPDF (pymupdf or legacy fitz)
    try:
        pymupdf_mod = _import_pymupdf()
        pymupdf_doc = pymupdf_mod.open(stream=raw_bytes, filetype="pdf")
        if pymupdf_doc.is_encrypted:
            if not pymupdf_doc.authenticate(""):
                pymupdf_doc.close()
                raise ResumeParsingError(
                    "This PDF requires a user password to open. Please unlock it before uploading."
                )
        if pymupdf_doc.page_count == 0:
            pymupdf_doc.close()
            raise ResumeParsingError("This PDF has no pages.")

        opened_by_any_reader = True
        pages_text: list[str] = []
        for page in pymupdf_doc:
            txt = (page.get_text("text") or "").strip()
            if _compact_len(txt) < 15:
                blocks = page.get_text("blocks") or []
                block_text = "\n".join(
                    str(b[4]).strip() for b in blocks if len(b) >= 5 and isinstance(b[4], str) and b[4].strip()
                )
                if len(block_text) > len(txt):
                    txt = block_text
            page_imgs = page.get_images(full=True) or []
            if page_imgs:
                has_embedded_images = True
                if _compact_len(txt) < 120:
                    has_image_only_page = True
            if txt:
                pages_text.append(txt)
        native_text = "\n".join(pages_text).strip()
    except ResumeParsingError:
        raise
    except Exception as exc:
        logger.warning("PyMuPDF extraction skipped (%s); trying pure-Python pypdf fallback.", type(exc).__name__)

    try:
        native_compact = _compact_len(native_text)
        # Fast path for clean text PDFs without image-only pages
        if not has_embedded_images and native_compact >= 40:
            return native_text, "native"
        if not has_image_only_page and native_compact >= 350:
            return native_text, "native"

        # 2. Pure-Python pypdf fallback (if PyMuPDF wasn't installed, errored, or returned little text)
        pypdf_has_images = False
        try:
            pypdf_text, _, pypdf_has_images = _extract_with_pypdf(raw_bytes)
            opened_by_any_reader = True
            if pypdf_has_images:
                has_embedded_images = True
            if _compact_len(pypdf_text) > _compact_len(native_text):
                native_text = pypdf_text
                native_compact = _compact_len(native_text)
            if not has_embedded_images and native_compact >= 40:
                return native_text, "pypdf"
            if not has_image_only_page and not pypdf_has_images and native_compact >= 350:
                return native_text, "pypdf"
        except ResumeParsingError:
            raise
        except Exception as exc:
            logger.warning("pypdf extraction failed (%s).", type(exc).__name__)

        # 3. Scanned / image-based / hybrid PDF: run local offline OCR
        ocr_text = _ocr_pdf_pages(pymupdf_doc, raw_bytes=raw_bytes)
        ocr_compact = _compact_len(ocr_text)

        # 4. Run Gemini Vision fallback if OCR yielded sparse/empty text (or isn't installed on PaaS)
        vision_text = ""
        vision_compact = 0
        if ocr_compact < 220:
            vision_text = _gemini_vision_pdf_extract(raw_bytes, pymupdf_doc=pymupdf_doc)
            vision_compact = _compact_len(vision_text)

        # Pick the richest result; prefer AI Vision if it extracted substantially more than partial OCR
        if vision_compact >= 40 and (
            ocr_compact < 40 or (vision_compact > int(ocr_compact * 1.4) and vision_compact >= 80)
        ):
            combined = f"{native_text}\n{vision_text}".strip() if native_compact >= 25 else vision_text
            method = "hybrid_vision" if native_compact >= 25 else "gemini_vision"
            return combined, method

        if ocr_compact >= 15:
            combined = f"{native_text}\n{ocr_text}".strip() if native_compact >= 25 else ocr_text
            method = "hybrid_ocr" if native_compact >= 25 else "ocr"
            return combined, method

        if native_compact >= 40:
            return native_text, "native"

        if opened_by_any_reader:
            raise ResumeParsingError(
                "Could not extract enough readable text from this image-based PDF. "
                "Please ensure the image is sharp and legible, or verify OCR/GEMINI_API_KEY configuration."
            )

        raise ResumeParsingError("Could not read this PDF file. It may be corrupted or malformed.")
    finally:
        if pymupdf_doc is not None:
            try:
                pymupdf_doc.close()
            except Exception:
                pass


def _extract_docx_text(raw_bytes: bytes) -> str:
    try:
        import docx

        document = docx.Document(io.BytesIO(raw_bytes))
        chunks = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text and cell.text.strip())
                if row_text:
                    chunks.append(row_text)
        text = "\n".join(chunks).strip()
        if not text:
            raise ResumeParsingError("No readable text was found inside this DOCX file.")
        return text
    except ResumeParsingError:
        raise
    except Exception as exc:
        raise ResumeParsingError("Could not read this DOCX file. It may be corrupted or not a valid .docx archive.") from exc
