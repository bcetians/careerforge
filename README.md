# CareerForge AI

**Your Career. Your Identity. AI Enhanced.**  
Developed by **Rishabh Kumar** ([@rishabhsahill](https://instagram.com/rishabhsahill))

CareerForge AI is a personal career workspace built with Django, Django Templates, HTMX, SQLite3, Django Sessions, and server-side Google Gemini / Groq adapters. It helps students, freshers, job seekers, and early-career professionals create, understand, improve, and tailor career documents without fabricating qualifications, metrics, or experience.

---

## Core Features

- **Accounts & Privacy (`apps/accounts`)**: Session-based signup, login, logout, password change/reset, onboarding path selection (`I have a resume` vs `Build from scratch`), and user-initiated account + file deletion.
- **Career Profile (`apps/profiles`)**: Structured personal details, optional private photo, education, work/internship experience, projects, skills, and certifications with non-pressuring readiness tracking.
- **Resume Builder & Six Templates (`apps/resumes`)**: Generate structured resumes from saved profile facts, edit sections, maintain immutable `ResumeVersion` snapshots with one-click restore, preview 6 distinct templates (`Modern Minimal`, `Professional`, `Developer`, `Academic`, `Creative`, `Classic`) with layout customisation, and export multipage PDF and editable DOCX files.
- **Resume Upload & AI Analysis (`apps/resumes`, `apps/ai_engine`)**: Secure PDF/DOCX upload validation (extension, MIME check, 10 MB limit, scanned/empty PDF detection), server-side 7-category weighted scoring, and before/after rewrite suggestions with explicit user accept/edit/reject control.
- **LinkedIn Optimizer (`apps/linkedin`)**: Manual section input or exported LinkedIn PDF import (zero automated login or scraping) with copy-ready headline, About, experience, project, skills, and factual post draft suggestions.
- **Job Description Matcher (`apps/jobs`)**: Compare a saved resume or Career Profile against a pasted job description for explainable matched skills, partial matches, gaps, evidence, and next steps.

---

## Technology Stack

- **Backend**: Python 3.12, Django, SQLite3 (`db.sqlite3`)
- **Frontend**: Django Templates + HTMX + Vanilla JS (Tactile Skeuomorphic Design System)
- **Auth**: Django built-in `User` & session cookies with CSRF protection
- **AI Providers**: `google-genai` (Gemini) and `groq` (Groq) behind a shared server-side manager
- **Document Parsing & Export**: `PyMuPDF` (`pymupdf`), `python-docx`, `WeasyPrint` (when OS GTK3/Pango libs exist) with tested `xhtml2pdf` + `ReportLab` fallback

---

## Setup & Installation

### 1. Prerequisites
- Python 3.11+ (tested on Python 3.12.2)

### 2. Create Virtual Environment & Install Dependencies
On Windows PowerShell:
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

On macOS/Linux:
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 3. Configure Environment Variables
Copy `.env.example` to `.env` and fill in your values:
```powershell
Copy-Item .env.example .env
```
Key variables in `.env`:
- `DJANGO_SECRET_KEY` — long random string for production
- `DJANGO_DEBUG` — `True` for local development, `False` for deployment
- `DJANGO_ALLOWED_HOSTS` — comma-separated hostnames (`127.0.0.1,localhost`)
- `GEMINI_API_KEY` — optional server-side Google Gemini API key
- `GROQ_API_KEY` — optional server-side Groq API key
- `GEMINI_DEFAULT_MODEL` — default `gemini-3.5-flash`
- `GROQ_DEFAULT_MODEL` — default `openai/gpt-oss-120b`
- `MAX_RESUME_UPLOAD_MB` — default `10`
- `AI_REQUEST_TIMEOUT_SECONDS` — default `60`

### 4. Apply Database Migrations & Run Server
```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py runserver
```
Open `http://127.0.0.1:8000/` in your browser.

### 5. Run the Test Suite
```powershell
.\.venv\Scripts\python.exe manage.py test
```

---

## AI Provider Setup & Troubleshooting

1. Add `GEMINI_API_KEY` and/or `GROQ_API_KEY` to your `.env` file on the server.
2. Restart the Django server so updated environment variables are loaded.
3. Visit **AI Settings** (`/settings/ai/`) inside the workspace to confirm server readiness (`Configured on Server`) and select your preferred default provider and model.
4. **No silent fallback**: If you select Gemini and `GEMINI_API_KEY` is missing, CareerForge AI will report a clear error rather than silently switching to Groq.
5. **Common error categories**:
   - `missing_key`: Set `GEMINI_API_KEY` or `GROQ_API_KEY` in `.env` or switch to the configured provider.
   - `invalid_model`: Choose a supported model listed on the AI Settings page or update `GEMINI_DEFAULT_MODEL` / `GROQ_DEFAULT_MODEL`.
   - `rate_limit`: Provider quota/rate limit reached; wait briefly and click **Retry Analysis**.
   - `timeout` / `network_error`: Check connectivity or increase `AI_REQUEST_TIMEOUT_SECONDS` in `.env`.
   - `invalid_json`: Provider returned malformed text; retry the request.

---

## PDF Export Dependency Note (Windows / Linux)

CareerForge AI checks for **WeasyPrint** first when generating PDFs. On Windows systems without the GTK3/Pango native runtime, WeasyPrint cannot load its native DLLs; CareerForge AI automatically falls back to **xhtml2pdf** (and **ReportLab** if needed) so PDF downloads always work out of the box. To use WeasyPrint on Linux/macOS or Windows with GTK3 installed, ensure `weasyprint` and its system Pango/Cairo libraries are present.

---

## Data, Privacy & Ownership

- **What is stored**: Your account details, career profile records, uploaded resume files (stored under `media/private/` with randomized server filenames), structured resume versions, analysis reports, LinkedIn drafts, and job match history are stored in `db.sqlite3` and `media/` scoped strictly to your `User` record (`get_object_or_404(..., user=request.user)`).
- **What is sent to AI providers**: Only when you explicitly trigger an AI action (Resume Analysis, Rewrite Suggestions, LinkedIn Optimization, Content Studio draft, or Job Match), the relevant text is sent server-side to your selected provider (Google Gemini or Groq). API keys remain on the server and never reach browser templates, static files, or client storage.
- **Deleting your data**: Go to **Account Settings -> Delete Account & All Data** (`/settings/account/delete/`) to confirm deletion with your password. This permanently deletes your user account, database records, and private files on disk.

---

## Safe SQLite Backup Procedure

Never delete `db.sqlite3` to fix a migration or development issue. To create a safe backup while the server is idle or using Python's SQLite online backup API:
```powershell
mkdir backups -Force
.\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('db.sqlite3'); dst=sqlite3.connect('backups/db.sqlite3.backup'); src.backup(dst); dst.close(); src.close(); print('Backup complete')"
```

---

## Production Deployment Notes

Before deploying publicly:
1. Set `DJANGO_DEBUG=False` and provide a strong, unique `DJANGO_SECRET_KEY` via environment variables.
2. Set `DJANGO_ALLOWED_HOSTS` to your real domain(s).
3. Serve behind HTTPS with a reverse proxy (e.g., Nginx/Caddy) and keep `DJANGO_SESSION_COOKIE_SECURE=True`, `DJANGO_CSRF_COOKIE_SECURE=True`, and `DJANGO_SECURE_SSL_REDIRECT=True` (configured automatically when `DEBUG=False`).
4. Run `python manage.py collectstatic` for static assets and ensure `media/` is **not** served directly by the web server (all private files are served via authenticated, ownership-checked Django views).
5. **SQLite suitability**: SQLite works well for single-instance hackathons and personal/low-concurrency deployments, but heavy concurrent write workloads should migrate to a client-server RDBMS outside the hackathon MVP scope.
